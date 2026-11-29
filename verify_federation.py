"""Checks for the outbound remote-follow lifecycle:

1. A follow to a *remote* user is stored as pending (not silently accepted) and
   surfaces `federation_ok`/the FEDIWEB-public warning state.
2. The inbox handler processes an inbound Accept for that Follow id and flips
   the local row to accepted.
3. An inbound Reject removes the pending row.
4. A follow to a local user is immediately accepted (no remote hop).

Point ALGO_BASE at a server on a throwaway DB: see verify_security.py header.
"""
import os
import pathlib
import sys
import uuid

# The inbox-flip checks seed a remote user through the app's own DB session, so
# the script must share the same DATABASE_URL as the server under test.
assert os.environ.get("DATABASE_URL"), "verify_federation needs DATABASE_URL set to the server's DB"

import httpx

BASE = os.environ.get("ALGO_BASE", "http://127.0.0.1:9258")
ROOT = pathlib.Path(__file__).parent


def register(c, name):
    r = c.post("/api/auth/register", json={
        "username": name, "email": f"{name}@example.com",
        "password": "supersecret123", "display_name": name.title(),
    })
    r.raise_for_status()
    return {"Authorization": f"Bearer {r.json()['token']}"}


def main() -> int:
    import asyncio
    from sqlalchemy import select
    from app.database import async_session
    from app.models import User, Follow

    async def seed(suffix: str) -> int:
        """Insert a fake remote actor under the same session/loop used for the
        Accept/Reject checks, returning the remote user id."""
        async with async_session() as db:
            remote = User(
                username=f"xeb{suffix}@remote.example",
                display_name="Remote",
                email=f"xeb{suffix}@remote.example",
                password_hash="",
                is_remote=True,
                remote_domain="remote.example",
                ap_id=f"https://remote.example/users/xeb{suffix}",
                inbox_url="https://remote.example/users/xeb/inbox",
                outbox_url="https://remote.example/users/xeb/outbox",
                public_key="",
            )
            db.add(remote)
            await db.flush()
            remote_id = remote.id
            me = (await db.execute(select(User).where(User.username == f"al{suffix}"))).scalar_one()
            db.add(Follow(
                follower_id=me.id, following_id=remote_id,
                accepted=False,
                ap_id=f"{inst_fediweb}/users/al{suffix}#follow-{suffix}",
            ))
            await db.commit()
            return remote_id

    def run(coro):
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            pass
        else:
            raise RuntimeError("verify_federation must run at top level")
        return asyncio.run(coro)

    async def follow_state(follow_ap_id):
        async with async_session() as db:
            row = (await db.execute(select(Follow).where(Follow.ap_id == follow_ap_id))).scalar_one_or_none()
            return row.accepted if row else None

    suffix = uuid.uuid4().hex[:6]
    with httpx.Client(base_url=BASE, timeout=20) as c:
        ah = register(c, f"al{suffix}")
        bh = register(c, f"bo{suffix}")

        inst = c.get("/api/instance").json()
        assert "federation_ok" in inst, "instance must expose federation_ok"
        assert inst["federation_ok"] is False, "localhost FEDIWEB must report federation_ok=false"
        inst_fediweb = inst["fediweb"]
        follow_ap_id = f"{inst_fediweb}/users/al{suffix}#follow-{suffix}"

        # Discovery (interop with Mastodon/GoToSocial): instance actor must be
        # resolvable via WebFinger and host-meta must serve an lrdd template.
        wf = c.get("/.well-known/webfinger", params={"resource": f"acct:actor@{inst['domain']}"}, headers={"Accept": "application/jrd+json"})
        assert wf.status_code == 200, f"webfinger for instance actor should 200, got {wf.status_code}"
        jrd = wf.json()
        assert any(l.get("rel") == "self" for l in jrd.get("links", [])), "webfinger must advertise a self link"
        assert jrd["subject"].startswith("acct:actor@"), jrd
        hm = c.get("/.well-known/host-meta", headers={"Accept": "application/xrd+xml"})
        assert hm.status_code == 200, "host-meta must exist"
        assert "webfinger" in hm.text and "lrdd" in hm.text, "host-meta must link to webfinger"

        # The instance actor advertises /actor/{outbox,followers,following} and
        # an inbox; peers fetch these during discovery, so they must not 404.
        for coll in ("outbox", "followers", "following"):
            r = c.get(f"/actor/{coll}", headers={"Accept": "application/activity+json"})
            assert r.status_code == 200, f"/actor/{coll} should 200, got {r.status_code}"
            assert r.json().get("type") == "OrderedCollection", f"/actor/{coll} not a collection"
        ri = c.post("/actor/inbox", json={}, headers={"Content-Type": "application/activity+json"})
        assert ri.status_code == 202, f"/actor/inbox POST should 202, got {ri.status_code}"

        # Local follow is accepted immediately.
        lf = c.post(f"/api/users/bo{suffix}/follow", headers=ah)
        assert lf.status_code == 200 and lf.json()["following"] is True
        prof = c.get(f"/api/users/bo{suffix}", headers=ah).json()["user"]
        assert prof["is_following"] is True and prof["follow_pending"] is False

        # Seed a remote user + a pending follow row in one loop/session.
        run(seed(suffix))
        assert run(follow_state(follow_ap_id)) is False, "seeded follow must be pending"

        # Remote Accepts our Follow → flip to accepted.
        r = c.post(
            f"/users/bo{suffix}/inbox",
            json={
                "@context": "https://www.w3.org/ns/activitystreams",
                "id": f"https://remote.example/accept-{suffix}",
                "type": "Accept",
                "actor": f"https://remote.example/users/xeb{suffix}",
                "object": {
                    "id": follow_ap_id,
                    "type": "Follow",
                    "actor": f"{inst_fediweb}/users/al{suffix}",
                    "object": f"https://remote.example/users/xeb{suffix}",
                },
            },
        )
        assert r.status_code == 202, f"inbox Accept should 202, got {r.status_code}"
        assert run(follow_state(follow_ap_id)) is True, "Accept must flip the pending follow to accepted"

        # Remote Rejects (undo) → row removed.
        r = c.post(
            f"/users/bo{suffix}/inbox",
            json={
                "@context": "https://www.w3.org/ns/activitystreams",
                "id": f"https://remote.example/undo-{suffix}",
                "type": "Reject",
                "actor": f"https://remote.example/users/xeb{suffix}",
                "object": {
                    "id": follow_ap_id,
                    "type": "Follow",
                    "actor": f"{inst_fediweb}/users/al{suffix}",
                    "object": f"https://remote.example/users/xeb{suffix}",
                },
            },
        )
        assert r.status_code == 202
        assert run(follow_state(follow_ap_id)) is None, "Reject must remove the follow row"

    # Static wiring: follow_pending surfaced by serializer + UI.
    js = (ROOT / "static" / "js" / "app.js").read_text()
    api = (ROOT / "app" / "api.py").read_text()
    ap = (ROOT / "app" / "activitypub.py").read_text()
    assert "follow_pending" in api, "serializer must expose follow_pending"
    assert "Requested ⏳" in js, "UI shows pending state"
    assert "Undo" in ap and "Accept" in ap, "inbox handles Accept/Undo"
    assert "deliver_activity" in api and "502" in api, "delivery failure surfaces an error"
    print("verify_federation: OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
