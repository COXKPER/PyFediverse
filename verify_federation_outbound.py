"""Outbound federation wiring checks, run in-process against the ASGI app.

The delivery helpers (deliver_create / deliver_like / deliver_boost) are
replaced with spies so the test verifies the *wiring* deterministically: a post
must invoke deliver_create, a like deliver_like, a boost deliver_boost, and a
reply deliver_create with a post that has in_reply_to_id. Network/SSRF are not
involved, so no loopback or netguard tricks are needed.

Requires DATABASE_URL set to the server's DB.
"""
import asyncio
import os
import sys
import uuid

import httpx

assert os.environ.get("DATABASE_URL"), "needs DATABASE_URL set to the server's DB"

CALLS = []


async def spy_deliver_create(db, author, post):
    CALLS.append(("deliver_create", post.id, post.in_reply_to_id))


async def spy_deliver_like(db, liker, post, unlike=False, ap_id=""):
    CALLS.append(("deliver_like", post.id, unlike))


async def spy_deliver_boost(db, booster, post, unboost=False, ap_id=""):
    CALLS.append(("deliver_boost", post.id, unboost))


async def register(c, name):
    r = await c.post("/api/auth/register", json={
        "username": name, "email": f"{name}@example.com",
        "password": "supersecret123", "display_name": name.title(),
    })
    r.raise_for_status()
    return {"Authorization": f"Bearer {r.json()['token']}"}


async def main() -> int:
    from app.database import init_db
    from app.main import app
    import app.activitypub as _ap

    await init_db()  # ASGITransport doesn't run the lifespan startup
    _ap.deliver_create = spy_deliver_create
    _ap.deliver_like = spy_deliver_like
    _ap.deliver_boost = spy_deliver_boost
    global CALLS
    CALLS = []

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test", timeout=15) as c:
        ah = await register(c, f"al{uuid.uuid4().hex[:6]}")

        # 1. New post -> deliver_create called once.
        pid = (await c.post("/api/posts", headers=ah, json={
            "content": "wiring check", "visibility": "public",
        })).json()["id"]
        assert CALLS == [("deliver_create", pid, None)], CALLS

        # 2. Like -> deliver_like called (unlike=False).
        CALLS.clear()
        (await c.post(f"/api/posts/{pid}/like", headers=ah)).raise_for_status()
        assert CALLS == [("deliver_like", pid, False)], CALLS

        # 3. Unlike -> deliver_like called with unlike=True.
        CALLS.clear()
        (await c.post(f"/api/posts/{pid}/like", headers=ah)).raise_for_status()
        assert CALLS == [("deliver_like", pid, True)], CALLS

        # 4. Boost -> deliver_boost called (unboost=False).
        CALLS.clear()
        (await c.post(f"/api/posts/{pid}/boost", headers=ah)).raise_for_status()
        assert CALLS == [("deliver_boost", pid, False)], CALLS

        # 5. Unboost -> deliver_boost called with unboost=True.
        CALLS.clear()
        (await c.post(f"/api/posts/{pid}/boost", headers=ah)).raise_for_status()
        assert CALLS == [("deliver_boost", pid, True)], CALLS

        # 6. Reply -> deliver_create with a post that carries in_reply_to_id.
        CALLS.clear()
        r = (await c.post("/api/posts", headers=ah, json={
            "content": "wiring reply", "visibility": "public", "in_reply_to_id": pid,
        })).json()
        assert CALLS and CALLS[0][0] == "deliver_create" and CALLS[0][2] == pid, CALLS
        assert r["in_reply_to_id"] == pid

    print("verify_federation_outbound: OK")
    return 0


if __name__ == "__main__":
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        pass
    else:
        raise RuntimeError("run as a script")
    sys.exit(asyncio.run(main()))
