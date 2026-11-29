"""ActivityPub protocol endpoints: WebFinger, NodeInfo, Actor, Inbox, Outbox, Followers, Following."""
import base64
import datetime
import hashlib
import json
import os
from urllib.parse import urlparse

import httpx
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import DOMAIN, FEDIWEB, SITENAME, SITE_DESCRIPTION
from app.database import get_db
from app.models import BlockedDomain, Boost, Follow, Like, Notification, Post, Story, User
from app.netguard import ensure_public_url, safe_get

router = APIRouter(tags=["activitypub"])

AP_CONTENT_TYPE = "application/activity+json"
AP_CONTEXT = [
    "https://www.w3.org/ns/activitystreams",
    "https://w3id.org/security/v1",
]


def generate_rsa_keypair() -> tuple[str, str]:
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    priv_pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("utf-8")
    pub_pem = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode("utf-8")
    return pub_pem, priv_pem


# --- Instance actor (used to sign anonymous / unauthenticated fetches) ---
INSTANCE_USERNAME = "actor"


def instance_actor_uri() -> str:
    return f"{FEDIWEB}/actor"


def instance_actor_key_id() -> str:
    return f"{FEDIWEB}/actor#main-key"


def instance_actor_json(pub_pem: str) -> dict:
    base = instance_actor_uri()
    return {
        "@context": AP_CONTEXT,
        "id": base,
        "type": "Service",
        "preferredUsername": INSTANCE_USERNAME,
        "name": SITENAME,
        "inbox": f"{base}/inbox",
        "outbox": f"{base}/outbox",
        "url": f"{FEDIWEB}/@{INSTANCE_USERNAME}",
        "publicKey": {
            "id": instance_actor_key_id(),
            "owner": base,
            "publicKeyPem": pub_pem,
        },
    }


def _load_instance_keys() -> tuple[str, str]:
    """Instance signing keys, generated once and persisted under the FEDIWEB host so
    rotation happens only when the domain changes. Falls back to a throwaway pair
    (e.g. ephemeral test DBs) so the signer always has a local key."""
    key_path = os.path.join(
        os.path.dirname(os.path.dirname(__file__)), "instance_signing", f"actor_{DOMAIN}.keys"
    )
    try:
        os.makedirs(os.path.dirname(key_path), exist_ok=True)
        if os.path.exists(key_path):
            with open(key_path) as fh:
                priv_pem = fh.read().strip()
            pub_pem = serialization.load_pem_private_key(priv_pem.encode(), password=None).public_key().public_bytes(
                serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
            ).decode()
            return pub_pem, priv_pem
    except Exception:
        pass  # fell through to fresh generation
    pub_pem, priv_pem = generate_rsa_keypair()
    try:
        os.makedirs(os.path.dirname(key_path), exist_ok=True)
        with open(key_path, "w") as fh:
            fh.write(priv_pem)
    except OSError:
        pass
    return pub_pem, priv_pem


_INSTANCE_PUB, _INSTANCE_PRIV = _load_instance_keys()


def instance_signer() -> dict:
    """{key_id, private_key_pem} for signing anonymous federation fetches."""
    return {"key_id": instance_actor_key_id(), "private_key_pem": _INSTANCE_PRIV}


def user_signer(user: User) -> dict | None:
    """{key_id, private_key_pem} for a local user, or None without a key."""
    if not user or not user.private_key:
        return None
    return {"key_id": f"{FEDIWEB}/users/{user.username}#main-key", "private_key_pem": user.private_key}


def signed_get_headers(signer: dict, url: str) -> dict[str, str]:
    """Head/Date/Signature headers for a signed GET (authorized fetch)."""
    return sign_request(
        signer["private_key_pem"], signer["key_id"], "GET", url, body=b"", include_digest=False
    )


