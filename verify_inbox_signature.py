"""Inbound HTTP Signature verification check (in-process, no network).

- A correctly signed POST to a user inbox is accepted (202).
- A tampered Signature is rejected (401) in strict mode.
- Unsigned POSTs remain accepted for peer compatibility.
- With strict mode off, a bad signature is accepted (logs a warning) so proxy
  host rewrites can never break federation.
The signer's actor document is served by a fake safe_get, so no network/SSRF.
"""
import asyncio
import json
import os
import uuid

import httpx

assert os.environ.get("DATABASE_URL"), "needs DATABASE_URL set"

async def register(c, name):
    r = await c.post("/api/auth/register", json={
        "username": name, "email": f"{name}@example.com",
        "password": "supersecret123", "display_name": name.title(),
    })
    r.raise_for_status()
    return {"Authorization": f"Bearer {r.json()['token']}"}

async def main() -> int:
    os.environ["AP_STRICT_SIGNATURES"] = "1"
    from app.database import init_db
    from app.main import app
    import app.activitypub as ap

    await init_db()

    suffix = uuid.uuid4().hex[:6]
    remote = f"https://rm.example/users/s{suffix}"
    pub_pem, priv_pem = ap.generate_rsa_keypair()

    class FakeResp:
        status_code = 200
        def json(self):
            return {
                "id": remote, "type": "Person", "inbox": f"{remote}/inbox",
                "publicKey": {"id": f"{remote}#main-key", "owner": remote, "publicKeyPem": pub_pem},
            }

    async def fake_safe_get(client, url, **kwargs):
        return FakeResp()

    async def fake_public(url):
        return url

    ap.safe_get = fake_safe_get
    ap.ensure_public_url = fake_public

    activity = {
        "@context": "https://www.w3.org/ns/activitystreams",
        "id": f"{remote}/activities/like1", "type": "Like",
        "actor": remote, "object": "https://example.invalid/posts/1",
    }
    inbox = f"/users/bo{suffix}/inbox"
    body = json.dumps(activity).encode()

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test", timeout=15) as c:
        await register(c, f"bo{suffix}")

        r = await c.post(inbox, json=activity)
        assert r.status_code == 202, r.text

        hdrs = ap.sign_request(priv_pem, f"{remote}#main-key", "POST", f"http://test{inbox}", body=body)
        hdrs["Content-Type"] = ap.AP_CONTENT_TYPE
        r = await c.post(inbox, content=body, headers=hdrs)
        assert r.status_code == 202, r.text

        bad = dict(hdrs)
        bad["Signature"] = hdrs["Signature"][:-4] + "AAAA"
        r = await c.post(inbox, content=body, headers=bad)
        assert r.status_code == 401, r.text

        # Non-strict (default deployed behavior) tolerates proxy rewrites.
        os.environ["AP_STRICT_SIGNATURES"] = "0"
        r = await c.post(inbox, content=body, headers=bad)
        assert r.status_code == 202, r.text

    print("verify_inbox_signature: OK")
    return 0

if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
