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

router = APIRouter(prefix="/proxy", tags=["proxy"])

MIME_MAP = {
    ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
    ".gif": "image/gif", ".webp": "image/webp", ".svg": "image/svg+xml",
    ".ico": "image/x-icon", ".avif": "image/avif",
}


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
                media_type=ct,
                headers={"Cache-Control": f"public, max-age={IMAGE_CACHE_MAX_AGE_DAYS * 86400}"},
            )
        else:
            cached.unlink(missing_ok=True)

    # Download
    try:
        async with httpx.AsyncClient(follow_redirects=True, timeout=15) as client:
            resp = await client.get(url)
            resp.raise_for_status()
    except Exception:
        raise HTTPException(502, "Failed to fetch remote image")

    ct = resp.headers.get("content-type", "application/octet-stream")
    if not ct.startswith("image/"):
        raise HTTPException(400, "URL does not point to an image")

    cached.write_bytes(resp.content)
    return Response(
        content=resp.content,
        media_type=ct,
        headers={"Cache-Control": f"public, max-age={IMAGE_CACHE_MAX_AGE_DAYS * 86400}"},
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