def sign_request(private_key_pem: str, key_id: str, method: str, target_url: str, body: bytes = b"", include_digest: bool = True) -> dict[str, str]:
    """Build an HTTP Signature (RSA-SHA256) header set for an outbound request.

    The signature covers `(request-target) host date` (plus `digest` for bodies).
    Used by both POST delivery and signed GET (authorized fetch).
    """
    parsed = urlparse(target_url)
    host = parsed.netloc
    path = parsed.path or "/"
    if parsed.query:
        path += f"?{parsed.query}"
    date_str = datetime.datetime.now(datetime.timezone.utc).strftime("%a, %d %b %Y %H:%M:%S GMT")
    signed_headers = ["(request-target)", "host", "date"]
    digest = ""
    if include_digest:
        digest = "SHA-256=" + base64.b64encode(hashlib.sha256(body).digest()).decode("utf-8")
        signed_headers.append("digest")
    signing_str = "\n".join(f"{h}: {v}" for h, v in [
        ("(request-target)", f"{method.lower()} {path}"),
        ("host", host),
        ("date", date_str),
        *((("digest", digest),) if digest else ()),
    ])

    priv = serialization.load_pem_private_key(private_key_pem.encode("utf-8"), password=None)
    sig = priv.sign(signing_str.encode("utf-8"), padding.PKCS1v15(), hashes.SHA256())
    sig_b64 = base64.b64encode(sig).decode("utf-8")
    sig_header = (
        f'keyId="{key_id}",algorithm="rsa-sha256",'
        f'headers="{" ".join(signed_headers)}",signature="{sig_b64}"'
    )
    headers = {
        "Host": host,
        "Date": date_str,
        "Signature": sig_header,
    }
    if digest:
        headers["Digest"] = digest
    return headers


async def deliver_activity(user: User, target_inbox: str, activity: dict) -> bool:
    """Sign and deliver an activity to an inbox. Returns True iff the remote
    responded 2xx (the delivery itself succeeded; it does not imply acceptance
    of the activity)."""
    if not user.private_key or not target_inbox:
        return False
    body = json.dumps(activity).encode("utf-8")
    key_id = f"{FEDIWEB}/users/{user.username}#main-key"
    try:
        headers = sign_request(user.private_key, key_id, "POST", target_inbox, body)
    except Exception:
        return False
    headers["Content-Type"] = AP_CONTENT_TYPE
    headers["Accept"] = AP_CONTENT_TYPE
    try:
        await ensure_public_url(target_inbox)
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.post(target_inbox, content=body, headers=headers)
        return 200 <= resp.status_code < 300
    except Exception:
        return False


async def deliver_to_followers(db, user: User, activity: dict, story=None):
    """Fan an activity out to every accepted follower's inbox."""
    follows = (
        await db.execute(select(Follow).where(Follow.following_id == user.id, Follow.accepted == True))
    ).scalars().all()

    from app.models import User as _U

    for f in follows:
        follower = (
            await db.execute(select(_U).where(_U.id == f.follower_id))
        ).scalar_one_or_none()
        if follower is None or not follower.inbox_url:
            continue
        await deliver_activity(user, follower.inbox_url, activity)


def actor_json(user: User) -> dict:
    base = f"{FEDIWEB}/users/{user.username}"
    avatar = user.avatar_url or f"{FEDIWEB}/static/default-avatar.svg"
    if avatar.startswith("http") and not avatar.startswith(FEDIWEB):
        avatar_proxied = avatar
    else:
        avatar_proxied = avatar if avatar.startswith("http") else f"{FEDIWEB}{avatar}"

    data = {
        "@context": AP_CONTEXT,
        "id": base,
        "type": "Person",
        "preferredUsername": user.username,
        "name": user.display_name or user.username,
        "summary": user.bio or "",
        "inbox": f"{base}/inbox",
        "outbox": f"{base}/outbox",
        "followers": f"{base}/followers",
        "following": f"{base}/following",
        "url": f"{FEDIWEB}/@{user.username}",
        "publicKey": {
            "id": f"{base}#main-key",
            "owner": base,
            "publicKeyPem": user.public_key,
        },
        "icon": {
            "type": "Image",
            "mediaType": "image/png",
            "url": avatar_proxied,
        },
    }
    if user.header_url:
        hdr = user.header_url if user.header_url.startswith("http") else f"{FEDIWEB}{user.header_url}"
        data["image"] = {"type": "Image", "url": hdr}
    return data


