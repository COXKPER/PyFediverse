"""Remote actor resolution over ActivityPub (WebFinger + actor + outbox)."""
import html as html_lib
import os
import re
from urllib.parse import quote, urlparse

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.activitypub import instance_signer, signed_get_headers, user_signer
from app.config import DOMAIN, FEDIWEB
from app.models import BlockedDomain, User
from app.netguard import BlockedURL, safe_get

AP_ACCEPT = 'application/activity+json, application/ld+json; profile="https://www.w3.org/ns/activitystreams"'
_TAG_RE = re.compile(r"<[^>]+>")


class FederationError(Exception):
    pass


def split_acct(raw: str):
    """Parse 'alice@example.social', '@alice@example.social' or an actor URL."""
    value = (raw or "").strip().lstrip("@")
    if not value:
        return None
    if value.startswith("http://") or value.startswith("https://"):
        parsed = urlparse(value)
        parts = [p for p in parsed.path.split("/") if p]
        if parts and parts[0] == "users" and len(parts) > 1:
            return parts[1], parsed.netloc.lower()
        if parts and parts[0].startswith("@"):
            return parts[0][1:], parsed.netloc.lower()
        return None
    if "@" in value:
        name, domain = value.rsplit("@", 1)
        name, domain = name.strip(), domain.strip().lower()
        if name and domain and "." in domain:
            return name, domain
    return None


def looks_remote(raw: str) -> bool:
    parts = split_acct(raw)
    return bool(parts and parts[1] != DOMAIN)


def plain_text(value: str) -> str:
    """Remote notes are HTML; strip tags so we can render them safely as text."""
    if not value:
        return ""
    text = re.sub(r"<br\s*/?>", "\n", value, flags=re.I)
    text = re.sub(r"</p>", "\n", text, flags=re.I)
    text = _TAG_RE.sub("", text)
    return html_lib.unescape(text).strip()


async def is_blocked(db: AsyncSession, domain: str) -> bool:
    row = (
        await db.execute(select(BlockedDomain).where(BlockedDomain.domain == domain))
    ).scalar_one_or_none()
    return row is not None


async def webfinger_actor(acct: str) -> str:
    parts = split_acct(acct)
    if not parts:
        raise FederationError("Use the form user@server.tld")
    username, domain = parts
    url = f"https://{domain}/.well-known/webfinger?resource=acct:{quote(username)}@{quote(domain)}"
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            headers = {"Accept": "application/jrd+json, application/json"}
            # WebFinger often sits behind the same authorized-fetch gate; sign with
            # the instance actor so locked-down servers can still resolve us.
            headers.update(signed_get_headers(instance_signer(), url))
            resp = await safe_get(client, url, headers=headers)
    except (httpx.HTTPError, BlockedURL) as exc:
        raise FederationError(f"Could not reach {domain}") from exc
    if resp.status_code != 200:
        raise FederationError(f"{domain} did not answer WebFinger (HTTP {resp.status_code})")
    try:
        data = resp.json()
    except ValueError as exc:
        raise FederationError(f"{domain} returned an invalid WebFinger document") from exc
    for link in data.get("links", []):
        if link.get("rel") == "self" and "activity+json" in (link.get("type") or ""):
            href = link.get("href")
            if href:
                return href
    raise FederationError(f"{acct} is not an ActivityPub account")


async def _ap_get(client, url: str, signer: dict | None) -> "httpx.Response":
    """Signed ActivityPub GET. `signer` is the local key to sign with; falls back
    to the instance actor so anonymous fetches still carry a valid signature."""
    headers = {"Accept": AP_ACCEPT}
    if signer is None:
        signer = instance_signer()
    headers.update(signed_get_headers(signer, url))
    return await safe_get(client, url, headers=headers)


def _signer_for(user) -> dict | None:
    """A local user's signing identity, or the instance actor when anonymous."""
    return user_signer(user) or instance_signer()


async def fetch_actor(actor_url: str, signer=None) -> dict:
    """Fetch an actor document with a valid HTTP Signature (authorized fetch)."""
    identity = _signer_for(signer)
    headers = {"Accept": AP_ACCEPT}
    headers.update(signed_get_headers(identity, actor_url))
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await safe_get(client, actor_url, headers=headers)
    except (httpx.HTTPError, BlockedURL) as exc:
        raise FederationError("Could not fetch that account") from exc
    if resp.status_code in (401, 403):
        # The remote server rejected *our signature*, not the requester's login.
        raise FederationError("Remote server rejected the signed fetch or requires authorized access")
    if resp.status_code != 200:
        raise FederationError(f"Account lookup failed (HTTP {resp.status_code})")
    try:
        data = resp.json()
    except ValueError as exc:
        raise FederationError("That account returned an invalid document") from exc
    if not isinstance(data, dict) or not data.get("inbox"):
        raise FederationError("That account is not a valid ActivityPub actor")
    return data


async def _signed_get(client, url: str, signer=None) -> "httpx.Response":
    """Signed GET for outbox/other AP resources (back-compat API)."""
    return await _ap_get(client, url, _signer_for(signer))


def _actor_image(actor: dict, key: str) -> str:
    value = actor.get(key)
    if isinstance(value, dict):
        return value.get("url") or ""
    if isinstance(value, list) and value:
        first = value[0]
        if isinstance(first, dict):
            return first.get("url") or ""
        if isinstance(first, str):
            return first
    if isinstance(value, str):
        return value
    return ""


