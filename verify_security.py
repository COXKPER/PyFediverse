"""Security regression checks: post visibility, likes/boosts, and SSRF guards.

Point ALGO_BASE at a server on a throwaway database:
  DATABASE_URL=sqlite:////tmp/sec-check.db PORT=9253 ./listen.sh
  .venv/bin/python verify_security.py
"""
import os
import pathlib
import subprocess
import sys
import uuid

import httpx

BASE = os.environ.get("ALGO_BASE", "http://127.0.0.1:9253")
ROOT = pathlib.Path(__file__).parent


def register(c, name):
    r = c.post("/api/auth/register", json={
        "username": name,
        "email": f"{name}@example.com",
        "password": "supersecret123",
        "display_name": name.title(),
    })
    r.raise_for_status()
    return {"Authorization": f"Bearer {r.json()['token']}"}


def main() -> int:
    suffix = uuid.uuid4().hex[:6]
    author = f"secauth{suffix}"
    with httpx.Client(base_url=BASE, timeout=20) as c:
        a = register(c, author)
        follower = f"secfan{suffix}"
        stranger = f"secstr{suffix}"
        f = register(c, follower)
        s = register(c, stranger)

        public_id = c.post("/api/posts", headers=a, json={"content": "hello world", "visibility": "public"}).json()["id"]
        followers_id = c.post("/api/posts", headers=a, json={"content": "followers secret", "visibility": "followers"}).json()["id"]
        direct_id = c.post("/api/posts", headers=a, json={"content": "dm secret", "visibility": "direct"}).json()["id"]

        # Anonymous and non-follower reads of non-public posts are indistinguishable from missing.
        assert c.get(f"/api/posts/{followers_id}").status_code == 404, "followers post readable anonymously"
        assert c.get(f"/api/posts/{direct_id}").status_code == 404, "direct post readable anonymously"
        assert c.get(f"/api/posts/{followers_id}", headers=s).status_code == 404, "followers post readable by stranger"
        assert c.get(f"/api/posts/{public_id}").status_code == 200

        # Profile listing must not leak them either.
        anon = c.get(f"/api/users/{author}").json()
        assert [p["id"] for p in anon["posts"]] == [public_id], anon["posts"]
        stranger_view = c.get(f"/api/users/{author}", headers=s).json()
        assert [p["id"] for p in stranger_view["posts"]] == [public_id]

        # Interactions with an invisible post are refused.
        assert c.post(f"/api/posts/{followers_id}/like", headers=s).status_code == 404, "liked an invisible post"
        assert c.post(f"/api/posts/{followers_id}/boost", headers=s).status_code == 404, "boosted an invisible post"

        # Following unlocks followers-only, but never direct.
        c.post(f"/api/users/{author}/follow", headers=f).raise_for_status()
        assert c.get(f"/api/posts/{followers_id}", headers=f).status_code == 200, "follower cannot read followers post"
        assert c.get(f"/api/posts/{direct_id}", headers=f).status_code == 404, "direct post leaked to a follower"
        assert c.get(f"/api/posts/{direct_id}", headers=a).status_code == 200, "author cannot read own direct post"
        profile = c.get(f"/api/users/{author}", headers=f).json()
        ids = [p["id"] for p in profile["posts"]]
        assert followers_id in ids and direct_id not in ids, ids
        assert public_id in [p["id"] for p in c.get(f"/api/users/{author}", headers=a).json()["posts"]]

        # Direct posts stay out of the home timeline of followers.
        home = c.get("/api/timelines/home?limit=50", headers=f).json()
        assert direct_id not in [p["id"] for p in home], "direct post in home timeline"

        # Reply listing applies the same rule to child posts.
        reply = c.post("/api/posts", headers=a, json={
            "content": "private reply", "visibility": "direct", "in_reply_to_id": public_id,
        }).json()["id"]
        assert reply not in [r["id"] for r in c.get(f"/api/posts/{public_id}").json()["replies"]]
        assert reply in [r["id"] for r in c.get(f"/api/posts/{public_id}", headers=a).json()["replies"]]

        # SSRF: the image proxy and remote handle resolution only talk to public hosts.
        for target in ("http://127.0.0.1:9253/api/instance", "http://localhost/api/instance",
                       "http://[::1]/api/instance", "http://169.254.169.254/latest/meta-data/",
                       "file:///etc/passwd"):
            r = c.get("/proxy/image", params={"url": target})
            assert r.status_code in (400, 502) and b"localhost" not in r.content and b"instance" not in r.content, (
                target, r.status_code, r.text[:120]
            )
        r = c.get("/api/users/resolve", params={"handle": "admin@127.0.0.1"})
        assert r.status_code == 400, (r.status_code, r.text)
        assert "Could not reach" in r.text or "Use the form" in r.text, r.text

        # Uploaded SVG is scriptable in-origin, so it must never land as .svg.
        payload = b"<svg xmlns='http://www.w3.org/2000/svg'><script>alert(1)</script></svg>"
        r = c.post(
            "/api/auth/me/avatar",
            headers=a,
            files={"file": ("evil.svg", payload, "image/svg+xml")},
        )
        assert r.status_code == 200, r.text
        url = r.json()["avatar_url"]
        assert url.endswith(".png"), url
        served = c.get(url)
        assert "svg" not in served.headers.get("content-type", ""), served.headers
        assert served.headers.get("x-content-type-options") == "nosniff", served.headers

        # Baseline headers on regular pages.
        page = c.get("/")
        assert page.headers.get("x-content-type-options") == "nosniff"
        assert page.headers.get("x-frame-options") == "SAMEORIGIN"

        # The app refuses to start with the shipped placeholder signing key.
        env = {**os.environ, "JWT_PRIVATE_TOKEN": "change-me"}
        r = subprocess.run(
            [sys.executable, "-c", "import app.config"], cwd=ROOT, env=env,
            capture_output=True, text=True,
        )
        assert r.returncode != 0 and "JWT_PRIVATE_TOKEN" in r.stderr, r.stdout + r.stderr
        env["JWT_PRIVATE_TOKEN"] = "short"
        r = subprocess.run(
            [sys.executable, "-c", "import app.config"], cwd=ROOT, env=env,
            capture_output=True, text=True,
        )
        assert r.returncode != 0 and "JWT_PRIVATE_TOKEN" in r.stderr

    print("OK visibility enforced (posts, profiles, replies, timelines, likes, boosts); "
          "SSRF blocked; no scriptable uploads; placeholder signing key refused")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except AssertionError as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        sys.exit(1)
