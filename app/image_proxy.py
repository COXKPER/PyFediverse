"""Image proxy with download cache and 3-day retention."""
import hashlib
import os
import time
import datetime
import asyncio
from pathlib import Path
import httpx
from fastapi import APIRouter, Response, HTTPException
from app.config import IMAGE_CACHE_DIR, IMAGE_CACHE_MAX_AGE_DAYS
from app.netguard import BlockedURL, safe_get

router = APIRouter(prefix="/proxy", tags=["proxy"])

MIME_MAP = {
    ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
    ".gif": "image/gif", ".webp": "image/webp", ".svg": "image/svg+xml",
    ".ico": "image/x-icon", ".avif": "image/avif",
    ".mp4": "video/mp4", ".webm": "video/webm", ".mov": "video/quicktime", ".m4v": "video/mp4",
}

_SAFE_HEADERS = {"X-Content-Type-Options": "nosniff", "Content-Security-Policy": "default-src 'none'; sandbox"}


def _safe_type(content_type: str) -> str:
    """SVG (and anything unrecognised) is scriptable in-origin, so serve it as bytes."""
    if content_type.startswith("image/") and "svg" not in content_type:
        return content_type
    if content_type.startswith("video/"):
        return content_type
    return "application/octet-stream"


def _cache_path(url: str) -> Path:
    h = hashlib.sha256(url.encode()).hexdigest()
    ext = ""
    for e in MIME_MAP:
        if e in url.lower():
            ext = e
            break
    if not ext:
        ext = ".bin"
    return Path(IMAGE_CACHE_DIR) / f"{h}{ext}"


@router.get("/image")
async def proxy_image(url: str):
    """Fetch remote image, cache locally, serve from cache."""
    if not url:
        raise HTTPException(400, "url required")

    os.makedirs(IMAGE_CACHE_DIR, exist_ok=True)
    cached = _cache_path(url)

    # Serve from cache if fresh
    if cached.exists():
        age = time.time() - cached.stat().st_mtime
        if age < IMAGE_CACHE_MAX_AGE_DAYS * 86400:
            ext = cached.suffix.lower()
            ct = MIME_MAP.get(ext, "application/octet-stream")
            return Response(
                content=cached.read_bytes(),
                media_type=_safe_type(ct),
                headers={
                    "Cache-Control": f"public, max-age={IMAGE_CACHE_MAX_AGE_DAYS * 86400}",
                    **_SAFE_HEADERS,
                },
            )
        else:
            cached.unlink(missing_ok=True)

    # Download
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            resp = await safe_get(client, url)
            resp.raise_for_status()
    except BlockedURL:
        raise HTTPException(400, "URL is not allowed")
    except Exception:
        raise HTTPException(502, "Failed to fetch remote image")

    ct = resp.headers.get("content-type", "application/octet-stream")
    if not ct.startswith("image/") and not ct.startswith("video/"):
        raise HTTPException(400, "URL does not point to an image or video")

    cached.write_bytes(resp.content)
    return Response(
        content=resp.content,
        media_type=_safe_type(ct),
        headers={
            "Cache-Control": f"public, max-age={IMAGE_CACHE_MAX_AGE_DAYS * 86400}",
            **_SAFE_HEADERS,
        },
    )


async def cleanup_expired_cache():
    """Remove cached images older than retention period."""
    cache = Path(IMAGE_CACHE_DIR)
    if not cache.exists():
        return
    cutoff = time.time() - IMAGE_CACHE_MAX_AGE_DAYS * 86400
    removed = 0
    for f in cache.iterdir():
        if f.is_file() and f.stat().st_mtime < cutoff:
            f.unlink(missing_ok=True)
            removed += 1
    return removed
