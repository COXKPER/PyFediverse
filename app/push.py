"""Web Push delivery: VAPID signing + RFC 8291 (aes128gcm) encrypted payloads.

Only sends to push services whose endpoints resolve to public hosts (SSRF guard).
Uses `cryptography`, already a dependency, for ECDSA-SHA256 VAPID and ECDH.
"""
import base64
import json
import os
import time
import urllib.parse

import httpx
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from sqlalchemy import select

from app.config import VAPID_KEYS, VAPID_SUBJECT
from app.models import PushSubscription
from app.netguard import safe_get

VAPID_ALGO = "ES256"


class PushError(Exception):
    pass


def _load_vapid():
    """Return (public_b64url, private_key) or raise if VAPID_KEYS is unset."""
    raw = VAPID_KEYS
    if not raw:
        raise PushError("VAPID not configured on this instance")
    try:
        data = json.loads(raw)
        pub_b64 = data.get("public")
        priv_b64 = data.get("private")
    except (ValueError, AttributeError) as exc:
        raise PushError("VAPID_KEYS is not valid JSON") from exc
    if not pub_b64 or not priv_b64:
        raise PushError("VAPID_KEYS missing public/private")
    try:
        priv = serialization.load_der_private_key(
            base64.urlsafe_b64decode(_pad(priv_b64)), password=None
        )
    except Exception as exc:
        raise PushError("Invalid VAPID private key") from exc
    return pub_b64, priv


def _pad(b64: str) -> str:
    return b64 + "=" * (-len(b64) % 4)


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _vapid_headers(endpoint: str, priv, pub_b64: str):
    aud = urllib.parse.urlparse(endpoint).netloc
    expiry = int(time.time()) + 43200
    header = {"typ": "JWT", "alg": VAPID_ALGO}
    payload = {"aud": aud, "exp": expiry, "sub": VAPID_SUBJECT}
    signing_input = _b64url(json.dumps(header).encode()) + "." + _b64url(json.dumps(payload).encode())
    sig = priv.sign(signing_input.encode(), ec.ECDSA(hashes.SHA256()))
    return {"Authorization": "vapid t=" + signing_input + "." + _b64url(sig) + ", k=" + pub_b64}


def _encrypt(payload: bytes, p256dh_b64: str, auth_b64: str) -> bytes:
    """RFC 8291 aes128gcm encryption producing a single self-contained blob."""
    p256dh = base64.urlsafe_b64decode(_pad(p256dh_b64))
    auth_secret = base64.urlsafe_b64decode(_pad(auth_b64))
    ua_public = ec.EllipticCurvePublicKey.from_encoded_point(ec.P256(), p256dh)
    ecdh = ec.generate_private_key(ec.P256())
    salt = os.urandom(16)
    as_public = ecdh.public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
    )

    # HKDF
    def hkdf_extract(salt_, ikm):
        from cryptography.hazmat.primitives import hmac as _hmac
        m = _hmac.HMAC(salt_, hashes.SHA256())
        m.update(ikm)
        return m.finalize()

    prk = hkdf_extract(auth_secret, ecdh.exchange(ec.ECDH(), ua_public))
    key_info = b"WebPush: info\x00" + as_public + p256dh
    cek = _hkdf(prk, b"Content-Encoding: aes128gcm\x00", key_info, 16)
    nonce = _hkdf(prk, b"Content-Encoding: nonce\x00", key_info, 12)

    padded = payload + b"\x02\x00"
    enc = Cipher(algorithms.AES(cek), modes.GCM(nonce)).encryptor()
    ciphertext = enc.update(padded) + enc.finalize()

    header = len(as_public).to_bytes(1, "big") + salt + as_public
    return header + ciphertext + enc.tag


def _hkdf(prk: bytes, info: bytes, key_info: bytes, length: int) -> bytes:
    """HKDF-Expand for the key-derivation steps above."""
    from cryptography.hazmat.primitives import hmac as _hmac
    out = b""
    counter = 1
    while len(out) < length:
        m = _hmac.HMAC(prk, hashes.SHA256())
        m.update(info + key_info + bytes([counter]))
        out += m.finalize()
        counter += 1
    return out[:length]


async def send_push(endpoint: str, p256dh: str, auth: str, title: str, body: str, icon: str = "", url: str = ""):
    """Deliver one notification. Returns without error when VAPID is unconfigured."""
    if not VAPID_KEYS:
        return
    payload = json.dumps({
        "title": title, "body": body, "icon": icon or "/default-avatar.svg", "data": {"url": url or ""},
    }).encode("utf-8")
    pub_b64, priv = _load_vapid()
    encrypted = _encrypt(payload, p256dh, auth)
    headers = _vapid_headers(endpoint, priv, pub_b64)
    headers.update({
        "Content-Type": "application/octet-stream",
        "Content-Encoding": "aes128gcm",
        "TTL": "86400",
        "Urgency": "normal",
    })
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await safe_get(client, endpoint, method="POST", content=encrypted, headers=headers)
        # 404/410 = subscription gone; dropped silently.
        if resp.status_code >= 400 and resp.status_code not in (404, 410):
            raise PushError(f"push service returned HTTP {resp.status_code}")
    except Exception:
        pass


async def notify_user_push(db, user_id: int, title: str, body: str, url: str = ""):
    """Fan out a notification to every push subscription owned by `user_id`."""
    subs = (
        await db.execute(select(PushSubscription).where(PushSubscription.user_id == user_id))
    ).scalars().all()
    for sub in subs:
        await send_push(sub.endpoint, sub.p256dh, sub.auth, title, body, url=url)


def vapid_public_key() -> str:
    """Expose the configured public key for the UI to subscribe with."""
    if VAPID_KEYS:
        try:
            return json.loads(VAPID_KEYS).get("public", "")
        except ValueError:
            return ""
    return ""