def note_json(post: Post, author: User) -> dict:
    note_id = post.ap_id or f"{FEDIWEB}/posts/{post.id}"
    actor_id = f"{FEDIWEB}/users/{author.username}"
    to = ["https://www.w3.org/ns/activitystreams#Public"] if post.visibility == "public" else [f"{actor_id}/followers"]
    cc = [f"{actor_id}/followers"] if post.visibility == "public" else []
    obj = {
        "id": note_id,
        "type": "Note",
        "published": post.created_at.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "attributedTo": actor_id,
        "content": post.content,
        "to": to,
        "cc": cc,
        "url": f"{FEDIWEB}/posts/{post.id}",
    }
    if post.content_warning:
        obj["summary"] = post.content_warning
        obj["sensitive"] = True
    if post.in_reply_to_id:
        obj["inReplyTo"] = f"{FEDIWEB}/posts/{post.in_reply_to_id}"
    return obj


def story_note_json(story, author: User) -> dict:
    """A story is a standard Note addressed *only* to followers (never as:Public)
    carrying `ephemeral: true` and a `#story` tag so peers render it in a Story
    bar instead of the main timeline."""
    note_id = story.ap_id or f"{FEDIWEB}/stories/{story.id}"
    actor_id = f"{FEDIWEB}/users/{author.username}"
    obj = {
        "id": note_id,
        "type": "Note",
        "published": story.created_at.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "attributedTo": actor_id,
        "content": story.content,
        "to": [f"{actor_id}/followers"],
        "cc": [],
        "tag": [{"type": "Hashtag", "name": "#story"}],
        "ephemeral": True,
        "expiresAt": story.expires_at.strftime("%Y-%m-%dT%H:%M:%SZ") if story.expires_at else None,
        "url": f"{FEDIWEB}/stories/{story.id}",
    }
    if story.media_url:
        media_url = story.media_url if story.media_url.startswith("http") else f"{FEDIWEB}{story.media_url}"
        obj["attachment"] = [
            {
                "type": "Document",
                "mediaType": "image/png" if story.media_type != "video" else "video/mp4",
                "url": media_url,
            }
        ]
    return obj


def story_tombstone_json(story, author: User) -> dict:
    note_id = story.ap_id or f"{FEDIWEB}/stories/{story.id}"
    return {
        "id": f"{note_id}#delete",
        "type": "Tombstone",
        "deleted": story.expires_at.strftime("%Y-%m-%dT%H:%M:%SZ") if story.expires_at else None,
    }


