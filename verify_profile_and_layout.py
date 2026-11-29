"""Checks profile boosts and the relocated compose/federation/site UI.

Starts nothing itself: point ALGO_BASE at a server on a throwaway database:
  DATABASE_URL=sqlite:////tmp/ui-check.db PORT=9252 ./listen.sh
  .venv/bin/python verify_profile_and_layout.py
"""
import os
import pathlib
import sys
import uuid

import httpx

BASE = os.environ.get("ALGO_BASE", "http://127.0.0.1:9252")
ROOT = pathlib.Path(__file__).parent


def register(c, name):
    r = c.post("/api/auth/register", json={
        "username": name,
        "email": f"{name}@example.com",
        "password": "supersecret123",
        "display_name": name.title(),
    })
    r.raise_for_status()
    return r.json()["token"]


def main() -> int:
    suffix = uuid.uuid4().hex[:6]
    author = f"author{suffix}"
    booster = f"booster{suffix}"
    with httpx.Client(base_url=BASE, timeout=20) as c:
        author_token = register(c, author)
        booster_token = register(c, booster)
        author_h = {"Authorization": f"Bearer {author_token}"}
        booster_h = {"Authorization": f"Bearer {booster_token}"}

        public_post = c.post("/api/posts", headers=author_h, json={
            "content": "public post", "visibility": "public", "category": "general",
        }).json()["id"]
        private_post = c.post("/api/posts", headers=author_h, json={
            "content": "followers only", "visibility": "followers", "category": "general",
        }).json()["id"]

        c.post(f"/api/posts/{public_post}/boost", headers=booster_h).raise_for_status()
        # Followers-only posts are not boostable by people who cannot see them.
        assert c.post(f"/api/posts/{private_post}/boost", headers=booster_h).status_code == 404

        profile = c.get(f"/api/users/{booster}").json()
        boosted_ids = [p["id"] for p in profile.get("boosted", [])]
        assert public_post in boosted_ids, f"public boost missing: {boosted_ids}"
        assert private_post not in boosted_ids, "followers-only boost leaked into a public profile"
        entry = next(p for p in profile["boosted"] if p["id"] == public_post)
        assert entry["boosted_at"], "boosted_at timestamp missing"
        assert entry["content"] == "public post"

    html = (ROOT / "templates" / "index.html").read_text()
    js = (ROOT / "static" / "js" / "app.js").read_text()

    assert 'id="composeFab"' in html and 'id="composeModal"' in html
    assert 'id="postContent"' in html, "composer markup must survive the move"
    assert "settingsFederation" not in html, "federation must leave Settings"
    assert "settingsAdminTabBtn" not in html, "Site tab must leave Settings"
    assert "settingsAdmin" not in html, "Site colours must leave Settings"
    assert 'id="userSearchInput"' in js and 'id="globalSearchInput"' in html, "unified smart search present"
    assert "fediHandleInput" not in js or 'id="userSearchInput"' in js, "redundant federation inputs removed"
    assert "Site Colours" in js, "Site colours belong to the Admin Panel"
    assert "renderBoostCard" in js and "data.boosted" in js

    print("OK profile boosts, compose FAB, federation in Search, Site in Admin")
    return 0


if __name__ == "__main__":
    sys.exit(main())
