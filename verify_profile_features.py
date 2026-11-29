"""Profile/social features check: follow lists, pinning, change email, logo.

In-process (no network, no sockets). SMTP senders are intercepted.
"""
import asyncio
import io
import os
import sys
import uuid

assert os.environ.get("DATABASE_URL"), "needs DATABASE_URL set to the server's DB"


async def main() -> int:
    import app.mailer as mailer

    async def fake_send(*args, **kw):
        return True

    mailer.send_verification_email = fake_send
    mailer.send_magic_link_email = fake_send

    import app.api as api_mod
    api_mod.EMAIL_OK = True
    api_mod.MAGIC_LINK = True

    from app.database import init_db, async_session
    from app.main import app
    from app.models import User, Post, Follow
    from sqlalchemy import select

    await init_db()
    import httpx
    n = uuid.uuid4().hex[:6]
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test", timeout=15) as c:
        async def reg(name):
            r = await c.post("/api/auth/register", json={
                "username": name, "email": f"{name}@example.com", "password": "supersecret123"})
            assert r.status_code == 200, r.text
            return {"Authorization": f"Bearer {r.json()['token']}"}

        ah = await reg(f"pa{n}")
        bh = await reg(f"pb{n}")
        ch = await reg(f"pc{n}")

        # b and c follow a
        for h in (bh, ch):
            r = await c.post(f"/api/users/pa{n}/follow", headers=h)
            assert r.status_code == 200, r.text
        r = await c.post(f"/api/users/pb{n}/follow", headers=ah)
        assert r.status_code == 200

        # Follow lists
        fl = (await c.get(f"/api/users/pa{n}/followers_list")).json()
        assert {u["username"] for u in fl} == {f"pb{n}", f"pc{n}"}, fl
        assert all(u["acct"].endswith(f"@{api_mod.DOMAIN}") for u in fl), fl
        fg = (await c.get(f"/api/users/pa{n}/following_list")).json()
        assert {u["username"] for u in fg} == {f"pb{n}"}, fg

        # Pin flow: pin own post, appears first with pinned=True; other user forbidden.
        pid = (await c.post("/api/posts", headers=ah, json={"content": "pin me", "visibility": "public"})).json()["id"]
        other_pid = (await c.post("/api/posts", headers=bh, json={"content": "not mine", "visibility": "public"})).json()["id"]
        r = await c.post(f"/api/posts/{other_pid}/pin", headers=ah)
        assert r.status_code == 403, r.text
        r = await c.post(f"/api/posts/{pid}/pin", headers=ah)
        assert r.status_code == 200 and r.json()["pinned"] is True, r.text
        profile = (await c.get(f"/api/users/pa{n}")).json()
        assert profile["posts"][0]["id"] == pid and profile["posts"][0]["pinned"] is True, profile["posts"][0]

        # Change email: wrong password refused, then works and flips unverified.
        r = await c.post("/api/auth/me/email", headers=ah, json={"password": "wrong!", "email": f"new{n}@example.com"})
        assert r.status_code == 403, r.text
        r = await c.post("/api/auth/me/email", headers=ah, json={"password": "supersecret123", "email": f"new{n}@example.com"})
        assert r.status_code == 200 and r.json()["email"] == f"new{n}@example.com", r.text
        assert r.json()["verified"] is False
        me = (await c.get("/api/auth/me", headers=ah)).json()
        assert me["email_verified"] is False, me  # email itself is never serialized

        # Admin logo upload (png magic bytes) + delete.
        r = await c.post("/api/auth/register", json={
            "username": f"ad{n}", "email": f"ad{n}@example.com", "password": "supersecret123"})
        ah_admin = {"Authorization": f"Bearer {r.json()['token']}"}
        async with async_session() as db:
            u = (await db.execute(select(User).where(User.username == f"ad{n}"))).scalar_one()
            u.is_admin = True
            await db.commit()
        png = b"\x89PNG\r\n\x1a\n" + b"0" * 64
        r = await c.post("/api/admin/logo", headers=ah_admin,
                         files={"file": ("logo.png", io.BytesIO(png), "image/png")})
        assert r.status_code == 200 and r.json()["logo_url"].endswith(".png"), r.text
        info = (await c.get("/api/instance")).json()
        assert info["logo_url"].endswith(".png"), info["logo_url"]
        r = await c.delete("/api/admin/logo", headers=ah_admin)
        assert r.status_code == 200
        info = (await c.get("/api/instance")).json()
        assert info["logo_url"] == "", info["logo_url"]
        # Non-admin refused.
        r = await c.post("/api/admin/logo", headers=ah,
                         files={"file": ("logo.png", io.BytesIO(png), "image/png")})
        assert r.status_code == 403, r.text

        # Mention notifications: post mentioning pb -> mention row exists.
        r = await c.post("/api/posts", headers=ah, json={"content": f"hello @pb{n}!", "visibility": "public"})
        assert r.status_code == 200, r.text
        notifs = (await c.get("/api/notifications", headers=bh)).json()
        assert any(x["type"] == "mention" for x in notifs), notifs

    print("verify_profile_features: OK")
    return 0

if __name__ == "__main__":
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        pass
    else:
        raise RuntimeError("run as a script")
    sys.exit(asyncio.run(main()))
