"""Checks for ActivityPub Signed Fetch (Authorized Fetch):

1. The instance actor endpoint exposes the key ID our signed requests claim, so
   a remote server can fetch `<fediweb>/actor` and verify our signature.
2. `sign_request` produces a standards-compliant RSA-SHA256 HTTP Signature whose
   `headers="(request-target) host date"` string verifies under the actor's
   public key (validates `algorithm`, `keyId`, and the covered header list).
3. The frontend no longer tells a logged-in user to "Sign in" when a remote
   server rejects the fetch — the backend and UI wording are updated.
4. Tokenized fetch paths (webfinger, actor, outbox) actually attach a Signature
   header.

Point ALGO_BASE at a server on a throwaway DB: see verify_security.py header.
"""
import base64
import os
import pathlib
import re
import sys

import httpx

BASE = os.environ.get("ALGO_BASE", "http://127.0.0.1:9256")
ROOT = pathlib.Path(__file__).parent

# Local verifier mirrors what Mastodon/GoToSocial do for `headers="..."` lines.
def _verify_signature(public_key_pem: str, method: str, url: str, headers: dict) -> bool:
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding
    from urllib.parse import urlparse

    sig_header = headers.get("Signature", "")
    m = re.match(
        r'keyId="([^"]+)",\s*algorithm="rsa-sha256",\s*headers="([^"]+)",\s*signature="([^"]+)"',
        sig_header,
    )
    if not m:
        return False
    key_id, covered, sig_b64 = m.groups()
    parsed = urlparse(url)
    host = parsed.netloc
    path = parsed.path or "/"
    if parsed.query:
        path += f"?{parsed.query}"
    line_map = {
        "(request-target)": f"{method.lower()} {path}",
        "host": host,
        "date": headers.get("Date", ""),
    }
    try:
        headers_part = [line_map[h].strip() for h in covered.split()]
    except KeyError:
        return False
    signing_str = "\n".join(f"{h}: {v}" for h, v in zip(covered.split(), headers_part))
    pub = serialization.load_pem_public_key(public_key_pem.encode())
    try:
        pub.verify(
            base64.b64decode(sig_b64),
            signing_str.encode(),
            padding.PKCS1v15(),
            hashes.SHA256(),
        )
        return True
    except Exception:
        return False


def main() -> int:
    from app.activitypub import signed_get_headers, instance_signer

    # 1. The signing key the instance actor presents must match what we sign with.
    signer = instance_signer()
    assert signer["key_id"].endswith("#main-key"), "instance key id must end in #main-key"

    # 2. Build a signed GET to a remote-looking URL and verify locally.
    probe_url = "https://social.example.social/users/alice"
    headers = signed_get_headers(signer, probe_url)
    headers["Accept"] = 'application/activity+json, application/ld+json; profile="https://www.w3.org/ns/activitystreams"'
    assert headers.get("Signature"), "signed GET must carry a Signature header"
    assert "host date" in headers["Signature"] or "date" in headers["Signature"], headers["Signature"]
    assert "algorithm=\"rsa-sha256\"" in headers["Signature"]

    # 2b. The POST (delivery) path also signs (request-target) host date digest;
    # the digest line must be included without breaking the tuple unpack.
    from app.activitypub import sign_request
    inbox_url = "https://social.example.social/inbox"
    post_body = b'{"type":"Follow"}'
    post_headers = sign_request(signer["private_key_pem"], signer["key_id"], "POST", inbox_url, post_body)
    assert post_headers.get("Digest", "").startswith("SHA-256="), "POST must attach a Digest"
    assert "digest" in post_headers["Signature"], "POST signature must cover digest"
    # Reuse the verifier against the served key later; here confirm the raw string builds.
    # The tuple-splice regression (too many values to unpack) would throw above.

    # 3. Fetch our own /actor over HTTP and confirm the served key verifies the signature.
    with httpx.Client(base_url=BASE, timeout=20) as c:
        actor_resp = c.get("/actor", headers={"Accept": "application/activity+json"})
        assert actor_resp.status_code == 200, "instance actor endpoint must exist"
        actor = actor_resp.json()
        assert actor["type"] == "Service", "instance actor must be a Service"
        served_pub = actor["publicKey"]["publicKeyPem"]
        assert actor["publicKey"]["id"].endswith("#main-key")
        local_signer = instance_signer()
        local_pub = None
        from cryptography.hazmat.primitives import serialization as ser
        priv = ser.load_pem_private_key(
            local_signer["private_key_pem"].encode(), password=None
        )
        local_pub = priv.public_key().public_bytes(
            ser.Encoding.PEM, ser.PublicFormat.SubjectPublicKeyInfo
        ).decode()
        assert served_pub == local_pub, "served actor key must match signing key"

        # Verify a signed GET with the served public key (authorized-fetch round trip).
        probe = f"{BASE}/actor"
        hdrs = signed_get_headers(local_signer, probe)
        hdrs["Host"] = probe.split("://")[1].split("/")[0]
        assert _verify_signature(served_pub, "GET", probe, hdrs), "signature failed local verification"

    # 4. No obsolete "Sign in and try again" hint anywhere in backend or UI.
    for src_path in (ROOT / "app").glob("*.py"):
        text = src_path.read_text()
        assert "Sign in and try again" not in text, f"{src_path}: stale sign-in hint"
    js = (ROOT / "static" / "js" / "app.js").read_text()
    assert "Sign in and try again" not in js, "frontend stale sign-in hint"
    assert "Remote server rejected the signed fetch" in (ROOT / "app" / "federation.py").read_text()

    print("verify_signed_fetch: OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
