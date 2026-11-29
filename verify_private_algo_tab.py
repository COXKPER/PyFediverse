"""End-to-end check: a private custom algorithm must reach the feed tab source list.

Runs against a live server (ALGO_BASE env) with a throwaway database:
  DATABASE_URL=sqlite:////tmp/algo-check.db PORT=9251 ./listen.sh
  .venv/bin/python verify_private_algo_tab.py
"""
import os
import sys
import uuid

import httpx

BASE = os.environ.get("ALGO_BASE", "http://127.0.0.1:9251")


def main() -> int:
    name = f"Private {uuid.uuid4().hex[:6]}"
    with httpx.Client(base_url=BASE, timeout=20) as c:
        user = f"algo{uuid.uuid4().hex[:8]}"
        r = c.post("/api/auth/register", json={
            "username": user, "email": f"{user}@example.com",
            "password": "supersecret123", "display_name": "Algo Tester",
        })
        r.raise_for_status()
        token = r.json()["token"]
        auth = {"Authorization": f"Bearer {token}"}

        tpl = c.get("/api/algorithms/template").json()["lua_code"]
        r = c.post("/api/algorithms", headers=auth, json={
            "name": name, "description": "hidden ranker",
            "lua_code": tpl, "is_public": False,
        })
        r.raise_for_status()
        algo_id = r.json()["id"]

        mine = c.get("/api/algorithms", headers=auth).json()
        assert any(a["id"] == algo_id for a in mine), "owner must see the private algorithm"
        entry = next(a for a in mine if a["id"] == algo_id)
        assert entry["is_public"] is False

        anon = c.get("/api/algorithms").json()
        assert all(a["id"] != algo_id for a in anon), "guests must not see private algorithms"

        r = c.get(f"/api/timelines/algorithm/{algo_id}?limit=5&replies=exclude", headers=auth)
        assert r.status_code == 200, r.text

        r = c.get(f"/api/timelines/algorithm/{algo_id}?limit=5&replies=exclude")
        assert r.status_code == 403, r.text

    print(f"OK private algorithm {algo_id} visible to owner, hidden from guests, feed renders")
    return 0


if __name__ == "__main__":
    sys.exit(main())