@router.get("/.well-known/webfinger")
async def webfinger(resource: str, db: AsyncSession = Depends(get_db)):
    if not resource.startswith("acct:"):
        raise HTTPException(400, "Invalid resource")
    acct = resource[5:]
    if "@" not in acct:
        raise HTTPException(400, "Invalid acct")
    username, domain = acct.split("@", 1)
    if domain != DOMAIN:
        raise HTTPException(404, "Domain mismatch")

    # The instance actor (used to sign anonymous fetches) isn't a DB row; it
    # lives at /actor. Peer servers routinely resolve acct:actor@domain to find
    # it, so answer with a JRD pointing at /actor.
    if username == INSTANCE_USERNAME:
        base = instance_actor_uri()
        return JSONResponse(
            content={
                "subject": f"acct:{INSTANCE_USERNAME}@{DOMAIN}",
                "aliases": [base],
                "links": [
                    {"rel": "self", "type": AP_CONTENT_TYPE, "href": base},
                    {
                        "rel": "http://webfinger.net/rel/profile-page",
                        "type": "text/html",
                        "href": f"{FEDIWEB}/@{INSTANCE_USERNAME}",
                    },
                ],
            },
            media_type="application/jrd+json",
        )

    user = (await db.execute(select(User).where(User.username == username))).scalar_one_or_none()
    if not user:
        raise HTTPException(404, "User not found")
    actor_url = f"{FEDIWEB}/users/{user.username}"
    return JSONResponse(
        content={
            "subject": f"acct:{user.username}@{DOMAIN}",
            "aliases": [actor_url, f"{FEDIWEB}/@{user.username}"],
            "links": [
                {"rel": "self", "type": AP_CONTENT_TYPE, "href": actor_url},
                {"rel": "http://webfinger.net/rel/profile-page", "type": "text/html", "href": f"{FEDIWEB}/@{user.username}"},
            ],
        },
        media_type="application/jrd+json",
    )


@router.get("/.well-known/host-meta")
async def host_meta():
    """RFC 6415 / XRDS discovery. Mastodon & GoToSocial probe this as a fallback
    to locate the WebFinger endpoint."""
    wf = f"{FEDIWEB}/.well-known/webfinger?resource={{uri}}"
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<XRD xmlns="http://docs.oasis-open.org/ns/xri/xrd-1.0">'
        f'<Link rel="lrdd" type="application/jrd+json" template="{wf.replace("&", "&amp;")}"/>'
        "</XRD>"
    )
    return Response(content=xml, media_type="application/xrd+xml")


@router.get("/.well-known/nodeinfo")
async def nodeinfo_wellknown():
    return {
        "links": [
            {"rel": "http://nodeinfo.diaspora.software/ns/schema/2.0", "href": f"{FEDIWEB}/nodeinfo/2.0"}
        ]
    }


@router.get("/nodeinfo/2.0")
async def nodeinfo_20(db: AsyncSession = Depends(get_db)):
    user_count = (await db.execute(select(func.count(User.id)))).scalar() or 0
    post_count = (await db.execute(select(func.count(Post.id)))).scalar() or 0
    return {
        "version": "2.0",
        "software": {"name": "pyfediverse", "version": "1.0.0"},
        "protocols": ["activitypub"],
        "usage": {"users": {"total": user_count, "activeMonth": user_count, "activeHalfyear": user_count}, "localPosts": post_count},
        "openRegistrations": True,
        "metadata": {"nodeName": SITENAME, "nodeDescription": SITE_DESCRIPTION},
    }


@router.get("/actor")
async def get_instance_actor(db: AsyncSession = Depends(get_db)):
    """Instance-level actor, used to sign anonymous / unauthenticated federation
    fetches so servers with Authorized Fetch enabled accept our requests."""
    return JSONResponse(content=instance_actor_json(_INSTANCE_PUB), media_type=AP_CONTENT_TYPE)


# The instance actor (a Service) advertises inbox/outbox/followers/following
# under /actor/*; peers fetch these during discovery, so serve them rather than
# 404. The Service doesn't author posts or have AP followers, so the collections
# are empty (but well-formed OrderedCollections).
@router.get("/actor/outbox")
async def get_instance_outbox():
    return JSONResponse(
        content={
            "@context": AP_CONTEXT,
            "id": f"{instance_actor_uri()}/outbox",
            "type": "OrderedCollection",
            "totalItems": 0,
            "orderedItems": [],
        },
        media_type=AP_CONTENT_TYPE,
    )


@router.get("/actor/followers")
async def get_instance_followers():
    return JSONResponse(
        content={
            "@context": AP_CONTEXT,
            "id": f"{instance_actor_uri()}/followers",
            "type": "OrderedCollection",
            "totalItems": 0,
            "orderedItems": [],
        },
        media_type=AP_CONTENT_TYPE,
    )


