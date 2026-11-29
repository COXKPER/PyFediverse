"""Timeline scope + remote acct check (in-process, no network)."""
import asyncio
import os
import uuid
import httpx
import sys

async def main() -> int:
    from app.database import init_db, async_session
    from app.main import app
    from app.models import User, Post
    await init_db()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test", timeout=15) as c:
        n = uuid.uuid4().hex[:6]
        r = await c.post("/api/auth/register", json={
            "username": f"all{n}", "email": f"all{n}@x.com", "password": "supersecret123"})
        ah = {"Authorization": f"Bearer {r.json()['token']}"}
        (await c.post("/api/posts", headers=ah, json={
            "content": "local post hi", "visibility": "public"})).raise_for_status()
        async with async_session() as db:
            bob = User(username=f"bob{n}", display_name="Bob", email=f"b{n}@e.com", password_hash="",
                       is_remote=True, remote_domain=f"r{n}.example",
                       ap_id=f"https://r{n}.example/users/bob", inbox_url="", outbox_url="", public_key="")
            db.add(bob)
            await db.flush()
            db.add(Post(author_id=bob.id, content="remote post hi", visibility="public",
                        category="general", ap_id=f"https://r{n}.example/p/1"))
            await db.commit()
        items = (await c.get("/api/timelines/public?scope=all")).json()
        assert any("local post hi" in p["content"] for p in items), items
        assert any("remote post hi" in p["content"] for p in items), items
        rl = (await c.get("/api/timelines/public?scope=local")).json()
        assert all("remote post hi" not in p["content"] for p in rl), rl
        ra = [p["author"] for p in items if p["content"] == "remote post hi"][0]
        assert ra["acct"] == f"bob{n}@r{n}.example", ra["acct"]
        print("timeline all-scope + remote acct: OK")
    return 0

if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
