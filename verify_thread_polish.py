"""Checks for the Thread-detail polish: thread endpoint serializes the fields the
new UI reads (visibility, author.acct, created_at ISO), and the inline-reply
composer's exact POST shape round-trips into /api/posts/{id} replies.

Point ALGO_BASE at a server on a throwaway DB: see verify_security.py header.
"""
import os
import pathlib
import sys
import uuid
import httpx

BASE = os.environ.get("ALGO_BASE", "http://127.0.0.1:9254")
JS_PATH = pathlib.Path(__file__).parent / "static" / "js" / "app.js"
TEMPLATE = pathlib.Path(__file__).parent / "templates" / "index.html"


def register(c, name):
    r = c.post("/api/auth/register", json={
        "username": name, "email": f"{name}@example.com",
        "password": "supersecret123", "display_name": name.title(),
    })
    r.raise_for_status()
    return {"Authorization": f"Bearer {r.json()['token']}"}


def main() -> int:
    suffix = uuid.uuid4().hex[:6]
    a = f"alice{suffix}"
    bname = f"bob{suffix}"
    with httpx.Client(base_url=BASE, timeout=20) as c:
        ah = register(c, a)
        bh = register(c, bname)

        # Original post with explicit visibility, as a thread's focused post.
        pid = c.post("/api/posts", headers=ah, json={
            "content": "thread polish focus", "visibility": "unlisted",
            "category": "general",
        }).json()["id"]

        # Thread endpoint must serialize what the new UI reads.
        thread = c.get(f"/api/posts/{pid}", headers=bh).json()
        assert "visibility" in thread and thread["visibility"] == "unlisted", "visibility field missing"
        assert thread["author"]["acct"], "author.acct missing for meta row"
        assert thread["created_at"], "created_at ISO missing for fullTimestamp"

        # Inline reply uses exactly this POST shape (media_ids omitted when empty).
        rep = c.post("/api/posts", headers=bh, json={
            "content": "inline reply check",
            "content_warning": "",
            "visibility": "public",
            "in_reply_to_id": pid,
            "media_ids": [],
        }).json()
        tree = c.get(f"/api/posts/{pid}", headers=bh).json()
        assert rep["id"] in [r["id"] for r in tree["replies"]], "inline-style reply not in thread replies"
        # Replies also carry visibility + timestamp for the metadata row.
        assert all(r.get("visibility") and r.get("created_at") for r in tree["replies"]), "reply metadata incomplete"

    # Static wiring: functions/ids the template and cards rely on.
    js = JS_PATH.read_text()
    for token in ("threadBackAction", "submitInlineReply", "inlineReplyComposerHtml",
                  "fullTimestamp", "visibilityBadgeHtml", "renderMetaRow"):
        assert token in js, f"missing JS symbol: {token}"
    tpl = TEMPLATE.read_text()
    assert 'lg:hidden fixed bottom-24 right-5' in tpl, "FAB not mobile-only"
    assert 'New Post' in tpl and 'id="composeFab"' in tpl, "sidebar + New Post missing"
    print("verify_thread_polish: OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