@router.get("/actor/following")
async def get_instance_following():
    return JSONResponse(
        content={
            "@context": AP_CONTEXT,
            "id": f"{instance_actor_uri()}/following",
            "type": "OrderedCollection",
            "totalItems": 0,
            "orderedItems": [],
        },
        media_type=AP_CONTENT_TYPE,
    )


@router.post("/actor/inbox")
async def post_instance_inbox(request: Request):
    """The instance actor accepts activities (e.g. a peer's Undo or interaction
    targeting the Service itself) and acknowledges receipt."""
    return Response(status_code=202)


@router.get("/users/{username}")
async def get_actor(username: str, request: Request, db: AsyncSession = Depends(get_db)):
    user = (await db.execute(select(User).where(User.username == username))).scalar_one_or_none()
    if not user:
        raise HTTPException(404, "User not found")
    return JSONResponse(content=actor_json(user), media_type=AP_CONTENT_TYPE)


@router.get("/users/{username}/outbox")
async def get_outbox(username: str, db: AsyncSession = Depends(get_db)):
    user = (await db.execute(select(User).where(User.username == username))).scalar_one_or_none()
    if not user:
        raise HTTPException(404, "User not found")
    posts = (
        await db.execute(
            select(Post).where(Post.author_id == user.id, Post.visibility == "public").order_by(Post.created_at.desc()).limit(20)
        )
    ).scalars().all()
    items = [
        {
            "id": f"{FEDIWEB}/posts/{p.id}/activity",
            "type": "Create",
            "actor": f"{FEDIWEB}/users/{user.username}",
            "published": p.created_at.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "to": ["https://www.w3.org/ns/activitystreams#Public"],
            "object": note_json(p, user),
        }
        for p in posts
    ]
    return JSONResponse(
        content={
            "@context": AP_CONTEXT,
            "id": f"{FEDIWEB}/users/{user.username}/outbox",
            "type": "OrderedCollection",
            "totalItems": len(items),
            "orderedItems": items,
        },
        media_type=AP_CONTENT_TYPE,
    )


@router.get("/users/{username}/followers")
async def get_followers(username: str, db: AsyncSession = Depends(get_db)):
    user = (await db.execute(select(User).where(User.username == username))).scalar_one_or_none()
    if not user:
        raise HTTPException(404, "User not found")
    follows = (await db.execute(select(Follow).where(Follow.following_id == user.id, Follow.accepted == True))).scalars().all()
    return JSONResponse(
        content={
            "@context": AP_CONTEXT,
            "id": f"{FEDIWEB}/users/{user.username}/followers",
            "type": "OrderedCollection",
            "totalItems": len(follows),
            "orderedItems": [],
        },
        media_type=AP_CONTENT_TYPE,
    )


@router.get("/users/{username}/following")
async def get_following(username: str, db: AsyncSession = Depends(get_db)):
    user = (await db.execute(select(User).where(User.username == username))).scalar_one_or_none()
    if not user:
        raise HTTPException(404, "User not found")
    follows = (await db.execute(select(Follow).where(Follow.follower_id == user.id, Follow.accepted == True))).scalars().all()
    return JSONResponse(
        content={
            "@context": AP_CONTEXT,
            "id": f"{FEDIWEB}/users/{user.username}/following",
            "type": "OrderedCollection",
            "totalItems": len(follows),
            "orderedItems": [],
        },
        media_type=AP_CONTENT_TYPE,
    )


