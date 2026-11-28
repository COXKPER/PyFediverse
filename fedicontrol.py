#!/usr/bin/env python3
"""fedicontrol.py — CLI administration tool for PyFediverse."""
import argparse
import asyncio
import sys
from sqlalchemy import select

from app.activitypub import generate_rsa_keypair
from app.auth import hash_password
from app.config import FEDIWEB
from app.database import async_session, init_db
from app.models import BlockedDomain, Report, User


async def cmd_create_user(args):
    await init_db()
    username = args.username.strip().lower()
    async with async_session() as db:
        existing = (await db.execute(select(User).where(User.username == username))).scalar_one_or_none()
        if existing:
            print(f"Error: user '{username}' already exists", file=sys.stderr)
            sys.exit(1)
        pub, priv = generate_rsa_keypair()
        base = f"{FEDIWEB}/users/{username}"
        user = User(
            username=username,
            display_name=args.display_name or username,
            email=args.email.strip(),
            password_hash=hash_password(args.password),
            is_admin=args.admin,
            public_key=pub,
            private_key=priv,
            ap_id=base,
            inbox_url=f"{base}/inbox",
            outbox_url=f"{base}/outbox",
            followers_url=f"{base}/followers",
            following_url=f"{base}/following",
        )
        db.add(user)
        await db.commit()
        print(f"Created {'admin ' if args.admin else ''}user @{username} (id={user.id})")


async def cmd_set_ban(args, banned: bool):
    await init_db()
    async with async_session() as db:
        user = (await db.execute(select(User).where(User.username == args.username.lower()))).scalar_one_or_none()
        if not user:
            print(f"Error: user '{args.username}' not found", file=sys.stderr)
            sys.exit(1)
        user.is_banned = banned
        await db.commit()
        print(f"User @{user.username} {'banned' if banned else 'unbanned'}.")


async def cmd_set_admin(args, is_admin: bool):
    await init_db()
    async with async_session() as db:
        user = (await db.execute(select(User).where(User.username == args.username.lower()))).scalar_one_or_none()
        if not user:
            print(f"Error: user '{args.username}' not found", file=sys.stderr)
            sys.exit(1)
        user.is_admin = is_admin
        await db.commit()
        print(f"User @{user.username} {'promoted to admin' if is_admin else 'demoted from admin'}.")


async def cmd_defederate(args):
    await init_db()
    dom = args.domain.strip().lower()
    async with async_session() as db:
        existing = (await db.execute(select(BlockedDomain).where(BlockedDomain.domain == dom))).scalar_one_or_none()
        if existing:
            print(f"Domain '{dom}' is already defederated.")
            return
        db.add(BlockedDomain(domain=dom, reason=args.reason or ""))
        await db.commit()
        print(f"Defederated domain: {dom}")


async def cmd_undefederate(args):
    await init_db()
    dom = args.domain.strip().lower()
    async with async_session() as db:
        existing = (await db.execute(select(BlockedDomain).where(BlockedDomain.domain == dom))).scalar_one_or_none()
        if not existing:
            print(f"Error: domain '{dom}' not in blocklist", file=sys.stderr)
            sys.exit(1)
        await db.delete(existing)
        await db.commit()
        print(f"Removed defederation for: {dom}")


async def cmd_list_defederated(_args):
    await init_db()
    async with async_session() as db:
        rows = (await db.execute(select(BlockedDomain))).scalars().all()
        if not rows:
            print("No defederated domains.")
        for r in rows:
            print(f"[{r.id}] {r.domain} — {r.reason or '(no reason)'}")


async def cmd_list_users(_args):
    await init_db()
    async with async_session() as db:
        users = (await db.execute(select(User))).scalars().all()
        for u in users:
            flags = []
            if u.is_admin:
                flags.append("ADMIN")
            if u.is_banned:
                flags.append("BANNED")
            flag_str = f" [{', '.join(flags)}]" if flags else ""
            print(f"id={u.id} @{u.username} ({u.email}){flag_str}")


async def cmd_list_reports(_args):
    await init_db()
    async with async_session() as db:
        reps = (await db.execute(select(Report))).scalars().all()
        if not reps:
            print("No reports.")
        for r in reps:
            print(f"[{r.id}] status={r.status} cat={r.category} post_id={r.post_id} target_user_id={r.target_user_id} — {r.reason}")


async def cmd_resolve_report(args):
    await init_db()
    async with async_session() as db:
        rep = (await db.execute(select(Report).where(Report.id == args.report_id))).scalar_one_or_none()
        if not rep:
            print(f"Error: report {args.report_id} not found", file=sys.stderr)
            sys.exit(1)
        rep.status = args.status
        await db.commit()
        print(f"Report {rep.id} updated to status='{rep.status}'.")


def main():
    parser = argparse.ArgumentParser(description="PyFediverse Admin CLI (fedicontrol.py)")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_cu = sub.add_parser("create-user", help="Create a new user")
    p_cu.add_argument("username")
    p_cu.add_argument("email")
    p_cu.add_argument("password")
    p_cu.add_argument("--display-name", default="")
    p_cu.add_argument("--admin", action="store_true")

    p_ban = sub.add_parser("ban-user", help="Ban a user")
    p_ban.add_argument("username")

    p_unban = sub.add_parser("unban-user", help="Unban a user")
    p_unban.add_argument("username")

    p_prom = sub.add_parser("promote", help="Promote user to admin")
    p_prom.add_argument("username")

    p_dem = sub.add_parser("demote", help="Demote user from admin")
    p_dem.add_argument("username")

    p_def = sub.add_parser("defederate", help="Defederate (block) a remote domain")
    p_def.add_argument("domain")
    p_def.add_argument("--reason", default="")

    p_undef = sub.add_parser("undefederate", help="Remove domain from defederation blocklist")
    p_undef.add_argument("domain")

    sub.add_parser("list-defederated", help="List defederated domains")
    sub.add_parser("list-users", help="List all local users")
    sub.add_parser("list-reports", help="List moderation reports")

    p_rep = sub.add_parser("resolve-report", help="Update report status")
    p_rep.add_argument("report_id", type=int)
    p_rep.add_argument("--status", choices=["open", "resolved", "dismissed"], default="resolved")

    args = parser.parse_args()
    dispatch = {
        "create-user": cmd_create_user,
        "ban-user": lambda a: cmd_set_ban(a, True),
        "unban-user": lambda a: cmd_set_ban(a, False),
        "promote": lambda a: cmd_set_admin(a, True),
        "demote": lambda a: cmd_set_admin(a, False),
        "defederate": cmd_defederate,
        "undefederate": cmd_undefederate,
        "list-defederated": cmd_list_defederated,
        "list-users": cmd_list_users,
        "list-reports": cmd_list_reports,
        "resolve-report": cmd_resolve_report,
    }
    asyncio.run(dispatch[args.cmd](args))


if __name__ == "__main__":
    main()
