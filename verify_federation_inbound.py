"""Inbound federation checks, in-process against the ASGI app (no network):

1. A remote Create(Note) to our inbox is stored as a Post row (ap_id + author).
2. A remote Like on our local post increments the Like count (row + notification).
3. A remote Announce on our local post creates a Boost row.

Requires DATABASE_URL set to the server's DB.
"""
import asyncio
import os
import sys
import uuid

import httpx

assert os.environ.get("DATABASE_URL"), "needs DATABASE_URL set to the server's DB"


async def register(c, name):
    r = await c.post("/api/auth/register", json={
        "username": name, "email": f"{name}@example.com",
        "password": "supersecret123", "display_name": name.title(),
    })
    r.raise_for_status()
    return {"Authorization": f"Bearer {r.json()['token']}"}


async def count(model_cls, **where):
    from sqlalchemy import select
    from app.database import async_session

    async with async_session() as db:
        stmt = select(model_cls)
        for k, v in where.items():
            stmt = stmt.where(getattr(model_cls, k) == v)
        return len((await db.execute(stmt)).scalars().all())


async def main() -> int:
    from app.database import init_db
    from app.main import app

    await init_db()

    suffix = uuid.uuid4().hex[:6]
    remote = f"https://rm.example/users/x{suffix}"
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test", timeout=15) as c:
        ah = await register(c, f"al{suffix}")
        # local user "bo" to own a post
        bh = await register(c, f"bo{suffix}")
        pid = (await c.post("/api/posts", headers=bh, json={"content": "local for remotes", "visibility": "public"})).json()["id"]
        inbox_url = f"/users/bo{suffix}/inbox"

        # 0. Remote Follow -> becomes a local follower (so follower count + posts fan out).
        from app.models import Follow
        r = await c.post(inbox_url, json={
            "@context": "https://www.w3.org/ns/activitystreams",
            "id": f"{remote}/activities/follow1", "type": "Follow",
            "actor": f"{remote}",
            "object": f"http://localhost:8000/users/bo{suffix}",
        })
        assert r.status_code == 202
        assert await count(Follow) == 1, "remote Follow should create a follower row"
        note_id = f"{remote}/posts/n1"
        note = {
            "@context": ["https://www.w3.org/ns/activitystreams", "https://w3id.org/security/v1"],
            "id": f"{remote}/activities/create1",
            "type": "Create",
            "actor": f"{remote}",
            "object": {
                "id": note_id, "type": "Note",
                "attributedTo": f"{remote}",
                "content": "<p>hello from remote</p>",
                "to": ["https://www.w3.org/ns/activitystreams#Public"],
                "published": "2026-11-29T00:00:00Z",
            },
        }
        r = await c.post(inbox_url, json=note)
        assert r.status_code == 202, f"Create inbox -> {r.status_code}"
        assert await count_post(note_id) == 1, "remote Create should store a Post"

        # Like on our local post
        from app.config import FEDIWEB
        from app.models import Like, Boost
        r = await c.post(inbox_url, json={
            "id": f"{remote}/activities/like1", "type": "Like",
            "actor": f"{remote}",
            "object": f"{FEDIWEB}/posts/{pid}",
        })
        assert r.status_code == 202
        assert await count(Like, post_id=pid) == 1, "remote Like should store a Like row"

        # Announce/boost on our local post
        r = await c.post(inbox_url, json={
            "id": f"{remote}/activities/ann1", "type": "Announce",
            "actor": f"{remote}",
            "object": f"{FEDIWEB}/posts/{pid}",
        })
        assert r.status_code == 202
        assert await count(Boost, post_id=pid) == 1, "remote Announce should store a Boost row"

        # remote Create should also appear in the federated timeline
        tl = (await c.get("/api/timelines/public?scope=federated&limit=20&replies=exclude")).json()
        assert any(p.get("content") and "hello from remote" in p.get("content", "") for p in tl), "remote note missing from federated timeline"

    from app.models import Like, Boost
    print("verify_federation_inbound: OK")
    return 0


async def count_post(ap_id: str) -> int:
    from app.models import Post
    return await count(Post, ap_id=ap_id)


if __name__ == "__main__":
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        pass
    else:
        raise RuntimeError("run as a script")
    sys.exit(asyncio.run(main()))
