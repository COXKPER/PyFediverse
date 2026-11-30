"""REST API routes for authentication, posts, timelines, users, follows, media, and notifications."""
import datetime
import hashlib
import os
import re
import secrets
import uuid
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from pydantic import BaseModel
from sqlalchemy import delete, desc, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.activitypub import generate_rsa_keypair
from app.auth import create_token, get_current_user, get_optional_user, hash_password, verify_password
from app.config import (
    DOMAIN,
    EMAIL_OK,
    EMAIL_TOKEN_TTL_MINUTES,
    FEDIWEB,
    MAGIC_LINK,
    MAGIC_LINK_TTL_MINUTES,
    REQUIRE_EMAIL_VERIFICATION,
    SITENAME,
    SITE_DESCRIPTION,
    UPLOAD_DIR,
)
from app.database import get_db
from app.mailer import send_magic_link_email, send_verification_email
from app.federation import (
    FederationError,
    fetch_remote_outbox,
    looks_remote,
    resolve_remote_user,
    search_remote,
    split_acct,
)
from app.lua_algo import DEFAULT_LUA_TEMPLATE, rank_posts_with_lua, validate_lua_algorithm
from app.models import (
    Algorithm,
    BlockedDomain,
    Bookmark,
    Boost,
    EmailToken,
    Follow,
    Like,
    Media,
    Mute,
    Notification,
    Post,
    PushSubscription,
    Report,
    Setting,
    Story,
    User,
)

router = APIRouter(prefix="/api", tags=["api"])


def acct_str(u) -> str:
    """Canonical @handle for a user. Local: name@our domain. Remote: always
    keep the @domain (some remote rows store it, some store a bare name)."""
    if not u.is_remote:
        return f"{u.username}@{DOMAIN}"
    name = u.username
    if "@" in name or not u.remote_domain:
        return name
    return f"{name}@{u.remote_domain}"


CATEGORIES = ["general", "gaming", "tech", "music", "art", "news", "sports", "food", "science", "nsfw"]


