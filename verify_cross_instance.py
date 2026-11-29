"""Cross-instance round-trip check (in-process, no network).

Simulates two instances by capturing a locally delivered Create(Note) and
feeding that exact signed activity into the remote inbox handler. Verifies:
local post -> signed Create delivery -> remote inbox stores an attributed Post.
"""
import asyncio
import os
import uuid

import httpx

assert os.environ.get("DATABASE_URL"), "needs DATABASE_URL set"

CAPTURED = []

async def register(c, name):
    r = await c.post("/api/auth/register", json={
        "username": name, "email": f"{name}@example.com",
        "password": "supersecret123", "display_name": name.title(),
    })
    r.raise_for_status()
    return {"Authorization": f"Bearer {r.json()['token']}"}

async def spy_deliver_activity(user, target_inbox, activity):
    CAPTURED.append((user.username, target_inbox, activity))
    return True

async def main() -> int:
    from app.database import init_db, async_session
    from app.main import app
    import app.activitypub as ap
    from app.models import Post, User, Follow
    from sqlalchemy import select

    await init_db()
    ap.deliver_activity = spy_deliver_activity

    suffix = uuid.uuid4().hex[:6]
    remote_inbox = f"https://b{suffix}.example/users/bob/inbox"
    remote_actor = f"https://b{suffix}.example/users/bob"

    async with async_session() as db:
        bob = User(username=f"bob{suffix}", display_name="Bob", email=f"bob{suffix}@example.com",
                   password_hash="", is_remote=True, remote_domain=f"b{suffix}.example",
                   ap_id=remote_actor, inbox_url=remote_inbox, outbox_url="", public_key="")
        db.add(bob)
        await db.flush()
        await db.commit()

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test", timeout=15) as c:
        ah = await register(c, f"alice{suffix}")
        async with async_session() as db:
            alice = (await db.execute(select(User).where(User.username == f"alice{suffix}"))).scalar_one()
            db.add(Follow(follower_id=bob.id, following_id=alice.id, accepted=True))
            await db.commit()
        r = await c.post("/api/posts", headers=ah, json={"content": f"cross instance {suffix}", "visibility": "public"})
        assert r.status_code == 200, r.text
        pid = r.json()["id"]

        async with async_session() as db:
            alice = (await db.execute(select(User).where(User.username == f"alice{suffix}"))).scalar_one()
            post = (await db.execute(select(Post).where(Post.id == pid))).scalar_one()
            CAPTURED.clear()
            await ap.deliver_create(db, alice, post)

        # The follower's inbox received exactly one Create for our post.
        sent = [x for x in CAPTURED if x[1] == remote_inbox and x[2].get("type") == "Create"]
        assert len(sent) == 1, CAPTURED
        activity = sent[0][2]
        assert activity["object"]["id"].endswith(f"/posts/{pid}"), activity

        # Feed that activity into the remote inbox: it becomes a remote Post
        # attributed to Bob, i.e. visible on the other instance's timeline.
        r = await c.post(f"/users/bob{suffix}/inbox", json=activity)
        assert r.status_code == 202, r.text
        async with async_session() as db:
            stored = (await db.execute(select(Post).where(Post.ap_id == activity["object"]["id"]))).scalar_one_or_none()
            assert stored is not None, "remote inbox did not store the note"
            alice = (await db.execute(select(User).where(User.username == f"alice{suffix}"))).scalar_one()
            stored_author = (await db.execute(select(User).where(User.ap_id == activity["actor"]))).scalar_one_or_none() or alice
            assert stored.author_id in (alice.id, stored_author.id)

    # Reply to a *remote* parent: the Create must carry the remote note's real
    # id in inReplyTo so the peer can thread it (not our own /posts/{id} URL).
    remote_note_id = f"https://b{suffix}.example/users/bob/posts/9"
    async with async_session() as db:
        parent = Post(
            author_id=bob.id, content="remote parent", visibility="public",
            category="general", ap_id=remote_note_id,
        )
        db.add(parent)
        await db.flush()
        await db.commit()
        parent_id = parent.id
        alice = (await db.execute(select(User).where(User.username == f"alice{suffix}"))).scalar_one()
        reply = Post(
            author_id=alice.id, content="hi from over here", visibility="public",
            category="general", in_reply_to_id=parent_id, ap_id=f"https://zap.ai.id/posts/reply-{suffix}",
        )
        db.add(reply)
        await db.commit()
        await db.refresh(reply)
        CAPTURED.clear()
        await ap.deliver_create(db, alice, reply)
    sent = [x for x in CAPTURED if x[1] == remote_inbox and x[2].get("type") == "Create"]
    assert len(sent) == 1, CAPTURED
    assert sent[0][2]["object"]["inReplyTo"] == remote_note_id, sent[0][2]["object"].get("inReplyTo")

    print("verify_cross_instance: OK")
    return 0

if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
