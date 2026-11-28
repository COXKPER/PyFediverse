"""End-to-end verification test for PyFediverse (including Lua Algos, Admin Panel, Reports, Avatar/Banner, fedicontrol.py)."""
import os
import time
import asyncio
import subprocess
from fastapi.testclient import TestClient

from app.main import app
from app.config import SITENAME, SITE_DESCRIPTION, FEDIWEB, JWT_PRIVATE_TOKEN, IMAGE_CACHE_DIR
from app.image_proxy import _cache_path, cleanup_expired_cache


def run_tests():
    # 1. Verify .env loaded
    assert SITENAME == "PyFediverse"
    assert len(SITE_DESCRIPTION) > 10
    assert FEDIWEB == "http://localhost:8000"
    assert len(JWT_PRIVATE_TOKEN) >= 10

    with TestClient(app) as client:
        # 2. Frontend HTML + Tailwind + FontAwesome + Twemoji + #000000/#ffffff + Hamburger + Description
        r = client.get("/")
        assert r.status_code == 200
        assert "cdn.tailwindcss.com" in r.text
        assert "font-awesome" in r.text
        assert "twemoji" in r.text
        assert "#000000" in r.text and "#ffffff" in r.text
        assert "toggleMobileMenu" in r.text
        assert SITE_DESCRIPTION in r.text

        # 3. Instance info endpoint
        r = client.get("/api/instance")
        assert r.status_code == 200
        assert r.json()["description"] == SITE_DESCRIPTION

        # 4. Register user
        r = client.post("/api/auth/register", json={
            "username": "alice_test",
            "email": "alice_test@example.com",
            "password": "password123",
            "display_name": "Alice 🌐"
        })
        if r.status_code == 409:
            r = client.post("/api/auth/login", json={"username": "alice_test", "password": "password123"})
        assert r.status_code == 200, r.text
        token = r.json()["token"]
        headers = {"Authorization": f"Bearer {token}"}

        # 5. Avatar & Banner upload
        fake_png = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"
        r = client.post("/api/auth/me/avatar", files={"file": ("av.png", fake_png, "image/png")}, headers=headers)
        assert r.status_code == 200 and r.json()["avatar_url"].startswith("/static/uploads/")

        r = client.post("/api/auth/me/banner", files={"file": ("bn.png", fake_png, "image/png")}, headers=headers)
        assert r.status_code == 200 and r.json()["header_url"].startswith("/static/uploads/")

        # 6. Create post, like, boost
        r = client.post("/api/posts", json={"content": "Hello Fediverse! 🚀✨"}, headers=headers)
        assert r.status_code == 200, r.text
        post_id = r.json()["id"]

        r = client.post(f"/api/posts/{post_id}/like", headers=headers)
        assert r.status_code == 200 and r.json()["liked"] is True

        r = client.post(f"/api/posts/{post_id}/boost", headers=headers)
        assert r.status_code == 200 and r.json()["boosted"] is True

        # 7. Report post
        r = client.post("/api/reports", json={"post_id": post_id, "category": "spam", "reason": "Test report"}, headers=headers)
        assert r.status_code == 200, r.text
        assert r.json()["status"] == "open"

        # 8. Custom Lua Algorithm UGC + Sandbox check + Algorithm Timeline
        bad_lua = "function score(post) return os.execute('echo pwned') end"
        r = client.post("/api/algorithms", json={"name": "Bad", "lua_code": bad_lua}, headers=headers)
        assert r.status_code == 400

        good_lua = "function score(post) return (post.likes * 10) + post.boosts end"
        r = client.post("/api/algorithms", json={
            "name": "Likes First",
            "description": "Prioritizes likes",
            "lua_code": good_lua,
            "is_public": True,
        }, headers=headers)
        assert r.status_code == 200, r.text
        algo_id = r.json()["id"]

        r = client.get("/api/algorithms")
        assert r.status_code == 200 and any(a["id"] == algo_id and "lua_code" in a for a in r.json())

        r = client.get(f"/api/timelines/algorithm/{algo_id}")
        assert r.status_code == 200 and len(r.json()) >= 1 and "algo_score" in r.json()[0]

        # 9. ActivityPub endpoints
        r = client.get("/.well-known/webfinger?resource=acct:alice_test@localhost:8000")
        assert r.status_code == 200

        r = client.get("/nodeinfo/2.0")
        assert r.status_code == 200 and r.json()["metadata"]["nodeDescription"] == SITE_DESCRIPTION

        r = client.get("/users/alice_test")
        assert r.status_code == 200 and r.json()["type"] == "Person"

        # 10. Image proxy cache + 3-day retention cleanup
        os.makedirs(IMAGE_CACHE_DIR, exist_ok=True)
        fake_url = "https://example.com/test_cached_avatar.png"
        cp = _cache_path(fake_url)
        cp.write_bytes(b"\x89PNG\r\n\x1a\nfakeimg")
        r = client.get(f"/proxy/image?url={fake_url}")
        assert r.status_code == 200

        old_time = time.time() - (4 * 86400)
        os.utime(cp, (old_time, old_time))
        removed = asyncio.run(cleanup_expired_cache())
        assert removed >= 1 and not cp.exists()

    # 11. fedicontrol.py CLI verification (create admin, defederate, list)
    py = ".venv/bin/python"
    # Unique name keeps the suite re-runnable against an existing database.
    cli_admin = f"cli_admin_{int(time.time())}"
    subprocess.run([py, "fedicontrol.py", "create-user", cli_admin, f"{cli_admin}@example.com", "adminpass123", "--admin"], check=True)
    subprocess.run([py, "fedicontrol.py", "defederate", "spam.example", "--reason", "Spam instance"], check=True)
    out = subprocess.check_output([py, "fedicontrol.py", "list-defederated"], text=True)
    assert "spam.example" in out

    # 12. Admin Panel API verification via cli_admin
    with TestClient(app) as client:
        r = client.post("/api/auth/login", json={"username": cli_admin, "password": "adminpass123"})
        assert r.status_code == 200 and r.json()["user"]["is_admin"] is True
        admin_hdrs = {"Authorization": f"Bearer {r.json()['token']}"}

        r = client.get("/api/admin/overview", headers=admin_hdrs)
        assert r.status_code == 200
        assert len(r.json()["users"]) >= 2
        assert len(r.json()["reports"]) >= 1
        assert any(d["domain"] == "spam.example" for d in r.json()["blocked_domains"])

    print("ALL TESTS PASSED!")


if __name__ == "__main__":
    run_tests()
