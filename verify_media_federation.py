"""Media federation check: remote attachments ingest, local uploads federate.

In-process (no network).
"""
import asyncio
import os
import sys
import uuid

assert os.environ.get("DATABASE_URL"), "needs DATABASE_URL set to the server's DB"


async def main() -> int:
    from app.database import init_db, async_session
    from app.main import app
    from app.models import User, Post, Media
    from sqlalchemy import select

    await init_db()
    import httpx
    n = uuid.uuid4().hex[:6]
    # Create the remote actor row the inbox route resolves against.
    async with async_session() as db:
        db.add(User(username=f"bob{n}", display_name="Bob", email=f"bob{n}@example.com",
                    password_hash="", is_remote=True, remote_domain=f"b{n}.example",
                    ap_id=f"https://b{n}.example/users/bob", inbox_url=f"https://b{n}.example/users/bob/inbox",
                    outbox_url="", public_key=""))
        await db.commit()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test", timeout=15) as c:
        # --- 1. Inbound: a remote Create with an image attachment becomes a
        # Post with a Media row (proxied for display).
        note_id = f"https://b{n}.example/users/bob/posts/7"
        create = {
            "@context": "https://www.w3.org/ns/activitystreams",
            "id": f"{note_id}#activity",
            "type": "Create",
            "actor": f"https://b{n}.example/users/bob",
            "object": {
                "id": note_id,
                "type": "Note",
                "attributedTo": f"https://b{n}.example/users/bob",
                "content": "<p>look at this</p>",
                "to": ["https://www.w3.org/ns/activitystreams#Public"],
                "attachment": [{
                    "type": "Document",
                    "mediaType": "image/png",
                    "url": f"https://b{n}.example/media/123.png",
                    "name": "a picture",
                }],
            },
        }
        r = await c.post(f"/users/bob{n}/inbox", json=create)
        assert r.status_code == 202, r.text
        async with async_session() as db:
            post = (await db.execute(select(Post).where(Post.ap_id == note_id))).scalar_one_or_none()
            assert post is not None, "note not ingested"
            media = (await db.execute(select(Media).where(Media.post_id == post.id))).scalars().all()
            assert len(media) == 1, media
            assert media[0].url == f"https://b{n}.example/media/123.png", media[0].url
            assert media[0].media_type == "image", media[0].media_type
            assert media[0].alt_text == "a picture", media[0].alt_text
            pid = post.id
        # Serialization proxies the remote URL.
        r = await c.get(f"/api/posts/{pid}")
        assert r.status_code == 200, r.text
        ser = r.json()
        assert ser["media"] and "/proxy/image?url=" in ser["media"][0]["url"], ser["media"]
        assert f"b{n}.example" in ser["media"][0]["url"], ser["media"]

        # --- 2. Outbound: a local post with an upload emits AP attachment.
        r = await c.post("/api/auth/register", json={
            "username": f"ma{n}", "email": f"ma{n}@example.com", "password": "supersecret123"})
        ah = {"Authorization": f"Bearer {r.json()['token']}"}
        png = b"\x89PNG\r\n\x1a\n" + b"0" * 32
        r = await c.post("/api/media/upload", headers=ah, files={"file": ("cat.png", __import__("io").BytesIO(png), "image/png")})
        assert r.status_code == 200, r.text
        mid = r.json()["id"]
        r = await c.post("/api/posts", headers=ah, json={"content": "with pic", "media_ids": [mid]})
        assert r.status_code == 200, r.text
        local_pid = r.json()["id"]

        import app.activitypub as ap
        async with async_session() as db:
            author = (await db.execute(select(User).where(User.username == f"ma{n}"))).scalar_one()
            post = (await db.execute(select(Post).where(Post.id == local_pid))).scalar_one()
            media_rows = (await db.execute(select(Media).where(Media.post_id == local_pid))).scalars().all()
            note = ap.note_json(post, author, "", media_rows)
        att = note.get("attachment") or []
        assert len(att) == 1, note
        assert att[0]["type"] == "Document" and att[0]["mediaType"] in ("image/jpeg", "image/png"), att
        # The URL must be absolute (FEDIWEB-prefixed), not a bare /static path,
        # or Mastodon cannot fetch it.
        assert att[0]["url"].startswith("http"), att[0]["url"]
        assert "/static/uploads/" in att[0]["url"], att[0]["url"]

        # --- 3. Outbox serves the attachment too (profile fetch path).
        r = await c.get(f"/users/ma{n}/outbox")
        assert r.status_code == 200
        items = r.json()["orderedItems"]
        target = [i for i in items if i["object"]["id"].endswith(f"/posts/{local_pid}")]
        assert target and target[0]["object"].get("attachment"), items

    print("verify_media_federation: OK")
    return 0

if __name__ == "__main__":
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        pass
    else:
        raise RuntimeError("run as a script")
    sys.exit(asyncio.run(main()))