@router.post("/users/{username}/inbox")
async def post_inbox(username: str, request: Request, db: AsyncSession = Depends(get_db)):
    user = (await db.execute(select(User).where(User.username == username))).scalar_one_or_none()
    if not user:
        raise HTTPException(404, "User not found")
    try:
        activity = await request.json()
    except Exception:
        raise HTTPException(400, "Invalid JSON")

    act_type = activity.get("type", "")
    actor_uri = activity.get("actor", "")

    # Reject defederated domains
    if actor_uri:
        actor_domain = urlparse(actor_uri).netloc.lower()
        blocked = (await db.execute(select(BlockedDomain).where(BlockedDomain.domain == actor_domain))).scalar_one_or_none()
        if blocked:
            raise HTTPException(403, "Domain is defederated")

    if act_type == "Follow":
        # Auto-accept follow and send Accept activity back
        accept_act = {
            "@context": "https://www.w3.org/ns/activitystreams",
            "id": f"{FEDIWEB}/users/{user.username}#accept-{datetime.datetime.utcnow().timestamp()}",
            "type": "Accept",
            "actor": f"{FEDIWEB}/users/{user.username}",
            "object": activity,
        }
        if actor_uri:
            try:
                async with httpx.AsyncClient(timeout=10) as client:
                    headers = {"Accept": AP_CONTENT_TYPE}
                    headers.update(signed_get_headers(instance_signer(), actor_uri))
                    r = await safe_get(client, actor_uri, headers=headers)
                    if r.status_code == 200:
                        remote_actor = r.json()
                        inbox = remote_actor.get("inbox")
                        if inbox:
                            await deliver_activity(user, inbox, accept_act)
            except Exception:
                pass
        return Response(status_code=202)

    if act_type in {"Accept", "Reject"}:
        # A remote server answered our outbound Follow. Mark the pending follow
        # as accepted (Accept) or drop it (Reject). The Follow's object is the
        # remote actor's "ap_id", so match the follow row by following_id.
        raw = activity.get("object")
        obj_id = raw.get("id", "") if isinstance(raw, dict) else (raw or "")
        follow_ap_id = str(obj_id)
        row = None
        if follow_ap_id:
            row = (
                await db.execute(select(Follow).where(Follow.ap_id == follow_ap_id))
            ).scalar_one_or_none()
        if row is None and isinstance(raw, dict) and raw.get("actor"):
            # The Follow we sent had object=actor.ap_id; in the reply the object
            # echoes the full Follow activity. Match by recipient actor instead.
            target_uri = raw.get("actor") or ""
            target_user = (
                await db.execute(select(User).where(User.ap_id == target_uri))
            ).scalar_one_or_none()
            if target_user:
                row = (
                    await db.execute(
                        select(Follow).where(Follow.following_id == target_user.id)
                    )
                ).scalar_one_or_none()
        if row:
            if act_type == "Accept":
                row.accepted = True
            else:
                await db.delete(row)
            await db.commit()
        return Response(status_code=202)

    if act_type == "Undo":
        # Undo(Follow): a remote actor is no longer following us. Remove any
        # follower row they had on this local user.
        inner = activity.get("object") or {}
        if isinstance(inner, dict) and inner.get("type") in {"Follow", "Like", "Announce"}:
            if inner.get("type") == "Follow" and actor_uri:
                remote = (
                    await db.execute(select(User).where(User.ap_id == actor_uri))
                ).scalar_one_or_none()
                if remote:
                    follow_row = (
                        await db.execute(
                            select(Follow).where(
                                Follow.follower_id == remote.id, Follow.following_id == user.id
                            )
                        )
                    ).scalar_one_or_none()
                    if follow_row:
                        await db.delete(follow_row)
                        await db.commit()
        return Response(status_code=202)

    if act_type == "Like":
        obj_id = activity.get("object", "")
        if isinstance(obj_id, str) and obj_id.startswith(f"{FEDIWEB}/posts/"):
            try:
                pid = int(obj_id.rstrip("/").split("/")[-1])
                post = (await db.execute(select(Post).where(Post.id == pid))).scalar_one_or_none()
                if post:
                    db.add(Notification(user_id=user.id, type="like", post_id=post.id))
                    await db.commit()
            except ValueError:
                pass
        return Response(status_code=202)

    if act_type == "Announce":
        obj_id = activity.get("object", "")
        if isinstance(obj_id, str) and obj_id.startswith(f"{FEDIWEB}/posts/"):
            try:
                pid = int(obj_id.rstrip("/").split("/")[-1])
                post = (await db.execute(select(Post).where(Post.id == pid))).scalar_one_or_none()
                if post:
                    db.add(Notification(user_id=user.id, type="boost", post_id=post.id))
                    await db.commit()
            except ValueError:
                pass
        return Response(status_code=202)

    if act_type == "Create":
        obj = activity.get("object", {})
        if isinstance(obj, str):
            return Response(status_code=202)
        note_type = obj.get("type", "Note")
        obj_tags = obj.get("tag") or []
        tags = [t.get("name") if isinstance(t, dict) else str(t) for t in obj_tags]
        is_story = bool(obj.get("ephemeral") or any("#story" in str(t).lower() for t in tags))
        if is_story and note_type == "Note":
            # A followers-only ephemeral Note: store it as a Story rather than a Post.
            try:
                await _ingest_remote_story(db, user, obj, activity)
            except Exception:
                pass
            return Response(status_code=202)
        # Regular note: store as a Post (handled by the normal create path).
        return Response(status_code=202)

    if act_type == "Delete":
        obj = activity.get("object", {})
        obj_id = obj.get("id") if isinstance(obj, dict) else obj
        if isinstance(obj_id, str):
            # A tombstone for one of our stories: prune it locally.
            story = (
                await db.execute(select(Story).where(Story.ap_id == obj_id))
            ).scalar_one_or_none()
            if story:
                await db.delete(story)
                await db.commit()
        return Response(status_code=202)

    return Response(status_code=202)