async def resolve_remote_user(db: AsyncSession, acct: str, signer=None) -> User:
    """Find (or fetch and cache) a remote actor as a local User row."""
    parts = split_acct(acct)
    if not parts:
        raise FederationError("Use the form user@server.tld")
    username, domain = parts
    if domain == DOMAIN:
        raise FederationError("That account is local, search without a domain")
    if await is_blocked(db, domain):
        raise FederationError(f"{domain} is defederated from this instance")

    handle = f"{username}@{domain}"
    existing = (
        await db.execute(select(User).where(User.username == handle))
    ).scalar_one_or_none()
    if existing:
        return existing

    actor_url = await webfinger_actor(handle)
    actor = await fetch_actor(actor_url, signer=signer)

    public_key = actor.get("publicKey")
    pem = public_key.get("publicKeyPem", "") if isinstance(public_key, dict) else ""

    remote = User(
        username=handle,
        display_name=(actor.get("name") or actor.get("preferredUsername") or username)[:128],
        email=handle,
        password_hash="",
        bio=plain_text(actor.get("summary") or "")[:1000],
        avatar_url=_actor_image(actor, "icon")[:512],
        header_url=_actor_image(actor, "image")[:512],
        is_remote=True,
        remote_domain=domain,
        ap_id=(actor.get("id") or actor_url)[:512],
        # Human profile page (distinct from the JSON ap_id).
        remote_url=(actor.get("url") or "")[:512],
        inbox_url=(actor.get("inbox") or "")[:512],
        outbox_url=(actor.get("outbox") or "")[:512],
        followers_url=(actor.get("followers") or "")[:512],
        following_url=(actor.get("following") or "")[:512],
        public_key=pem,
    )
    db.add(remote)
    try:
        await db.commit()
    except Exception:
        await db.rollback()
        existing = (
            await db.execute(select(User).where(User.username == handle))
        ).scalar_one_or_none()
        if existing:
            return existing
        raise
    await db.refresh(remote)
    return remote


async def fetch_remote_outbox(actor_outbox: str, limit: int = 20, signer=None) -> list:
    if not actor_outbox:
        return []
    data = await _get_json(actor_outbox, signer)
    if not isinstance(data, dict):
        return []

    items = data.get("orderedItems") or data.get("items")
    # Mastodon-style outboxes are paged: the root only holds a `first` link.
    if items is None and data.get("first"):
        first = data["first"]
        page_url = first.get("url") if isinstance(first, dict) else first
        if isinstance(page_url, str) and page_url:
            page = await _get_json(page_url, signer)
            if isinstance(page, dict):
                items = page.get("orderedItems") or page.get("items")
    if not isinstance(items, list):
        return []

    notes = []
    for item in items:
        obj = item
        if isinstance(item, dict) and item.get("type") in {"Create", "Announce"}:
            obj = item.get("object") or {}
        if not isinstance(obj, dict) or obj.get("type") != "Note":
            continue
        notes.append({
            "id": str(obj.get("id") or ""),
            "content": plain_text(obj.get("content") or "")[:5000],
            "content_warning": plain_text(obj.get("summary") or "")[:256],
            "published": str(obj.get("published") or ""),
            "url": str(obj.get("url") or obj.get("id") or ""),
        })
        if len(notes) >= limit:
            break
    return notes


async def _get_json(url: str, signer=None):
    identity = _signer_for(signer)
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            headers = {"Accept": AP_ACCEPT}
            headers.update(signed_get_headers(identity, url))
            resp = await safe_get(client, url, headers=headers)
    except (httpx.HTTPError, BlockedURL):
        return None
    if resp.status_code != 200:
        return None
    try:
        return resp.json()
    except ValueError:
        return None


def directory_domains() -> list:
    """Optional comma-separated list in .env, used for keyword search across servers."""
    raw = os.getenv("FEDERATION_SEARCH_DOMAINS", "")
    return [d.strip().lower() for d in raw.split(",") if d.strip()]


async def search_remote(query: str, limit: int = 10) -> list:
    """Best-effort remote directory search for a bare keyword (Mastodon /api/v2/search)."""
    results = []
    seen = set()
    for domain in directory_domains():
        try:
            async with httpx.AsyncClient(timeout=8) as client:
                resp = await safe_get(
                    client,
                    f"https://{domain}/api/v2/search",
                    params={"q": query, "type": "accounts", "limit": limit, "resolve": "false"},
                    headers={"Accept": "application/json"},
                )
        except (httpx.HTTPError, BlockedURL):
            continue
        if resp.status_code != 200:
            continue
        try:
            payload = resp.json()
        except ValueError:
            continue
        for account in payload.get("accounts") or []:
            acct = account.get("acct") or ""
            if not acct:
                continue
            if "@" not in acct:
                acct = f"{acct}@{domain}"
            if acct in seen:
                continue
            seen.add(acct)
            results.append({
                "acct": acct,
                "username": acct.split("@")[0],
                "display_name": plain_text(account.get("display_name") or "") or acct.split("@")[0],
                "avatar_url": account.get("avatar") or "",
                "bio": plain_text(account.get("note") or "")[:300],
                "domain": domain,
            })
            if len(results) >= limit:
                return results
    return results


def actor_handle(user: User) -> str:
    return user.username if user.is_remote else f"{user.username}@{DOMAIN}"


def profile_url(user: User) -> str:
    return user.ap_id or f"{FEDIWEB}/users/{user.username}"
