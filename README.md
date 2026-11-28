# PyFediverse

A complete, self-hosted **Fediverse (ActivityPub) server** written in Python with a
user-friendly Tailwind + AJAX + Twemoji web client, a caching image proxy, custom
Lua feed algorithms (UGC), and an admin panel.

## Features

- **ActivityPub**: WebFinger, NodeInfo 2.0, Actor profiles, Inbox/Outbox,
  Followers/Following, RSA-2048 keypairs, HTTP Signature delivery.
- **Image proxy**: `/proxy/image?url=...` downloads remote media and serves it from a
  local cache with **3-day retention** (auto-cleanup every 6 hours).
- **Frontend**: Tailwind CSS, AJAX (`fetch`), Twemoji + FontAwesome icons, pure
  `#000000` dark / `#ffffff` light theme, hamburger drawer on mobile, Share button,
  content warnings, image uploads, threads, profiles, notifications, people search.
- **Profiles**: Avatar and banner image uploads.
- **Moderation**: Post/user reports with categories, admin review workflow.
- **Custom algorithms (UGC)**: Users write Lua `score(post)` functions in the
  Algorithms tab, publish them, view each other's source, and run them as a ranked feed.
  Lua runs in a sandbox (no `os`/`io`/`package`/`debug`).
- **Admin panel**: Ban/unban, promote/demote, resolve reports, defederate domains.
- **CLI**: `fedicontrol.py` for scripting admin tasks.

## Quick start

```bash
cp .env.example .env          # then edit SITENAME, FEDIWEB, JWT_PRIVATE_TOKEN
./listen.sh                   # creates .venv + installs deps on first run
```

Open http://localhost:8000. Pass `--reload` for auto-restart on file changes, or
override `HOST` / `PORT`:

```bash
PORT=9000 ./listen.sh --reload
```

## Configuration (`.env`)

| Key | Meaning |
| --- | --- |
| `SITENAME` | Instance display name |
| `SITE_DESCRIPTION` | Instance description shown on the site and in NodeInfo |
| `FEDIWEB` | Public base URL (used for ActivityPub IDs); domain is derived from it |
| `JWT_PRIVATE_TOKEN` | Secret used to sign auth tokens. **Use a long random value.** |
| `DATABASE_URL` | SQLAlchemy URL (defaults to SQLite) |

## Admin CLI (`fedicontrol.py`)

```bash
.venv/bin/python fedicontrol.py create-user alice alice@example.com secret --admin
.venv/bin/python fedicontrol.py list-users
.venv/bin/python fedicontrol.py ban-user bob
.venv/bin/python fedicontrol.py unban-user bob
.venv/bin/python fedicontrol.py promote bob
.venv/bin/python fedicontrol.py demote bob
.venv/bin/python fedicontrol.py defederate spam.example --reason "Spam instance"
.venv/bin/python fedicontrol.py undefederate spam.example
.venv/bin/python fedicontrol.py list-defederated
.venv/bin/python fedicontrol.py list-reports
.venv/bin/python fedicontrol.py resolve-report 3 --status resolved
```

## Writing a Lua algorithm

```lua
-- Return a higher score to rank a post higher.
-- Fields: post.likes, post.boosts, post.replies, post.age_hours,
--         post.content, post.has_media, post.author
function score(post)
  local engagement = (post.likes * 2) + (post.boosts * 3) + (post.replies * 1.5)
  local decay = post.age_hours + 1
  return (engagement + 1) / decay
end
```

## Tests

```bash
.venv/bin/python test_app.py
```

Covers auth, posting, likes/boosts, reports, avatar/banner uploads, Lua algorithm
validation (including sandbox rejection), algorithm feeds, ActivityPub endpoints,
image proxy cache expiry, and `fedicontrol.py`.