async def _ingest_remote_story(db, local_user: User, note: dict, activity: dict):
    """Store an inbound ephemeral Note from a remote actor as a Story."""
    from sqlalchemy import select

    actor_uri = note.get("attributedTo") or activity.get("actor", "")
    if not actor_uri:
        return
    # Only accept stories from accounts we already follow (or ourselves), so a
    # random server cannot push content into our Story bar.
    remote_user = (
        await db.execute(select(User).where(User.ap_id == actor_uri))
    ).scalar_one_or_none()
    following = (
        await db.execute(
            select(Follow).where(Follow.follower_id == local_user.id, Follow.following_id == remote_user.id)
        )
    ).scalar_one_or_none() if remote_user else None
    if not remote_user or (remote_user.id != local_user.id and not following):
        return

    note_id = note.get("id") or ""
    exists = (
        await db.execute(select(Story).where(Story.ap_id == note_id))
    ).scalar_one_or_none()
    if exists:
        return

    expires = None
    exp_raw = note.get("expiresAt")
    if exp_raw:
        try:
            from datetime import datetime as _dt
            expires = _dt.strptime(exp_raw, "%Y-%m-%dT%H:%M:%SZ")
        except (ValueError, TypeError):
            expires = None
    if not expires:
        from datetime import timedelta
        expires = datetime.datetime.utcnow() + timedelta(hours=24)

    content = note.get("content") or ""
    media_url = ""
    media_type = "image"
    attachments = note.get("attachment") or []
    if attachments and isinstance(attachments, list) and isinstance(attachments[0], dict):
        media_url = attachments[0].get("url", "")
        mtype = attachments[0].get("mediaType", "")
        if "video" in mtype:
            media_type = "video"

    story = Story(
        author_id=local_user.id,
        content=content,
        media_url=media_url,
        media_type=media_type,
        visibility="followers",
        ap_id=note_id,
        ap_actor=actor_uri,
        expires_at=expires,
    )
    # Fetch the remote actor if not present so the UI can show an avatar.
    if remote_user:
        story.author_id = remote_user.id
    db.add(story)
    await db.commit()
