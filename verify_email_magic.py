"""Email verification + magic-link sign-in checks (in-process, no network).

Covers:
- Register sends a verification email when SMTP is configured (captured, not sent).
- The emailed verify link marks the account verified and is single-use.
- MAGIC_LINK flow: request -> consume (existing user => token; unknown email =>
  signup ticket -> register with username/display name -> logged in).
- Password login is refused for passwordless accounts.
- /api/instance advertises email capabilities so the UI can show/hide the button.

SMTP sending is intercepted at the mailer boundary (no sockets involved), and
REQUIRE_EMAIL_VERIFICATION=1 is exercised in a second app import.
"""
import asyncio
import os
import sys
import uuid

assert os.environ.get("DATABASE_URL"), "needs DATABASE_URL set to the server's DB"

CAPTURED = []


async def main() -> int:
    import app.mailer as mailer

    async def fake_send(*args, **_kw):
        # Capture whatever the endpoint passed; the token is the last str arg.
        CAPTURED.append(tuple(a for a in args if isinstance(a, str)))
        return True

    mailer.send_verification_email = fake_send
    mailer.send_magic_link_email = fake_send

    import app.api as api_mod
    api_mod.EMAIL_OK = True
    api_mod.MAGIC_LINK = True
    api_mod.REQUIRE_EMAIL_VERIFICATION = False
    # Rebind the names the endpoints actually read at call time.
    send_ver = fake_send
    send_magic = fake_send
    api_mod.send_verification_email = send_ver
    api_mod.send_magic_link_email = send_magic

    from app.database import init_db, async_session
    from app.main import app
    from app.models import User
    from sqlalchemy import select

    await init_db()
    import httpx
    n = uuid.uuid4().hex[:6]
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test", timeout=15) as c:
        # 1. Instance advertises email capability.
        info = (await c.get("/api/instance")).json()
        assert info["email"]["ok"] is True and info["email"]["magic_link"] is True, info["email"]

        # 2. Register mails a verification link.
        r = await c.post("/api/auth/register", json={
            "username": f"ev{n}", "email": f"ev{n}@example.com",
            "password": "supersecret123", "display_name": "EV"})
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["verification_email_sent"] is True
        tok = CAPTURED[-1][-1]

        # 3. Redeem the link -> verified. Second use fails (single-use).
        r1 = await c.post("/api/auth/verify-email", json={"token": tok})
        assert r1.status_code == 200 and r1.json()["user"]["email_verified"] is True, r1.text
        r2 = await c.post("/api/auth/verify-email", json={"token": tok})
        assert r2.status_code == 400, r2.text

        # 4. Magic link for an existing user -> login token.
        r = await c.post("/api/auth/magic-link", json={"email": f"ev{n}@example.com"})
        assert r.status_code == 200 and r.json()["new_account"] is False, r.text
        mtok = CAPTURED[-1][-1]
        r = await c.post("/api/auth/magic-link/consume", json={"token": mtok})
        assert r.status_code == 200 and r.json()["needs_profile"] is False and r.json()["token"], r.text

        # 5. Magic link for an unknown email -> signup ticket -> register.
        r = await c.post("/api/auth/magic-link", json={"email": f"new{n}@example.com"})
        assert r.status_code == 200 and r.json()["new_account"] is True, r.text
        mtok = CAPTURED[-1][-1]
        r = await c.post("/api/auth/magic-link/consume", json={"token": mtok})
        assert r.status_code == 200 and r.json()["needs_profile"] is True, r.text
        signup = r.json()["signup_token"]
        r = await c.post("/api/auth/magic-link/register", json={
            "signup_token": signup, "username": f"ml{n}", "display_name": "Magic User"})
        assert r.status_code == 200 and r.json()["user"]["email_verified"] is True, r.text
        ml_token = r.json()["token"]
        me = (await c.get("/api/auth/me", headers={"Authorization": f"Bearer {ml_token}"})).json()
        assert me["username"] == f"ml{n}", me

        # 6. Password login refused for the passwordless account.
        r = await c.post("/api/auth/login", json={"username": f"ml{n}", "password": "whatever1"})
        assert r.status_code == 401, r.text

        # 7. Expired/garbage tokens are rejected, not 500.
        r = await c.post("/api/auth/magic-link/consume", json={"token": "nonsense"})
        assert r.status_code == 400, r.text

    # 8. REQUIRE_EMAIL_VERIFICATION=1 gates posting until verified.
    api_mod.REQUIRE_EMAIL_VERIFICATION = True
    async with httpx.AsyncClient(transport=transport, base_url="http://test", timeout=15) as c:
        r = await c.post("/api/auth/register", json={
            "username": f"gv{n}", "email": f"gv{n}@example.com", "password": "supersecret123"})
        ah = {"Authorization": f"Bearer {r.json()['token']}"}
        r = await c.post("/api/posts", headers=ah, json={"content": "should be blocked"})
        assert r.status_code == 403, r.text
        tok = CAPTURED[-1][-1]
        r = await c.post("/api/auth/verify-email", json={"token": tok})
        ah2 = {"Authorization": f"Bearer {r.json()['token']}"}
        r = await c.post("/api/posts", headers=ah2, json={"content": "verified post"})
        assert r.status_code == 200, r.text

    print("verify_email_magic: OK")
    return 0

if __name__ == "__main__":
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        pass
    else:
        raise RuntimeError("run as a script")
    sys.exit(asyncio.run(main()))