def _hash_token(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


async def _issue_email_token(db: AsyncSession, email: str, purpose: str, minutes: int, user_id: int | None = None) -> str:
    """Create a single-use token row and return the raw value to put in the link."""
    raw = secrets.token_urlsafe(32)
    db.add(
        EmailToken(
            token_hash=_hash_token(raw),
            email=email.strip().lower(),
            purpose=purpose,
            user_id=user_id,
            expires_at=datetime.datetime.utcnow() + datetime.timedelta(minutes=minutes),
        )
    )
    await db.commit()
    return raw


async def _consume_email_token(db: AsyncSession, raw: str, purpose: str) -> EmailToken | None:
    """Redeem a token exactly once. Expired/used/wrong-purpose tokens are None."""
    if not raw:
        return None
    row = (
        await db.execute(select(EmailToken).where(EmailToken.token_hash == _hash_token(raw)))
    ).scalar_one_or_none()
    if not row or row.purpose != purpose or row.used_at is not None:
        return None
    if row.expires_at <= datetime.datetime.utcnow():
        return None
    row.used_at = datetime.datetime.utcnow()
    await db.commit()
    return row


def _require_verified(user: User):
    """Block writing content until the email is confirmed (opt-in per instance)."""
    if REQUIRE_EMAIL_VERIFICATION and not user.email_verified:
        raise HTTPException(403, "Confirm your email address before posting")


DEFAULT_APPEARANCE = {
    "brand_500": "#6366f1",
    "brand_600": "#4f46e5",
    "brand_700": "#4338ca",
    "bg_light": "#ffffff",
    "bg_dark": "#000000",
}


async def _get_setting(db: AsyncSession, key: str, default: str = "") -> str:
    row = (await db.execute(select(Setting).where(Setting.key == key))).scalar_one_or_none()
    return row.value if row else default


async def _set_setting(db: AsyncSession, key: str, value: str) -> None:
    row = (await db.execute(select(Setting).where(Setting.key == key))).scalar_one_or_none()
    if row:
        row.value = value
    else:
        db.add(Setting(key=key, value=value))
    await db.commit()


async def get_appearance(db: AsyncSession) -> dict:
    import json

    raw = await _get_setting(db, "appearance", "")
    appearance = dict(DEFAULT_APPEARANCE)
    if raw:
        try:
            stored = json.loads(raw)
            if isinstance(stored, dict):
                appearance.update({k: v for k, v in stored.items() if k in DEFAULT_APPEARANCE})
        except ValueError:
            pass
    return appearance


# --- Schemas ---
class RegisterReq(BaseModel):
    username: str
    email: str
    password: str
    display_name: str = ""


class LoginReq(BaseModel):
    username: str
    password: str


class ProfileUpdateReq(BaseModel):
    display_name: Optional[str] = None
    bio: Optional[str] = None
    avatar_url: Optional[str] = None
    header_url: Optional[str] = None

class PasswordChangeReq(BaseModel):
    current_password: str
    new_password: str

class AccountDeleteReq(BaseModel):
    password: str

class AppearanceReq(BaseModel):
    brand_500: str = "#6366f1"
    brand_600: str = "#4f46e5"
    brand_700: str = "#4338ca"
    bg_light: str = "#ffffff"
    bg_dark: str = "#000000"


class PostCreateReq(BaseModel):
    content: str
    content_warning: str = ""
    visibility: str = "public"
    category: str = "general"
    in_reply_to_id: Optional[int] = None
    media_ids: list[int] = []


class StoryCreateReq(BaseModel):
    content: str = ""
    media_id: Optional[int] = None


class PushSubscriptionReq(BaseModel):
    endpoint: str
    p256dh: str
    auth: str


class ReportCreateReq(BaseModel):
    target_user_id: Optional[int] = None
    post_id: Optional[int] = None
    category: str = "other"
    reason: str


class AlgorithmCreateReq(BaseModel):
    name: str
    description: str = ""
    lua_code: str
    is_public: bool = True


class DefederateReq(BaseModel):
    domain: str
    reason: str = ""


class ReportStatusReq(BaseModel):
    status: str


# --- Helpers ---
def proxy_img_url(url: str) -> str:
    if not url:
        return ""
    if url.startswith("/") or url.startswith(FEDIWEB):
        return url
    from urllib.parse import quote
    return f"/proxy/image?url={quote(url, safe='')}"


def serialize_user(
    u: User,
    follower_count: int = 0,
    following_count: int = 0,
    is_following: bool = False,
    follow_pending: bool = False,
) -> dict:
    return {
        "id": u.id,
        "username": u.username,
        "acct": acct_str(u),
        "display_name": u.display_name or u.username,
        "bio": u.bio or "",
        "avatar_url": proxy_img_url(u.avatar_url) if u.avatar_url else "/static/default-avatar.svg",
        "header_url": proxy_img_url(u.header_url) if u.header_url else "",
        "created_at": u.created_at.isoformat() if u.created_at else "",
        "followers_count": follower_count,
        "following_count": following_count,
        "is_following": is_following,
        "follow_pending": follow_pending,
        "is_admin": bool(u.is_admin),
        "is_banned": bool(u.is_banned),
        "is_remote": bool(u.is_remote),
        "email_verified": bool(u.email_verified),
        "remote_url": u.remote_url or "",
        "domain": u.remote_domain or DOMAIN,
    }


async def serialize_post(p: Post, current_user: User | None, db: AsyncSession) -> dict:
    likes_count = (await db.execute(select(func.count(Like.id)).where(Like.post_id == p.id))).scalar() or 0
    boosts_count = (await db.execute(select(func.count(Boost.id)).where(Boost.post_id == p.id))).scalar() or 0
    replies_count = (await db.execute(select(func.count(Post.id)).where(Post.in_reply_to_id == p.id))).scalar() or 0

    liked = False
    boosted = False
    if current_user:
        liked = (
            await db.execute(select(Like).where(Like.post_id == p.id, Like.user_id == current_user.id))
        ).scalar_one_or_none() is not None
        boosted = (
            await db.execute(select(Boost).where(Boost.post_id == p.id, Boost.user_id == current_user.id))
        ).scalar_one_or_none() is not None
        bookmarked = (
            await db.execute(select(Bookmark).where(Bookmark.post_id == p.id, Bookmark.user_id == current_user.id))
        ).scalar_one_or_none() is not None
    else:
        bookmarked = False

    author = p.author
    if not author:
        author = (await db.execute(select(User).where(User.id == p.author_id))).scalar_one()

    media_list = (await db.execute(select(Media).where(Media.post_id == p.id))).scalars().all()

    return {
        "id": p.id,
        "content": p.content,
        "content_warning": p.content_warning or "",
        "visibility": p.visibility,
        "category": p.category or "general",
        "in_reply_to_id": p.in_reply_to_id,
        "pinned": bool(p.pinned),
        "created_at": p.created_at.isoformat() if p.created_at else "",
        "author": {
            "id": author.id,
            "username": author.username,
            "acct": acct_str(author),
            "display_name": author.display_name or author.username,
            "avatar_url": proxy_img_url(author.avatar_url) if author.avatar_url else "/static/default-avatar.svg",
        },
        "media": [
            {"id": m.id, "url": proxy_img_url(m.url), "media_type": m.media_type, "alt_text": m.alt_text}
            for m in media_list
        ],
        "likes_count": likes_count,
        "boosts_count": boosts_count,
        "replies_count": replies_count,
        "liked": liked,
        "boosted": boosted,
        "bookmarked": bookmarked,
    }


async def can_view_post(p: Post, viewer: User | None, db: AsyncSession) -> bool:
    """Visibility rules: public/unlisted for everyone, followers for followers, direct for the author."""
    visibility = p.visibility or "public"
    if visibility in ("public", "unlisted"):
        return True
    if not viewer:
        return False
    if p.author_id == viewer.id:
        return True
    if visibility == "followers":
        return (
            await db.execute(
                select(Follow).where(Follow.follower_id == viewer.id, Follow.following_id == p.author_id)
            )
        ).scalar_one_or_none() is not None
    return False


async def push_notify(db: AsyncSession, user_id: int, title: str, body: str, url: str = ""):
    """Best-effort Web Push fan-out; never blocks the request on push failures."""
    try:
        from app.push import notify_user_push

        await notify_user_push(db, user_id, title, body, url=url)
    except Exception:
        pass


# --- Instance Info ---
@router.get("/instance")
async def instance_info(db: AsyncSession = Depends(get_db)):
    users = (await db.execute(select(func.count(User.id)))).scalar() or 0
    posts = (await db.execute(select(func.count(Post.id)))).scalar() or 0
    from app.config import FEDIWEB_IS_PUBLIC

    return {
        "sitename": SITENAME,
        "description": SITE_DESCRIPTION,
        "fediweb": FEDIWEB,
        "domain": DOMAIN,
        "federation_ok": FEDIWEB_IS_PUBLIC,
        "users_count": users,
        "posts_count": posts,
        "appearance": await get_appearance(db),
        "logo_url": await _get_setting(db, "logo_url", ""),
        "categories": CATEGORIES,
        "email": {
            "ok": EMAIL_OK,
            "magic_link": MAGIC_LINK,
            "require_verification": REQUIRE_EMAIL_VERIFICATION,
        },
    }


# --- Auth ---
@router.post("/auth/register")
async def register(req: RegisterReq, db: AsyncSession = Depends(get_db)):
    username = req.username.strip().lower()
    if not re.match(r"^[a-z0-9_]{2,32}$", username):
        raise HTTPException(400, "Username must be 2-32 lowercase letters, numbers, or underscores")
    if len(req.password) < 6:
        raise HTTPException(400, "Password must be at least 6 characters")

    existing = (
        await db.execute(select(User).where(or_(User.username == username, User.email == req.email.strip())))
    ).scalar_one_or_none()
    if existing:
        raise HTTPException(409, "Username or email already exists")

    pub, priv = generate_rsa_keypair()
    base = f"{FEDIWEB}/users/{username}"
    user = User(
        username=username,
        display_name=req.display_name.strip() or username,
        email=req.email.strip(),
        password_hash=hash_password(req.password),
        public_key=pub,
        private_key=priv,
        ap_id=base,
        inbox_url=f"{base}/inbox",
        outbox_url=f"{base}/outbox",
        followers_url=f"{base}/followers",
        following_url=f"{base}/following",
    )
    db.add(user)
    await db.commit()
    await db.refresh(user)
    # Email verification is optional: when SMTP is configured we mail a link, and
    # only REQUIRE_EMAIL_VERIFICATION=1 actually blocks the account from posting.
    mail_sent = False
    if EMAIL_OK and user.email:
        raw = await _issue_email_token(db, user.email, "verify", EMAIL_TOKEN_TTL_MINUTES, user.id)
        mail_sent = await send_verification_email(user.email, user.username, raw)
        if mail_sent and not REQUIRE_EMAIL_VERIFICATION:
            # Nothing is gated on it, so don't nag the user to confirm.
            user.email_verified = False
            await db.commit()
    token = create_token(user.id)
    return {
        "token": token,
        "user": serialize_user(user),
        "verification_email_sent": mail_sent,
        "require_verification": REQUIRE_EMAIL_VERIFICATION,
    }


@router.post("/auth/verify-email")
async def verify_email(payload: dict, db: AsyncSession = Depends(get_db)):
    """Redeem a signup verification link."""
    row = await _consume_email_token(db, str(payload.get("token") or ""), "verify")
    if not row:
        raise HTTPException(400, "This verification link is invalid or has expired")
    user = (
        await db.execute(select(User).where(User.id == row.user_id))
    ).scalar_one_or_none() if row.user_id else (
        await db.execute(select(User).where(User.email == row.email))
    ).scalar_one_or_none()
    if not user:
        raise HTTPException(400, "No account matches this link")
    user.email_verified = True
    await db.commit()
    await db.refresh(user)
    return {"ok": True, "user": serialize_user(user), "token": create_token(user.id)}


class ChangeEmailReq(BaseModel):
    password: str
    email: str


@router.post("/auth/me/email")
async def change_email(
    req: ChangeEmailReq,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Change the account email. Requires the current password; the new address
    starts unverified and (when SMTP is on) receives a fresh verification link."""
    if not current_user.password_hash or not verify_password(req.password, current_user.password_hash):
        raise HTTPException(403, "Password is incorrect")
    email = req.email.strip().lower()
    if not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", email):
        raise HTTPException(400, "Enter a valid email address")
    taken = (await db.execute(select(User).where(User.email == email, User.id != current_user.id))).scalar_one_or_none()
    if taken:
        raise HTTPException(409, "That email is already in use")
    current_user.email = email
    current_user.email_verified = False
    await db.commit()
    if EMAIL_OK:
        raw = await _issue_email_token(db, email, "verify", EMAIL_TOKEN_TTL_MINUTES, current_user.id)
        await send_verification_email(email, current_user.username, raw)
        # The address stays unverified until the emailed link is used.
    await db.refresh(current_user)
    return {"ok": True, "email": current_user.email, "verified": current_user.email_verified}


@router.post("/auth/resend-verification")
async def resend_verification(current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    if not EMAIL_OK:
        raise HTTPException(400, "This server has no SMTP configured")
    if current_user.email_verified:
        return {"ok": True, "already_verified": True}
    raw = await _issue_email_token(db, current_user.email, "verify", EMAIL_TOKEN_TTL_MINUTES, current_user.id)
    sent = await send_verification_email(current_user.email, current_user.username, raw)
    if not sent:
        raise HTTPException(502, "Could not send the verification email; check SMTP settings")
    return {"ok": True, "already_verified": False}


@router.post("/auth/magic-link")
async def request_magic_link(payload: dict, db: AsyncSession = Depends(get_db)):
    """Mail a one-time sign-in link. Unknown emails get a signup link instead.

    Always answers 200 with the same shape: telling an anonymous caller whether
    an address is registered would leak account membership.
    """
    if not MAGIC_LINK:
        raise HTTPException(400, "Magic-link sign-in is disabled on this server")
    email = str(payload.get("email") or "").strip().lower()
    if not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", email):
        raise HTTPException(400, "Enter a valid email address")
    user = (await db.execute(select(User).where(User.email == email))).scalar_one_or_none()
    raw = await _issue_email_token(db, email, "magic", MAGIC_LINK_TTL_MINUTES, user.id if user else None)
    if not await send_magic_link_email(email, raw, new_account=user is None):
        raise HTTPException(502, "Could not send the sign-in email; check SMTP settings")
    return {"ok": True, "sent": True, "new_account": user is None}


@router.post("/auth/magic-link/consume")
async def consume_magic_link(payload: dict, db: AsyncSession = Depends(get_db)):
    """Sign in with a magic token, or report which signup fields are still needed."""
    row = await _consume_email_token(db, str(payload.get("token") or ""), "magic")
    if not row:
        raise HTTPException(400, "This sign-in link is invalid or has expired")
    user = (
        await db.execute(select(User).where(User.id == row.user_id))
    ).scalar_one_or_none() if row.user_id else (
        await db.execute(select(User).where(User.email == row.email))
    ).scalar_one_or_none()
    if user:
        if user.is_banned:
            raise HTTPException(403, "This account has been banned")
        user.email_verified = True
        await db.commit()
        await db.refresh(user)
        return {"ok": True, "needs_profile": False, "token": create_token(user.id), "user": serialize_user(user)}
    # No account yet: hand back an email-bound signup ticket.
    signup = await _issue_email_token(db, row.email, "signup", MAGIC_LINK_TTL_MINUTES)
    return {"ok": True, "needs_profile": True, "email": row.email, "signup_token": signup}


@router.post("/auth/magic-link/register")
async def register_with_magic_link(payload: dict, db: AsyncSession = Depends(get_db)):
    """Complete a magic-link signup by choosing a username and display name."""
    row = await _consume_email_token(db, str(payload.get("signup_token") or ""), "signup")
    if not row:
        raise HTTPException(400, "This signup link is invalid or has expired")
    username = str(payload.get("username") or "").strip().lower()
    if not re.match(r"^[a-z0-9_]{2,32}$", username):
        raise HTTPException(400, "Username must be 2-32 lowercase letters, numbers, or underscores")
    taken = (await db.execute(select(User).where(or_(User.username == username, User.email == row.email)))).scalar_one_or_none()
    if taken:
        raise HTTPException(409, "That username or email is already registered")
    display_name = str(payload.get("display_name") or "").strip() or username
    pub, priv = generate_rsa_keypair()
    base = f"{FEDIWEB}/users/{username}"
    user = User(
        username=username,
        display_name=display_name[:128],
        email=row.email,
        # Passwordless account: no usable password hash, so password login can
        # never succeed. The user signs in with magic links (or resets later).
        password_hash="",
        email_verified=True,
        public_key=pub,
        private_key=priv,
        ap_id=base,
        inbox_url=f"{base}/inbox",
        outbox_url=f"{base}/outbox",
        followers_url=f"{base}/followers",
        following_url=f"{base}/following",
    )
    db.add(user)
    await db.commit()
    await db.refresh(user)
    return {"ok": True, "token": create_token(user.id), "user": serialize_user(user)}


@router.post("/auth/login")
async def login(req: LoginReq, db: AsyncSession = Depends(get_db)):
    user = (await db.execute(select(User).where(User.username == req.username.strip().lower()))).scalar_one_or_none()
    # Passwordless (magic-link) accounts store no hash: bcrypt would raise on "",
    # so treat a missing hash as a failed password login.
    if not user or not user.password_hash or not verify_password(req.password, user.password_hash):
        raise HTTPException(401, "Invalid username or password")
    if user.is_banned:
        raise HTTPException(403, "This account has been banned")
    token = create_token(user.id)
    return {"token": token, "user": serialize_user(user)}


@router.get("/auth/me")
async def me(current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    fc = (await db.execute(select(func.count(Follow.id)).where(Follow.following_id == current_user.id))).scalar() or 0
    fgc = (await db.execute(select(func.count(Follow.id)).where(Follow.follower_id == current_user.id))).scalar() or 0
    return serialize_user(current_user, fc, fgc)


@router.put("/auth/me")
async def update_me(req: ProfileUpdateReq, current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    if req.display_name is not None:
        current_user.display_name = req.display_name.strip()[:128]
    if req.bio is not None:
        current_user.bio = req.bio.strip()[:1000]
    if req.avatar_url is not None:
        current_user.avatar_url = req.avatar_url.strip()[:512]
    if req.header_url is not None:
        current_user.header_url = req.header_url.strip()[:512]
    await db.commit()
    await db.refresh(current_user)
    return serialize_user(current_user)


# SVG is deliberately absent: it is served from this origin and can carry script.
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp"}
VIDEO_EXTS = {".mp4", ".webm", ".mov", ".m4v"}
MEDIA_EXTS = IMAGE_EXTS | VIDEO_EXTS


def _save_upload(file: UploadFile, data: bytes, max_mb: int = 10) -> str:
    if not file.content_type or not file.content_type.startswith("image/"):
        raise HTTPException(400, "Only image uploads are supported")
    if len(data) > max_mb * 1024 * 1024:
        raise HTTPException(400, f"Image too large (max {max_mb} MB)")
    os.makedirs(UPLOAD_DIR, exist_ok=True)
    ext = Path(file.filename or "img.png").suffix.lower() or ".png"
    if ext not in IMAGE_EXTS:
        ext = ".png"
    fname = f"{uuid.uuid4().hex}{ext}"
    Path(UPLOAD_DIR, fname).write_bytes(data)
    return f"/static/uploads/{fname}"


@router.post("/auth/me/avatar")
async def upload_avatar(
    file: UploadFile = File(...),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    data = await file.read()
    url = _save_upload(file, data, max_mb=5)
    current_user.avatar_url = url
    await db.commit()
    await db.refresh(current_user)
    return serialize_user(current_user)


@router.post("/auth/me/banner")
async def upload_banner(
    file: UploadFile = File(...),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    data = await file.read()
    url = _save_upload(file, data, max_mb=10)
    current_user.header_url = url
    await db.commit()
    await db.refresh(current_user)
    return serialize_user(current_user)


@router.post("/auth/me/password")
async def change_password(
    req: PasswordChangeReq,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    if current_user.is_remote or not current_user.password_hash:
        raise HTTPException(400, "Remote accounts cannot change a password here")
    if not verify_password(req.current_password, current_user.password_hash):
        raise HTTPException(400, "Current password is incorrect")
    new_password = req.new_password.strip()
    if len(new_password) < 6:
        raise HTTPException(400, "New password must be at least 6 characters")
    if new_password == req.current_password:
        raise HTTPException(400, "New password must be different from the current one")
    current_user.password_hash = hash_password(new_password)
    await db.commit()
    return {"ok": True, "message": "Password updated"}


@router.post("/auth/me/export")
async def export_account(current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    posts = (
        await db.execute(select(Post).where(Post.author_id == current_user.id).order_by(desc(Post.created_at)))
    ).scalars().all()
    following = (
        await db.execute(select(Follow).where(Follow.follower_id == current_user.id))
    ).scalars().all()
    target_ids = [f.following_id for f in following]
    following_users = []
    if target_ids:
        following_users = (
            await db.execute(select(User).where(User.id.in_(target_ids)))
        ).scalars().all()
    return {
        "exported_at": datetime.datetime.utcnow().isoformat(),
        "account": {
            "username": current_user.username,
            "acct": acct_str(current_user),
            "display_name": current_user.display_name,
            "bio": current_user.bio,
            "avatar_url": current_user.avatar_url,
            "header_url": current_user.header_url,
            "created_at": current_user.created_at.isoformat() if current_user.created_at else "",
        },
        "posts": [
            {
                "id": p.id,
                "content": p.content,
                "content_warning": p.content_warning,
                "visibility": p.visibility,
                "created_at": p.created_at.isoformat() if p.created_at else "",
            }
            for p in posts
        ],
        "following": [serialize_user(u) for u in following_users],
    }


@router.delete("/auth/me")
async def delete_account(
    req: AccountDeleteReq,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    if current_user.is_admin:
        raise HTTPException(400, "Demote this admin account before deleting it")
    if current_user.password_hash and not verify_password(req.password, current_user.password_hash):
        raise HTTPException(400, "Password is incorrect")

    # Clear dependent rows first so foreign keys stay consistent on every backend.
    await db.execute(delete(Like).where(Like.user_id == current_user.id))
    await db.execute(delete(Boost).where(Boost.user_id == current_user.id))
    await db.execute(
        delete(Follow).where(or_(Follow.follower_id == current_user.id, Follow.following_id == current_user.id))
    )
    await db.execute(
        delete(Notification).where(
            or_(Notification.user_id == current_user.id, Notification.from_user_id == current_user.id)
        )
    )
    await db.execute(delete(Report).where(Report.reporter_id == current_user.id))
    await db.execute(delete(Algorithm).where(Algorithm.author_id == current_user.id))
    await db.execute(delete(Post).where(Post.author_id == current_user.id))
    await db.delete(current_user)
    await db.commit()
    return {"ok": True, "message": "Account deleted"}


# --- Media Upload ---
@router.post("/media/upload")
async def upload_media(
    file: UploadFile = File(...),
    alt_text: str = Form(""),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    ct = file.content_type or ""
    is_video = ct.startswith("video/")
    if not ct.startswith("image/") and not is_video:
        raise HTTPException(400, "Only image or video uploads are supported")
    data = await file.read()
    max_mb = 50 if is_video else 10
    if len(data) > max_mb * 1024 * 1024:
        raise HTTPException(400, f"File too large (max {max_mb} MB)")

    os.makedirs(UPLOAD_DIR, exist_ok=True)
    ext = Path(file.filename or ("vid.mp4" if is_video else "img.png")).suffix.lower()
    if is_video:
        if ext not in VIDEO_EXTS:
            ext = ".mp4"
        kind = "video"
    else:
        if ext not in IMAGE_EXTS:
            ext = ".png"
        kind = "image"
    fname = f"{uuid.uuid4().hex}{ext}"
    Path(UPLOAD_DIR, fname).write_bytes(data)

    url = f"/static/uploads/{fname}"
    media = Media(url=url, media_type=kind, alt_text=alt_text[:512])
    db.add(media)
    await db.commit()
    await db.refresh(media)
    return {"id": media.id, "url": url, "media_type": media.media_type, "alt_text": media.alt_text}


# --- Timelines & Posts ---
@router.get("/timelines/public")
async def public_timeline(
    limit: int = 30,
    offset: int = 0,
    category: str = "",
    replies: str = "exclude",
    scope: str = "local",  # local = this instance only; federated = every known instance
    current_user: User | None = Depends(get_optional_user),
    db: AsyncSession = Depends(get_db),
):
    stmt = (
        select(Post)
        .options(selectinload(Post.author))
        .where(Post.visibility == "public")
        .order_by(desc(Post.created_at))
    )
    if scope == "local":
        stmt = stmt.join(User, User.id == Post.author_id).where(User.is_remote.is_(False))
    elif scope == "federated":
        stmt = stmt.join(User, User.id == Post.author_id).where(User.is_remote.is_(True))
    # scope == "all" (default): no filter, local + federated together.
    if category and category in CATEGORIES:
        stmt = stmt.where(Post.category == category)
    if replies == "exclude":
        stmt = stmt.where(Post.in_reply_to_id.is_(None))
    elif replies == "only":
        stmt = stmt.where(Post.in_reply_to_id.is_not(None))
    posts = (
        await db.execute(stmt.offset(offset).limit(min(limit, 50)))
    ).scalars().all()
    return [await serialize_post(p, current_user, db) for p in posts]


@router.get("/timelines/home")
async def home_timeline(
    limit: int = 30,
    offset: int = 0,
    category: str = "",
    replies: str = "include",
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    following_ids = (
        await db.execute(select(Follow.following_id).where(Follow.follower_id == current_user.id))
    ).scalars().all()
    ids = list(set(following_ids) | {current_user.id})
    stmt = (
        select(Post)
        .options(selectinload(Post.author))
        .where(Post.author_id.in_(ids), Post.visibility != "direct")
        .order_by(desc(Post.created_at))
    )
    if category and category in CATEGORIES:
        stmt = stmt.where(Post.category == category)
    if replies == "exclude":
        stmt = stmt.where(Post.in_reply_to_id.is_(None))
    elif replies == "only":
        stmt = stmt.where(Post.in_reply_to_id.is_not(None))
    posts = (
        await db.execute(stmt.offset(offset).limit(min(limit, 50)))
    ).scalars().all()
    return [await serialize_post(p, current_user, db) for p in posts]


@router.post("/posts")
async def create_post(
    req: PostCreateReq,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    content = req.content.strip()
    if not content and not req.media_ids:
        raise HTTPException(400, "Post content cannot be empty")
    if len(content) > 5000:
        raise HTTPException(400, "Post too long (max 5000 chars)")
    _require_verified(current_user)

    post = Post(
        author_id=current_user.id,
        content=content,
        content_warning=req.content_warning.strip()[:256],
        visibility=req.visibility if req.visibility in {"public", "unlisted", "followers", "direct"} else "public",
        category=req.category if req.category in CATEGORIES else "general",
        in_reply_to_id=req.in_reply_to_id,
    )
    db.add(post)
    await db.commit()
    await db.refresh(post)
    post.ap_id = f"{FEDIWEB}/posts/{post.id}"
    await db.commit()

    # Link uploaded media
    if req.media_ids:
        medias = (await db.execute(select(Media).where(Media.id.in_(req.media_ids)))).scalars().all()
        for m in medias:
            m.post_id = post.id
        await db.commit()

    # Notify parent author on reply
    if req.in_reply_to_id:
        parent = (await db.execute(select(Post).where(Post.id == req.in_reply_to_id))).scalar_one_or_none()
        if parent and parent.author_id != current_user.id:
            db.add(Notification(user_id=parent.author_id, type="reply", from_user_id=current_user.id, post_id=post.id))
            await db.commit()
            await push_notify(
                db, parent.author_id,
                f"@{current_user.username} replied",
                content[:140],
                url=f"/posts/{post.id}",
            )

    # Mention notifications: @name (and @name@domain) in the post text.
    mentioned = set(re.findall(r"@([a-z0-9_]{2,32})(?:@[\w.\-]+)?", content.lower()))
    if mentioned:
        rows = (await db.execute(select(User).where(User.username.in_(mentioned), User.is_remote.is_(False)))).scalars().all()
        for u in rows:
            if u.id == current_user.id:
                continue
            db.add(Notification(user_id=u.id, type="mention", from_user_id=current_user.id, post_id=post.id))
            await push_notify(db, u.id, f"@{current_user.username} mentioned you", content[:140], url=f"/posts/{post.id}")
        if rows:
            await db.commit()

    post_loaded = (
        await db.execute(select(Post).options(selectinload(Post.author)).where(Post.id == post.id))
    ).scalar_one()

    # Federation: push the new post (and any reply) to remote followers / the
    # remote parent author so it shows up on other servers.
    try:
        from app.activitypub import deliver_create
        await deliver_create(db, current_user, post_loaded)
    except Exception:
        pass

    return await serialize_post(post_loaded, current_user, db)


@router.get("/posts/{post_id}")
async def get_post(
    post_id: int,
    current_user: User | None = Depends(get_optional_user),
    db: AsyncSession = Depends(get_db),
):
    post = (await db.execute(select(Post).options(selectinload(Post.author)).where(Post.id == post_id))).scalar_one_or_none()
    if not post:
        raise HTTPException(404, "Post not found")
    if not await can_view_post(post, current_user, db):
        # 404 rather than 403: don't confirm that a hidden post exists.
        raise HTTPException(404, "Post not found")
    replies = (
        await db.execute(
            select(Post).options(selectinload(Post.author)).where(Post.in_reply_to_id == post_id).order_by(Post.created_at)
        )
    ).scalars().all()
    data = await serialize_post(post, current_user, db)
    data["replies"] = [
        await serialize_post(r, current_user, db)
        for r in replies
        if await can_view_post(r, current_user, db)
    ]
    return data


@router.delete("/posts/{post_id}")
async def delete_post(
    post_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    post = (await db.execute(select(Post).where(Post.id == post_id))).scalar_one_or_none()
    if not post:
        raise HTTPException(404, "Post not found")
    if post.author_id != current_user.id and not current_user.is_admin:
        raise HTTPException(403, "Not allowed")
    await db.delete(post)
    await db.commit()
    return {"ok": True}


@router.post("/posts/{post_id}/like")
async def toggle_like(
    post_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    post = (await db.execute(select(Post).where(Post.id == post_id))).scalar_one_or_none()
    if not post:
        raise HTTPException(404, "Post not found")
    if not await can_view_post(post, current_user, db):
        raise HTTPException(404, "Post not found")
    existing = (
        await db.execute(select(Like).where(Like.post_id == post_id, Like.user_id == current_user.id))
    ).scalar_one_or_none()
    like_ap_id = existing.ap_id if existing else f"{FEDIWEB}/users/{current_user.username}/likes/{post_id}"
    if existing:
        await db.delete(existing)
        liked = False
    else:
        db.add(Like(user_id=current_user.id, post_id=post_id, ap_id=like_ap_id))
        liked = True
        if post.author_id != current_user.id:
            db.add(Notification(user_id=post.author_id, type="like", from_user_id=current_user.id, post_id=post_id))
            await push_notify(
                db, post.author_id,
                f"@{current_user.username} liked your post",
                post.content[:140],
                url=f"/posts/{post_id}",
            )
    await db.commit()
    # Federation: tell the post's author / our followers about the Like.
    try:
        from app.activitypub import deliver_like
        await deliver_like(db, current_user, post, unlike=not liked, ap_id=like_ap_id)
    except Exception:
        pass
    count = (await db.execute(select(func.count(Like.id)).where(Like.post_id == post_id))).scalar() or 0
    return {"liked": liked, "likes_count": count}


@router.post("/posts/{post_id}/boost")
async def toggle_boost(
    post_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    post = (await db.execute(select(Post).where(Post.id == post_id))).scalar_one_or_none()
    if not post:
        raise HTTPException(404, "Post not found")
    if not await can_view_post(post, current_user, db):
        raise HTTPException(404, "Post not found")
    existing = (
        await db.execute(select(Boost).where(Boost.post_id == post_id, Boost.user_id == current_user.id))
    ).scalar_one_or_none()
    boost_ap_id = existing.ap_id if existing else f"{FEDIWEB}/users/{current_user.username}/announces/{post_id}"
    if existing:
        await db.delete(existing)
        boosted = False
    else:
        db.add(Boost(user_id=current_user.id, post_id=post_id, ap_id=boost_ap_id))
        boosted = True
        if post.author_id != current_user.id:
            db.add(Notification(user_id=post.author_id, type="boost", from_user_id=current_user.id, post_id=post_id))
            await push_notify(
                db, post.author_id,
                f"@{current_user.username} boosted your post",
                post.content[:140],
                url=f"/posts/{post_id}",
            )
    await db.commit()
    # Federation: announce the boost (or Undo) so it shows up on other servers.
    try:
        from app.activitypub import deliver_boost
        await deliver_boost(db, current_user, post, unboost=not boosted, ap_id=boost_ap_id)
    except Exception:
        pass
    count = (await db.execute(select(func.count(Boost.id)).where(Boost.post_id == post_id))).scalar() or 0
    return {"boosted": boosted, "boosts_count": count}


# --- Users & Follows ---
@router.get("/users")
async def search_users(
    q: str = "",
    current_user: User | None = Depends(get_optional_user),
    db: AsyncSession = Depends(get_db),
):
    query = q.strip()
    if not query:
        users = (
            await db.execute(
                select(User).where(User.is_remote.is_(False)).order_by(desc(User.created_at)).limit(20)
            )
        ).scalars().all()
        return [serialize_user(u) for u in users]

    if looks_remote(query):
        # Full handle or actor URL: resolve over the network and cache the actor.
        try:
            remote = await resolve_remote_user(db, query, signer=current_user)
        except FederationError as exc:
            raise HTTPException(400, str(exc)) from exc
        return [serialize_user(remote)]

    like_q = f"%{query}%"
    users = (
        await db.execute(
            select(User)
            .where(or_(User.username.ilike(like_q), User.display_name.ilike(like_q)))
            .order_by(User.is_remote, desc(User.created_at))
            .limit(20)
        )
    ).scalars().all()
    return [serialize_user(u) for u in users]


@router.get("/users/search")
async def search_users_across_servers(q: str = "", limit: int = 10, db: AsyncSession = Depends(get_db)):
    """Search local accounts plus remote directories for a keyword."""
    query = q.strip()
    if not query:
        return {"local": [], "remote": [], "domains": []}

    like_q = f"%{query}%"
    local = (
        await db.execute(
            select(User)
            .where(or_(User.username.ilike(like_q), User.display_name.ilike(like_q)))
            .order_by(User.is_remote, desc(User.created_at))
            .limit(limit)
        )
    ).scalars().all()

    remote = []
    if not looks_remote(query):
        try:
            remote = await search_remote(query, limit=limit)
        except Exception:
            remote = []

    from app.federation import directory_domains

    return {
        "local": [serialize_user(u) for u in local],
        "remote": remote,
        "domains": directory_domains(),
    }


@router.get("/users/resolve")
async def resolve_user(
    handle: str,
    current_user: User | None = Depends(get_optional_user),
    db: AsyncSession = Depends(get_db),
):
    """Turn user@server.tld into a cached local profile row."""
    if not looks_remote(handle):
        raise HTTPException(400, "Use the form user@server.tld for remote accounts")
    try:
        remote = await resolve_remote_user(db, handle, signer=current_user)
    except FederationError as exc:
        raise HTTPException(400, str(exc)) from exc
    return serialize_user(remote)


@router.get("/users/{username}")
async def get_user_profile(
    username: str,
    current_user: User | None = Depends(get_optional_user),
    db: AsyncSession = Depends(get_db),
):
    user = (await db.execute(select(User).where(User.username == username))).scalar_one_or_none()
    if not user:
        raise HTTPException(404, "User not found")
    fc = (await db.execute(select(func.count(Follow.id)).where(Follow.following_id == user.id))).scalar() or 0
    fgc = (await db.execute(select(func.count(Follow.id)).where(Follow.follower_id == user.id))).scalar() or 0
    is_following = False
    follow_pending = False
    if current_user:
        follow_row = (
            await db.execute(select(Follow).where(Follow.follower_id == current_user.id, Follow.following_id == user.id))
        ).scalar_one_or_none()
        is_following = follow_row is not None and follow_row.accepted
        follow_pending = follow_row is not None and not follow_row.accepted

    if user.is_remote:
        # An actor row created by _ensure_remote_user (someone who followed us
        # first) has no outbox/inbox URLs. Fetch the actor document once so the
        # profile can pull their posts and later deliveries have an inbox.
        if user.ap_id and (not user.outbox_url or not user.inbox_url):
            try:
                from app.federation import fetch_actor

                actor = await fetch_actor(user.ap_id, signer=current_user)
                user.outbox_url = (actor.get("outbox") or user.outbox_url or "")[:512]
                user.inbox_url = (actor.get("inbox") or user.inbox_url or "")[:512]
                user.followers_url = (actor.get("followers") or user.followers_url or "")[:512]
                user.following_url = (actor.get("following") or user.following_url or "")[:512]
                user.remote_url = (actor.get("url") or user.remote_url or "")[:512]
                await db.commit()
            except Exception:
                # A dead or unreachable actor must still render a profile page.
                pass
        # Remote accounts: posts we already ingested from them (their Notes arrive
        # with our inbox deliveries, and a followed account's outbox is mirrored
        # here) plus their live outbox. Showing only the live outbox made profiles
        # look empty whenever the actor row had no outbox_url — the common case
        # for accounts that followed us first.
        # Also pull the actor's `featured` collection (Mastodon-style pinned
        # posts) so matching mirrored posts render first here too.
        if user.ap_id:
            try:
                from app.federation import _get_json

                actor_doc = await _get_json(user.ap_id, signer=current_user)
                featured_url = (actor_doc or {}).get("featured") if isinstance(actor_doc, dict) else None
                if isinstance(featured_url, str) and featured_url:
                    coll = await _get_json(featured_url, signer=current_user)
                    items = coll.get("orderedItems") if isinstance(coll, dict) else None
                    if items is None and isinstance(coll, dict) and coll.get("first"):
                        first = coll["first"]
                        page_url = first.get("url") if isinstance(first, dict) else first
                        if isinstance(page_url, str) and page_url:
                            page = await _get_json(page_url, signer=current_user)
                            items = page.get("orderedItems") if isinstance(page, dict) else None
                    if isinstance(items, list):
                        for item in items:
                            pid_uri = item.get("id") if isinstance(item, dict) else item
                            if not isinstance(pid_uri, str) or not pid_uri:
                                continue
                            row = (await db.execute(select(Post).where(Post.ap_id == pid_uri))).scalar_one_or_none()
                            if row:
                                row.pinned = True
                        await db.commit()
            except Exception:
                pass  # a dead featured collection must not break the profile
        mirror = (
            await db.execute(
                select(Post)
                .options(selectinload(Post.author))
                .where(Post.author_id == user.id, Post.visibility.in_(("public", "unlisted")))
                .order_by(desc(Post.pinned), desc(Post.created_at))
                .limit(30)
            )
        ).scalars().all()
        outbox = await fetch_remote_outbox(user.outbox_url, signer=current_user)
        seen = {p.ap_id for p in mirror if p.ap_id}
        extra = [r for r in outbox if r.get("id") not in seen]
        return {
            "user": serialize_user(user, fc, fgc, is_following, follow_pending),
            "posts": [await serialize_post(p, current_user, db) for p in mirror],
            "remote_posts": extra,
        }

    if current_user and current_user.id == user.id:
        allowed_visibility = ("public", "unlisted", "followers", "direct")
    elif is_following:
        allowed_visibility = ("public", "unlisted", "followers")
    else:
        allowed_visibility = ("public", "unlisted")
    posts = (
        await db.execute(
            select(Post)
            .options(selectinload(Post.author))
            .where(Post.author_id == user.id, Post.visibility.in_(allowed_visibility))
            .order_by(desc(Post.pinned), desc(Post.created_at))
            .limit(30)
        )
    ).scalars().all()
    boost_rows = (
        await db.execute(
            select(Post, Boost.created_at)
            .join(Boost, Boost.post_id == Post.id)
            .options(selectinload(Post.author))
            .where(Boost.user_id == user.id, Post.visibility == "public")
            .order_by(desc(Boost.created_at))
            .limit(30)
        )
    ).all()
    boosted = []
    for boosted_post, boosted_at in boost_rows:
        item = await serialize_post(boosted_post, current_user, db)
        item["boosted_at"] = boosted_at.isoformat() if boosted_at else ""
        boosted.append(item)
    return {
        "user": serialize_user(user, fc, fgc, is_following),
        "posts": [await serialize_post(p, current_user, db) for p in posts],
        "boosted": boosted,
    }


@router.post("/posts/{post_id}/pin")
async def toggle_pin(
    post_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    post = (await db.execute(select(Post).where(Post.id == post_id))).scalar_one_or_none()
    if not post:
        raise HTTPException(404, "Post not found")
    if post.author_id != current_user.id and not current_user.is_admin:
        raise HTTPException(403, "You can only pin your own posts")
    post.pinned = not post.pinned
    await db.commit()
    return {"ok": True, "pinned": post.pinned}


@router.get("/users/{username}/followers_list")
async def followers_list(username: str, db: AsyncSession = Depends(get_db)):
    user = (await db.execute(select(User).where(User.username == username))).scalar_one_or_none()
    if not user:
        raise HTTPException(404, "User not found")
    rows = (
        await db.execute(
            select(User).join(Follow, Follow.follower_id == User.id)
            .where(Follow.following_id == user.id, Follow.accepted == True)
            .order_by(desc(Follow.id)).limit(200)
        )
    ).scalars().all()
    return [{"username": u.username, "acct": acct_str(u), "display_name": u.display_name or u.username,
             "avatar_url": proxy_img_url(u.avatar_url) if u.avatar_url else "/static/default-avatar.svg",
             "is_remote": bool(u.is_remote)} for u in rows]


@router.get("/users/{username}/following_list")
async def following_list(username: str, db: AsyncSession = Depends(get_db)):
    user = (await db.execute(select(User).where(User.username == username))).scalar_one_or_none()
    if not user:
        raise HTTPException(404, "User not found")
    rows = (
        await db.execute(
            select(User).join(Follow, Follow.following_id == User.id)
            .where(Follow.follower_id == user.id, Follow.accepted == True)
            .order_by(desc(Follow.id)).limit(200)
        )
    ).scalars().all()
    return [{"username": u.username, "acct": acct_str(u), "display_name": u.display_name or u.username,
             "avatar_url": proxy_img_url(u.avatar_url) if u.avatar_url else "/static/default-avatar.svg",
             "is_remote": bool(u.is_remote)} for u in rows]


@router.post("/users/{username}/follow")
async def toggle_follow(
    username: str,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    target = (await db.execute(select(User).where(User.username == username))).scalar_one_or_none()
    if not target:
        raise HTTPException(404, "User not found")
    if target.id == current_user.id:
        raise HTTPException(400, "Cannot follow yourself")
    existing = (
        await db.execute(select(Follow).where(Follow.follower_id == current_user.id, Follow.following_id == target.id))
    ).scalar_one_or_none()
    if existing:
        await db.delete(existing)
        following = False
        # Tell the remote we're no longer following (Undo(Follow)).
        if target.is_remote and target.inbox_url and existing.ap_id:
            from app.activitypub import deliver_activity

            undo_act = {
                "@context": "https://www.w3.org/ns/activitystreams",
                "id": f"{FEDIWEB}/users/{current_user.username}#undo-{uuid.uuid4().hex}",
                "type": "Undo",
                "actor": f"{FEDIWEB}/users/{current_user.username}",
                "object": {
                    "id": existing.ap_id,
                    "type": "Follow",
                    "actor": f"{FEDIWEB}/users/{current_user.username}",
                    "object": target.ap_id or target.username,
                },
            }
            await deliver_activity(current_user, target.inbox_url, undo_act)
    else:
        # Outbound remote follow: mark pending until the remote server Accepts.
        db.add(Follow(follower_id=current_user.id, following_id=target.id, accepted=not target.is_remote))
        following = True
        db.add(Notification(user_id=target.id, type="follow", from_user_id=current_user.id))
        await push_notify(
            db, target.id,
            f"@{current_user.username} followed you",
            "",
            url=f"/@{target.username}",
        )
        if target.is_remote and target.inbox_url:
            from app.activitypub import deliver_activity

            follow_act = {
                "@context": "https://www.w3.org/ns/activitystreams",
                "id": f"{FEDIWEB}/users/{current_user.username}#follow-{uuid.uuid4().hex}",
                "type": "Follow",
                "actor": f"{FEDIWEB}/users/{current_user.username}",
                "object": target.ap_id or target.username,
            }
            ok = await deliver_activity(current_user, target.inbox_url, follow_act)
            if not ok:
                # The remote never got our Follow; don't pretend we're following.
                await db.rollback()
                raise HTTPException(
                    502,
                    "Could not reach the remote server to send the follow request. "
                    "Check that the instance is up and reachable, and that your FEDIWEB URL is public.",
                )
            row = (
                await db.execute(
                    select(Follow).where(
                        Follow.follower_id == current_user.id, Follow.following_id == target.id
                    )
                )
            ).scalar_one_or_none()
            if row:
                row.ap_id = follow_act["id"]
    await db.commit()
    fc = (await db.execute(select(func.count(Follow.id)).where(Follow.following_id == target.id))).scalar() or 0
    return {"following": following, "followers_count": fc}


# --- Notifications ---
@router.get("/notifications")
async def get_notifications(current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    notifs = (
        await db.execute(
            select(Notification).where(Notification.user_id == current_user.id).order_by(desc(Notification.created_at)).limit(40)
        )
    ).scalars().all()
    result = []
    for n in notifs:
        from_user = None
        if n.from_user_id:
            fu = (await db.execute(select(User).where(User.id == n.from_user_id))).scalar_one_or_none()
            if fu:
                from_user = {
                    "username": fu.username,
                    "display_name": fu.display_name or fu.username,
                    "avatar_url": proxy_img_url(fu.avatar_url) if fu.avatar_url else "/static/default-avatar.svg",
                }
        result.append({
            "id": n.id,
            "type": n.type,
            "from_user": from_user,
            "post_id": n.post_id,
            "read": n.read,
            "created_at": n.created_at.isoformat() if n.created_at else "",
        })
    return result


@router.post("/notifications/read")
async def mark_notifications_read(current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    notifs = (
        await db.execute(select(Notification).where(Notification.user_id == current_user.id, Notification.read == False))
    ).scalars().all()
    for n in notifs:
        n.read = True
    await db.commit()
    return {"ok": True}


# --- Reports ---
@router.post("/reports")
async def create_report(
    req: ReportCreateReq,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    reason = req.reason.strip()
    if not reason:
        raise HTTPException(400, "Report reason is required")
    if not req.post_id and not req.target_user_id:
        raise HTTPException(400, "Must specify a post or user to report")

    target_user_id = req.target_user_id
    if req.post_id:
        post = (await db.execute(select(Post).where(Post.id == req.post_id))).scalar_one_or_none()
        if not post:
            raise HTTPException(404, "Post not found")
        if not target_user_id:
            target_user_id = post.author_id

    category = req.category if req.category in {"spam", "harassment", "illegal", "nsfw", "other"} else "other"
    report = Report(
        reporter_id=current_user.id,
        target_user_id=target_user_id,
        post_id=req.post_id,
        category=category,
        reason=reason[:2000],
    )
    db.add(report)
    await db.commit()
    await db.refresh(report)
    return {
        "id": report.id,
        "category": report.category,
        "reason": report.reason,
        "status": report.status,
        "post_id": report.post_id,
        "target_user_id": report.target_user_id,
        "created_at": report.created_at.isoformat() if report.created_at else "",
    }


@router.get("/reports")
async def list_reports(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    stmt = select(Report).order_by(desc(Report.created_at)).limit(50)
    if not current_user.is_admin:
        stmt = stmt.where(Report.reporter_id == current_user.id)
    reports = (await db.execute(stmt)).scalars().all()
    return [
        {
            "id": r.id,
            "category": r.category,
            "reason": r.reason,
            "status": r.status,
            "post_id": r.post_id,
            "target_user_id": r.target_user_id,
            "created_at": r.created_at.isoformat() if r.created_at else "",
        }
        for r in reports
    ]


# --- Custom Lua Algorithms (UGC) ---
@router.get("/algorithms/template")
async def get_algorithm_template():
    return {"lua_code": DEFAULT_LUA_TEMPLATE}


@router.get("/algorithms")
async def list_algorithms(
    current_user: User | None = Depends(get_optional_user),
    db: AsyncSession = Depends(get_db),
):
    stmt = select(Algorithm).order_by(desc(Algorithm.uses_count), desc(Algorithm.created_at))
    if current_user:
        stmt = stmt.where(or_(Algorithm.is_public == True, Algorithm.author_id == current_user.id))
    else:
        stmt = stmt.where(Algorithm.is_public == True)
    algos = (await db.execute(stmt.limit(50))).scalars().all()
    res = []
    for a in algos:
        author = (await db.execute(select(User).where(User.id == a.author_id))).scalar_one_or_none()
        res.append({
            "id": a.id,
            "name": a.name,
            "description": a.description,
            "lua_code": a.lua_code,
            "is_public": a.is_public,
            "uses_count": a.uses_count,
            "created_at": a.created_at.isoformat() if a.created_at else "",
            "author": {
                "id": author.id if author else 0,
                "username": author.username if author else "unknown",
                "display_name": (author.display_name or author.username) if author else "Unknown",
            },
        })
    return res


@router.post("/algorithms")
async def create_algorithm(
    req: AlgorithmCreateReq,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    name = req.name.strip()
    if not name or len(name) > 128:
        raise HTTPException(400, "Algorithm name must be 1-128 chars")
    ok, err = validate_lua_algorithm(req.lua_code)
    if not ok:
        raise HTTPException(400, err)

    algo = Algorithm(
        author_id=current_user.id,
        name=name,
        description=req.description.strip()[:500],
        lua_code=req.lua_code,
        is_public=req.is_public,
    )
    db.add(algo)
    await db.commit()
    await db.refresh(algo)
    return {
        "id": algo.id,
        "name": algo.name,
        "description": algo.description,
        "lua_code": algo.lua_code,
        "is_public": algo.is_public,
        "uses_count": algo.uses_count,
        "created_at": algo.created_at.isoformat() if algo.created_at else "",
        "author": {"id": current_user.id, "username": current_user.username, "display_name": current_user.display_name or current_user.username},
    }


@router.delete("/algorithms/{algo_id}")
async def delete_algorithm(
    algo_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    algo = (await db.execute(select(Algorithm).where(Algorithm.id == algo_id))).scalar_one_or_none()
    if not algo:
        raise HTTPException(404, "Algorithm not found")
    if algo.author_id != current_user.id and not current_user.is_admin:
        raise HTTPException(403, "Not allowed")
    await db.delete(algo)
    await db.commit()
    return {"ok": True}


@router.get("/timelines/algorithm/{algo_id}")
async def algorithm_timeline(
    algo_id: int,
    limit: int = 40,
    offset: int = 0,
    replies: str = "exclude",
    current_user: User | None = Depends(get_optional_user),
    db: AsyncSession = Depends(get_db),
):
    algo = (await db.execute(select(Algorithm).where(Algorithm.id == algo_id))).scalar_one_or_none()
    if not algo:
        raise HTTPException(404, "Algorithm not found")
    if not algo.is_public and (not current_user or algo.author_id != current_user.id):
        raise HTTPException(403, "Algorithm is private")

    algo.uses_count = (algo.uses_count or 0) + 1
    await db.commit()

    stmt = (
        select(Post)
        .options(selectinload(Post.author))
        .where(Post.visibility == "public")
        .order_by(desc(Post.created_at))
    )
    if replies == "exclude":
        stmt = stmt.where(Post.in_reply_to_id.is_(None))
    elif replies == "only":
        stmt = stmt.where(Post.in_reply_to_id.is_not(None))
    posts = (
        await db.execute(stmt.offset(offset).limit(min(limit, 100)))
    ).scalars().all()
    serialized = [await serialize_post(p, current_user, db) for p in posts]
    return rank_posts_with_lua(serialized, algo.lua_code)


# --- Admin Panel API ---
def _require_admin(user: User):
    if not user.is_admin:
        raise HTTPException(403, "Admin privileges required")


@router.post("/admin/logo")
async def upload_logo(
    file: UploadFile = File(...),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Instance logo, shown next to the site name in the header/sidebar."""
    _require_admin(current_user)
    data = await file.read()
    if not file.content_type or not file.content_type.startswith("image/"):
        raise HTTPException(400, "Only image uploads are supported")
    if len(data) > 5 * 1024 * 1024:
        raise HTTPException(413, "Logo too large (max 5MB)")
    ext = Path(file.filename or "logo.png").suffix.lower()
    if ext not in IMAGE_EXTS:
        raise HTTPException(400, "Unsupported logo format")
    name = f"logo{ext}"
    path = os.path.join(UPLOAD_DIR, name)
    with open(path, "wb") as f:
        f.write(data)
    url = f"/static/uploads/{name}"
    await _set_setting(db, "logo_url", url)
    return {"ok": True, "logo_url": url}


@router.delete("/admin/logo")
async def delete_logo(current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    _require_admin(current_user)
    await _set_setting(db, "logo_url", "")
    return {"ok": True, "logo_url": ""}


@router.get("/appearance")
async def read_appearance(db: AsyncSession = Depends(get_db)):
    return await get_appearance(db)


@router.put("/admin/appearance")
async def update_appearance(
    req: AppearanceReq,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    _require_admin(current_user)
    import json
    import re as _re

    hex_re = _re.compile(r"^#[0-9a-fA-F]{6}$")
    values = req.model_dump()
    for key, value in values.items():
        if not hex_re.match(value):
            raise HTTPException(400, f"{key} must be a #rrggbb hex colour")
    await _set_setting(db, "appearance", json.dumps(values))
    await db.commit()
    return await get_appearance(db)


@router.delete("/admin/appearance")
async def reset_appearance(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    _require_admin(current_user)
    await _set_setting(db, "appearance", "")
    await db.commit()
    return await get_appearance(db)


@router.get("/admin/overview")
async def admin_overview(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    _require_admin(current_user)
    users = (await db.execute(select(User).order_by(desc(User.created_at)).limit(100))).scalars().all()
    reports = (await db.execute(select(Report).order_by(desc(Report.created_at)).limit(100))).scalars().all()
    blocked = (await db.execute(select(BlockedDomain).order_by(desc(BlockedDomain.created_at)))).scalars().all()
    return {
        "users": [serialize_user(u) for u in users],
        "reports": [
            {
                "id": r.id,
                "reporter_id": r.reporter_id,
                "target_user_id": r.target_user_id,
                "post_id": r.post_id,
                "category": r.category,
                "reason": r.reason,
                "status": r.status,
                "created_at": r.created_at.isoformat() if r.created_at else "",
            }
            for r in reports
        ],
        "blocked_domains": [
            {"id": b.id, "domain": b.domain, "reason": b.reason, "created_at": b.created_at.isoformat() if b.created_at else ""}
            for b in blocked
        ],
    }


@router.post("/admin/users/{user_id}/ban")
async def admin_toggle_ban(
    user_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    _require_admin(current_user)
    target = (await db.execute(select(User).where(User.id == user_id))).scalar_one_or_none()
    if not target:
        raise HTTPException(404, "User not found")
    if target.id == current_user.id:
        raise HTTPException(400, "Cannot ban yourself")
    target.is_banned = not target.is_banned
    await db.commit()
    return {"id": target.id, "username": target.username, "is_banned": target.is_banned}


@router.post("/admin/users/{user_id}/promote")
async def admin_toggle_promote(
    user_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    _require_admin(current_user)
    target = (await db.execute(select(User).where(User.id == user_id))).scalar_one_or_none()
    if not target:
        raise HTTPException(404, "User not found")
    if target.id == current_user.id:
        raise HTTPException(400, "Cannot demote yourself")
    target.is_admin = not target.is_admin
    await db.commit()
    return {"id": target.id, "username": target.username, "is_admin": target.is_admin}


@router.post("/admin/reports/{report_id}/status")
async def admin_update_report_status(
    report_id: int,
    req: ReportStatusReq,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    _require_admin(current_user)
    rep = (await db.execute(select(Report).where(Report.id == report_id))).scalar_one_or_none()
    if not rep:
        raise HTTPException(404, "Report not found")
    if req.status not in {"open", "resolved", "dismissed"}:
        raise HTTPException(400, "Invalid status")
    rep.status = req.status
    await db.commit()
    return {"id": rep.id, "status": rep.status}


@router.post("/admin/defederate")
async def admin_defederate(
    req: DefederateReq,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    _require_admin(current_user)
    dom = req.domain.strip().lower()
    if not dom or "." not in dom:
        raise HTTPException(400, "Valid domain required")
    existing = (await db.execute(select(BlockedDomain).where(BlockedDomain.domain == dom))).scalar_one_or_none()
    if existing:
        raise HTTPException(409, "Domain already defederated")
    bd = BlockedDomain(domain=dom, reason=req.reason.strip()[:500])
    db.add(bd)
    await db.commit()
    await db.refresh(bd)
    return {"id": bd.id, "domain": bd.domain, "reason": bd.reason}


@router.delete("/admin/defederate/{domain_id}")
async def admin_undefederate(
    domain_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    _require_admin(current_user)
    bd = (await db.execute(select(BlockedDomain).where(BlockedDomain.id == domain_id))).scalar_one_or_none()
    if not bd:
        raise HTTPException(404, "Blocked domain not found")
    await db.delete(bd)
    await db.commit()
    return {"ok": True}


# --- Stories ---
def serialize_story(s: Story, viewer: User | None = None) -> dict:
    """Outbound shape for the Story bar. Never exposes anything but the author's
    username, avatar, content, media and TTL to the requesting viewer."""
    return {
        "id": s.id,
        "author": {
            "username": s.author.username if s.author else (s.ap_actor or "unknown"),
            "display_name": (s.author.display_name or s.author.username) if s.author else (s.ap_actor or "unknown"),
            "avatar_url": proxy_img_url(s.author.avatar_url) if s.author and s.author.avatar_url else "/static/default-avatar.svg",
        },
        "content": s.content,
        "media_url": proxy_img_url(s.media_url) if s.media_url else "",
        "media_type": s.media_type,
        "expires_at": s.expires_at.isoformat() if s.expires_at else "",
        "created_at": s.created_at.isoformat() if s.created_at else "",
        "seen": False,
    }


@router.get("/stories")
async def get_stories(
    current_user: User | None = Depends(get_optional_user),
    db: AsyncSession = Depends(get_db),
):
    """Stories visible to the viewer: own + from followed local accounts. Remote
    stories are federated in as local rows via the inbox and expire on TTL."""
    following_ids: set[int] = {current_user.id} if current_user else set()
    if current_user:
        rows = (
            await db.execute(select(Follow.following_id).where(Follow.follower_id == current_user.id))
        ).scalars().all()
        following_ids |= set(rows)

    now = datetime.datetime.utcnow()
    stories = (
        await db.execute(
            select(Story)
            .options(selectinload(Story.author))
            .where(Story.expires_at > now)
            .where(Story.author_id.in_(following_ids))
            .order_by(desc(Story.created_at))
            .limit(50)
        )
    ).scalars().all()
    return [serialize_story(s, current_user) for s in stories]


@router.post("/stories")
async def create_story(
    req: StoryCreateReq,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    if not req.content.strip() and not req.media_id:
        raise HTTPException(400, "Story needs text or media")
    if len(req.content.strip()) > 2000:
        raise HTTPException(400, "Story content too long (max 2000 chars)")

    media_url = ""
    media_type = "image"
    if req.media_id:
        m = (await db.execute(select(Media).where(Media.id == req.media_id))).scalar_one_or_none()
        if not m or (m.post_id and m.post_id != current_user.id):
            raise HTTPException(404, "Media not found")
        media_url = m.url
        media_type = m.media_type

    story = Story(
        author_id=current_user.id,
        content=req.content.strip(),
        media_url=media_url,
        media_type=media_type,
        visibility="followers",
        expires_at=datetime.datetime.utcnow() + datetime.timedelta(hours=24),
    )
    db.add(story)
    await db.commit()
    await db.refresh(story)
    story.ap_id = f"{FEDIWEB}/stories/{story.id}"
    await db.commit()

    # Federate to followers as a followers-only Note with ephemeral + #story (no as:Public).
    try:
        from app.activitypub import deliver_to_followers, story_note_json
        create_act = {
            "@context": "https://www.w3.org/ns/activitystreams",
            "id": f"{story.ap_id}/activity",
            "type": "Create",
            "actor": f"{FEDIWEB}/users/{current_user.username}",
            "published": story.created_at.strftime("%Y-%m-%dT%H:%M:%SZ") if story.created_at else None,
            "to": [f"{FEDIWEB}/users/{current_user.username}/followers"],
            "cc": [],
            "object": story_note_json(story, current_user),
        }
        await deliver_to_followers(db, current_user, create_act, story)
    except Exception:
        pass
    return serialize_story(story, current_user)


@router.delete("/stories/{story_id}")
async def delete_story(
    story_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    story = (await db.execute(select(Story).where(Story.id == story_id))).scalar_one_or_none()
    if not story:
        raise HTTPException(404, "Story not found")
    if story.author_id != current_user.id and not current_user.is_admin:
        raise HTTPException(403, "Not allowed")
    # Tell followers it is gone.
    try:
        from app.activitypub import deliver_to_followers, story_tombstone_json

        author = (await db.execute(select(User).where(User.id == story.author_id))).scalar_one()
        delete_act = {
            "@context": "https://www.w3.org/ns/activitystreams",
            "id": f"{story.ap_id}#delete-activity",
            "type": "Delete",
            "actor": f"{FEDIWEB}/users/{author.username}",
            "to": [f"{FEDIWEB}/users/{author.username}/followers"],
            "object": story_tombstone_json(story, author),
        }
        await deliver_to_followers(db, author, delete_act, story)
    except Exception:
        pass
    await db.delete(story)
    await db.commit()
    return {"ok": True}


class StoryReplyReq(BaseModel):
    content: str


@router.post("/stories/{story_id}/reply")
async def reply_to_story(
    story_id: int,
    req: StoryReplyReq,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """A reply to a Story: routed into the author's DMs rather than the public feed.

    If the story belongs to a local author this posts a followers/direct Note and
    raises a mention-style notification on their account. If it is a remote story
    we deliver a Create(Note) with inReplyTo pointing at the story's ap_id.
    """
    story = (await db.execute(select(Story).where(Story.id == story_id))).scalar_one_or_none()
    if not story:
        raise HTTPException(404, "Story not found")
    content = req.content.strip()
    if not content:
        raise HTTPException(400, "Reply cannot be empty")
    if len(content) > 2000:
        raise HTTPException(400, "Reply too long (max 2000 chars)")

    author = (await db.execute(select(User).where(User.id == story.author_id))).scalar_one_or_none()
    is_local = author and not author.is_remote
    if is_local and author.id != current_user.id:
        # Local author: land as a mention-style DM notification on their account.
        post = Post(
            author_id=current_user.id,
            content=content,
            visibility="followers",
            category="general",
            in_reply_to_id=None,
        )
        db.add(post)
        await db.commit()
        await db.refresh(post)
        post.ap_id = f"{FEDIWEB}/posts/{post.id}"
        await db.commit()
        db.add(Notification(user_id=author.id, type="mention", from_user_id=current_user.id, post_id=post.id))
        await db.commit()
        await push_notify(db, author.id, f"@{current_user.username} replied to your story", content[:140], url=f"/posts/{post.id}")
        return {"mode": "dm"}

    if author and author.is_remote and author.inbox_url:
        # Remote author: federate a followers-only Create(Note) replying to the story.
        try:
            from app.activitypub import deliver_activity

            note = {
                "@context": "https://www.w3.org/ns/activitystreams",
                "id": f"{FEDIWEB}/posts/story-reply-{uuid.uuid4().hex}",
                "type": "Create",
                "actor": f"{FEDIWEB}/users/{current_user.username}",
                "to": [f"{FEDIWEB}/users/{current_user.username}/followers"],
                "cc": [],
                "object": {
                    "id": f"{FEDIWEB}/posts/story-reply-{uuid.uuid4().hex}",
                    "type": "Note",
                    "attributedTo": f"{FEDIWEB}/users/{current_user.username}",
                    "content": content,
                    "inReplyTo": story.ap_id or story_id,
                    "to": [f"{FEDIWEB}/users/{current_user.username}/followers"],
                },
            }
            await deliver_activity(current_user, author.inbox_url, note)
            return {"mode": "dm"}
        except Exception:
            pass
    return {"mode": "dm"}


# --- Bookmarks ---
@router.get("/bookmarks")
async def list_bookmarks(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    rows = (
        await db.execute(
            select(Post)
            .join(Bookmark, Bookmark.post_id == Post.id)
            .options(selectinload(Post.author))
            .where(Bookmark.user_id == current_user.id)
            .order_by(desc(Bookmark.created_at))
            .limit(50)
        )
    ).scalars().all()
    return [await serialize_post(p, current_user, db) for p in rows]


@router.post("/posts/{post_id}/bookmark")
async def toggle_bookmark(
    post_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    post = (await db.execute(select(Post).where(Post.id == post_id))).scalar_one_or_none()
    if not post:
        raise HTTPException(404, "Post not found")
    if not await can_view_post(post, current_user, db):
        raise HTTPException(404, "Post not found")
    existing = (
        await db.execute(select(Bookmark).where(Bookmark.post_id == post_id, Bookmark.user_id == current_user.id))
    ).scalar_one_or_none()
    if existing:
        await db.delete(existing)
        bookmarked = False
    else:
        db.add(Bookmark(user_id=current_user.id, post_id=post_id))
        bookmarked = True
    await db.commit()
    return {"bookmarked": bookmarked}


# --- Mutes & Blocks ---
@router.post("/users/{username}/mute")
async def toggle_mute(
    username: str,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    target = (await db.execute(select(User).where(User.username == username))).scalar_one_or_none()
    if not target:
        raise HTTPException(404, "User not found")
    if target.id == current_user.id:
        raise HTTPException(400, "Cannot mute yourself")
    existing = (
        await db.execute(select(Mute).where(Mute.user_id == current_user.id, Mute.target_id == target.id))
    ).scalar_one_or_none()
    if existing:
        await db.delete(existing)
        muted = False
    else:
        db.add(Mute(user_id=current_user.id, target_id=target.id))
        muted = True
    await db.commit()
    return {"muted": muted}


@router.get("/mutes")
async def list_mutes(current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    rows = (
        await db.execute(
            select(User).join(Mute, Mute.target_id == User.id).where(Mute.user_id == current_user.id)
        )
    ).scalars().all()
    return [serialize_user(u) for u in rows]


# --- Web Push (Mastodon-compatible /api/v1/push/subscription) ---
@router.get("/v1/push/subscription")
async def get_push_subscription(current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    sub = (
        await db.execute(select(PushSubscription).where(PushSubscription.user_id == current_user.id))
    ).scalars().first()
    if not sub:
        raise HTTPException(404, "No push subscription")
    return serialize_push_subscription(sub)


def serialize_push_subscription(sub: PushSubscription) -> dict:
    return {
        "id": sub.id,
        "endpoint": sub.endpoint,
        "keys": {"p256dh": sub.p256dh, "auth": sub.auth},
    }


@router.post("/v1/push/subscription")
async def create_push_subscription(
    req: PushSubscriptionReq,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    if not req.endpoint.startswith("https://"):
        raise HTTPException(400, "Invalid push endpoint")
    existing = (
        await db.execute(select(PushSubscription).where(PushSubscription.user_id == current_user.id))
    ).scalars().first()
    if existing:
        existing.endpoint = req.endpoint
        existing.p256dh = req.p256dh
        existing.auth = req.auth
    else:
        db.add(PushSubscription(user_id=current_user.id, endpoint=req.endpoint, p256dh=req.p256dh, auth=req.auth))
    await db.commit()
    sub = (
        await db.execute(select(PushSubscription).where(PushSubscription.user_id == current_user.id))
    ).scalars().first()
    return serialize_push_subscription(sub)


@router.put("/v1/push/subscription")
async def update_push_subscription(
    req: PushSubscriptionReq,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await create_push_subscription(req, current_user, db)


@router.delete("/v1/push/subscription")
async def delete_push_subscription(current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    subs = (
        await db.execute(select(PushSubscription).where(PushSubscription.user_id == current_user.id))
    ).scalars().all()
    for sub in subs:
        await db.delete(sub)
    await db.commit()
    return {"ok": True}


@router.get("/v1/push/public_key")
async def get_vapid_public_key():
    from app.push import vapid_public_key

    return {"public_key": vapid_public_key()}
