"""Outbound request guard: only public HTTP(S) hosts may be fetched (SSRF protection)."""
import asyncio
import ipaddress
import socket
from urllib.parse import urlparse

MAX_REDIRECTS = 3
_REDIRECT_CODES = {301, 302, 303, 307, 308}


class BlockedURL(ValueError):
    """Raised when a URL points at a non-public address."""


def _is_public(ip: ipaddress._BaseAddress) -> bool:
    return not (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_reserved
        or ip.is_multicast
        or ip.is_unspecified
    )


async def ensure_public_url(url: str) -> str:
    """Validate scheme and reject hosts resolving to loopback/private/link-local ranges."""
    parsed = urlparse(url or "")
    if parsed.scheme not in {"http", "https"}:
        raise BlockedURL("Only http(s) URLs can be fetched")
    host = parsed.hostname
    if not host:
        raise BlockedURL("URL has no host")
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(host, None)
    except socket.gaierror as exc:
        raise BlockedURL(f"Could not resolve {host}") from exc
    for info in infos:
        ip = ipaddress.ip_address(info[4][0].split("%")[0])
        if not _is_public(ip):
            raise BlockedURL(f"{host} resolves to a non-public address")
    return url


async def safe_get(client, url: str, **kwargs):
    """GET/POST that re-validates every redirect hop against the public-host rule."""
    method = kwargs.pop("method", "GET").lower()
    for _ in range(MAX_REDIRECTS + 1):
        await ensure_public_url(url)
        resp = await getattr(client, method)(url, follow_redirects=False, **kwargs)
        location = resp.headers.get("location")
        if resp.status_code in _REDIRECT_CODES and location:
            url = str(resp.url.join(location))
            continue
        return resp
    raise BlockedURL("Too many redirects")
