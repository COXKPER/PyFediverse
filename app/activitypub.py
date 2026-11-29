"""ActivityPub protocol endpoints: WebFinger, NodeInfo, Actor, Inbox, Outbox, Followers, Following."""
import base64
import datetime
import hashlib
import json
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
from app.models import BlockedDomain, Boost, Follow, Like, Notification, Post, User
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


def sign_headers(private_key_pem: str, key_id: str, method: str, target_url: str, body: bytes) -> dict[str, str]:
    parsed = urlparse(target_url)
    host = parsed.netloc
    path = parsed.path or "/"
    if parsed.query:
        path += f"?{parsed.query}"
    date_str = datetime.datetime.utcnow().strftime("%a, %d %b %Y %H:%M:%S GMT")
    digest = "SHA-256=" + base64.b64encode(hashlib.sha256(body).digest()).decode("utf-8")
    signing_str = f"(request-target): {method.lower()} {path}\nhost: {host}\ndate: {date_str}\ndigest: {digest}"

    priv = serialization.load_pem_private_key(private_key_pem.encode("utf-8"), password=None)
    sig = priv.sign(signing_str.encode("utf-8"), padding.PKCS1v15(), hashes.SHA256())
    sig_b64 = base64.b64encode(sig).decode("utf-8")
    sig_header = (
        f'keyId="{key_id}",algorithm="rsa-sha256",'
        f'headers="(request-target) host date digest",signature="{sig_b64}"'
    )
    return {
        "Host": host,
        "Date": date_str,
        "Digest": digest,
        "Signature": sig_header,
        "Content-Type": AP_CONTENT_TYPE,
        "Accept": AP_CONTENT_TYPE,
    }


async def deliver_activity(user: User, target_inbox: str, activity: dict):
    if not user.private_key or not target_inbox:
        return
    body = json.dumps(activity).encode("utf-8")
    key_id = f"{FEDIWEB}/users/{user.username}#main-key"
    headers = sign_headers(user.private_key, key_id, "POST", target_inbox, body)
    try:
        await ensure_public_url(target_inbox)
        async with httpx.AsyncClient(timeout=10) as client:
            await client.post(target_inbox, content=body, headers=headers)
    except Exception:
        pass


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
                    r = await safe_get(client, actor_uri, headers={"Accept": AP_CONTENT_TYPE})
                    if r.status_code == 200:
                        remote_actor = r.json()
                        inbox = remote_actor.get("inbox")
                        if inbox:
                            await deliver_activity(user, inbox, accept_act)
            except Exception:
                pass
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

    return Response(status_code=202)
