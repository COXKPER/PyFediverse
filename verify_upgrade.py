"""End-to-end checks for the frontend/backend upgrade: Local/Federated scope,
Stories (create/reply/visibility/TTL), bookmarks, push subscription CRUD.
Point ALGO_BASE at a server on a throwaway DB: see verify_security.py header.
"""
import os
import pathlib
import sys
import uuid

import httpx

BASE = os.environ.get("ALGO_BASE", "http://127.0.0.1:9254")
ROOT = pathlib.Path(__file__).parent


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

        # Local/Federated scope: a local post shows in local, not federated.
        local_post = c.post("/api/posts", headers=ah, json={
            "content": "local scope check", "visibility": "public", "category": "tech",
        }).json()["id"]
        local = c.get("/api/timelines/public?scope=local&limit=20&replies=exclude").json()
        fed = c.get("/api/timelines/public?scope=federated&limit=20&replies=exclude").json()
        assert local_post in [p["id"] for p in local], "local post missing from local scope"
        assert local_post not in [p["id"] for p in fed], "local post leaked into federated scope"

        # Bookmark round-trip (bookmarked flag survives serialize).
        r = c.post(f"/api/posts/{local_post}/bookmark", headers=bh)
        assert r.json()["bookmarked"] is True
        bm = c.get("/api/bookmarks", headers=bh).json()
        assert local_post in [p["id"] for p in bm]
        assert bm[0]["bookmarked"] is True
        c.post(f"/api/posts/{local_post}/bookmark", headers=bh).json()  # untoggle

        # Mute round-trip.
        r = c.post(f"/api/users/{a}/mute", headers=bh)
        assert r.json()["muted"] is True
        mutes = c.get("/api/mutes", headers=bh).json()
        assert any(u["username"] == a for u in mutes)
        c.post(f"/api/users/{a}/mute", headers=bh).json()  # unmute

        # Story create, follow, visibility, reply → DM.
        story = c.post("/api/stories", headers=ah, json={"content": "story hello"}).json()
        assert story["expires_at"]
        # Bob does not follow Alice yet, so Bob sees no story.
        assert c.get("/api/stories", headers=bh).json() == []
        c.post(f"/api/users/{a}/follow", headers=bh).raise_for_status()
        stories = c.get("/api/stories", headers=bh).json()
        assert story["id"] in [s["id"] for s in stories], "followed user's story missing"
        # Reply routes to the author as a DM notification.
        r = c.post(f"/api/stories/{story['id']}/reply", headers=bh, json={"content": "nice story"})
        r.raise_for_status()
        assert r.json()["mode"] == "dm"
        notifs = c.get("/api/notifications", headers=ah).json()
        assert any(n["type"] in ("mention", "reply") for n in notifs)
        # Delete story.
        c.delete(f"/api/stories/{story['id']}", headers=ah).raise_for_status()
        assert all(s["id"] != story["id"] for s in c.get("/api/stories", headers=bh).json())

        # Push subscription CRUD (no VAPID configured → still accepts + lists).
        sub = {"endpoint": "https://updates.push.services.example/push/abc", "p256dh": "x", "auth": "y"}
        r = c.post("/api/v1/push/subscription", headers=bh, json=sub)
        assert r.json()["endpoint"] == sub["endpoint"]
        got = c.get("/api/v1/push/subscription", headers=bh).json()
        assert got["keys"]["auth"] == "y"
        got2 = c.get("/api/v1/push/public_key").json()
        assert "public_key" in got2
        c.delete("/api/v1/push/subscription", headers=bh).raise_for_status()
        assert c.get("/api/v1/push/subscription", headers=bh).status_code == 404

        # Templates/JS wiring sanity.
        html = (ROOT / "templates" / "index.html").read_text()
        js = (ROOT / "static" / "js" / "app.js").read_text()
        sw = (ROOT / "static" / "sw.js").read_text()
        assert "id=\"storiesBar\"" in html and "openStoryViewer" in js
        assert "id=\"storyViewer\"" in html and "sendStoryReply" in js
        assert "id=\"globalSearchInput\"" in html and "globalSearch" in js
        assert "Trending Hashtags" in html and "loadTrending" in js
        assert "feed-scope-btn" in html and "setFeedScope" in js and "scope" in (ROOT/"app/api.py").read_text()
        assert "cat-scroll-btn" in html and "scrollCategories" in js
        assert "avatarOnError" in js and "avatarImgHtml" in js
        assert "Bookmarks" in html and "loadBookmarks" in js
        assert "toggleWebPushSetting" in js and "push" in sw

        # Mobile layout: bottom nav, unified explore search, About modal, FAB/nav clearance.
        assert 'id="bottomNav"' in html and "bot-nav-btn" in js
        assert 'data-nav-bot' in html
        assert 'lg:hidden' in html, "bottom nav hidden on desktop"
        assert 'id="aboutModal"' in html and "openAboutModal" in js
        assert "pb-28 lg:pb-6" in html, "bottom padding for nav/FAB clearance"
        assert "bottom-24 right-5" in html and "lg:hidden" in html, "FAB mobile-only, above nav"
        assert "composeDesktopBtn" in html, "desktop sidebar + New Post button"
        assert "FEDERATION_SEARCH_DOMAINS" not in js, "backend config detail leaked to UI"
        assert "Suggested & Active Accounts" in js, "suggested accounts default view"
        assert "Search by name, keyword, or full" in js, "clean unified search copy"
        assert "fediHandleInput" not in js.split("resolveFediHandle")[0], "no standalone federation input"

        # UI polish pass: dark toast, dynamic scope title, empty-state footer, arrow masks.
        assert 'id="toast"' in html and "type === 'error'" in js, "error-aware toast"
        assert "Local Timeline" in js and "Federated Timeline" in js, "dynamic scope title"
        assert "renderFeedTitle" in js, "feed title helper"
        assert "You are all caught up" in js, "caught-up footer retained"
        assert "hasPosts" in js, "sentinel gated by hasPosts"
        assert "from-neutral-100 dark:from-neutral-900" in html, "category arrow fade masks"
        assert "/actor" in (ROOT / "app" / "activitypub.py").read_text(), "instance actor endpoint"

    print("OK scope/bookmarks/mutes/stories/soft-DM replies/push-CRUD + frontend wiring")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except AssertionError as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        sys.exit(1)
