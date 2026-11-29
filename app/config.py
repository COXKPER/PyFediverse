import os
from dotenv import load_dotenv

load_dotenv()

SITENAME = os.getenv("SITENAME", "PyFediverse")
SITE_DESCRIPTION = os.getenv(
    "SITE_DESCRIPTION",
    "A friendly, open-source Python ActivityPub Fediverse server for sharing posts, media, and connecting across the decentralized web.",
)
FEDIWEB = os.getenv("FEDIWEB", "http://localhost:8000").rstrip("/")

# Federation needs a public, HTTPS-reachable base URL. localhost/private hosts
# are fine for local/dev instances but mean no remote server can ever reach us:
# WebFinger/actor/inbox all advertise FEDIWEB-based URLs and the outbound fetch
# guard refuses to talk to those hosts, so federation silently breaks. Compute a
# flag so the admin UI can warn, and log loudly (don't hard-fail: local dev +
# the verify harness legitimately run on localhost).
try:
    from urllib.parse import urlparse as _u
    _fedi_parsed = _u(FEDIWEB)
    _fedi_host = (_fedi_parsed.hostname or "").lower()
    FEDIWEB_IS_PUBLIC = bool(
        _fedi_parsed.scheme.startswith("http")
        and _fedi_host
        and _fedi_host not in {"localhost", "127.0.0.1", "::1"}
        and not _fedi_host.startswith(("10.", "192.168.", "172.16.", "172.31.", "169.254."))
        and not _fedi_host.endswith(".local")
    )
    if not FEDIWEB_IS_PUBLIC:
        print(
            "PyFediverse WARNING: FEDIWEB is not a public URL "
            f"({FEDIWEB!r}); remote instances cannot reach this server, so "
            "federation will not work. Set FEDIWEB to your real public domain "
            "(e.g. https://social.example.com) in .env for internet federation."
        )
except Exception:
    FEDIWEB_IS_PUBLIC = False

JWT_PRIVATE_TOKEN = os.getenv("JWT_PRIVATE_TOKEN", "change-me")
if JWT_PRIVATE_TOKEN.startswith("change-me") or len(JWT_PRIVATE_TOKEN) < 32:
    raise RuntimeError(
        "JWT_PRIVATE_TOKEN must be a random secret of at least 32 characters; "
        "the shipped placeholder signs tokens anyone can forge. Generate one with:\n"
        '  python -c "import secrets; print(secrets.token_urlsafe(48))"\n'
        "and put it in .env (restart the server; existing sessions are logged out)."
    )
DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///./pyfediverse.db")

# Derived
DOMAIN = FEDIWEB.split("://", 1)[-1].split("/")[0]
IMAGE_CACHE_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "static", "cache", "images")
IMAGE_CACHE_MAX_AGE_DAYS = 3
UPLOAD_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "static", "uploads")
JWT_ALGORITHM = "HS256"
JWT_EXPIRE_HOURS = 72

# Web Push (VAPID). Set VAPID_PUBLIC_KEY/VAPID_PRIVATE_KEY (URL-safe base64, 65/32 bytes)
# in .env; the two are derived from the same curve so either pair works. If unset, the
# server still accepts subscriptions but cannot deliver notifications until configured
# (the UI surfaces an "owned by instance admin" note).
VAPID_KEYS = os.getenv("VAPID_KEYS", "")  # JSON: {"public": "...", "private": "..."}
VAPID_SUBJECT = os.getenv("VAPID_SUBJECT", f"mailto:admin@{DOMAIN}")

# --- Email (SMTP) ---
# Used for signup verification links and passwordless magic-link sign-in.
# Leave SMTP_HOST empty to disable both; the API then reports email_ok=false and
# the UI hides the magic-link button instead of failing at send time.
SMTP_HOST = os.getenv("SMTP_HOST", "").strip()
SMTP_PORT = int(os.getenv("SMTP_PORT", "587") or 587)
SMTP_USER = os.getenv("SMTP_USER", "").strip()
SMTP_PASSWORD = os.getenv("SMTP_PASSWORD", "")
SMTP_FROM = os.getenv("SMTP_FROM", "").strip() or (SMTP_USER or f"noreply@{DOMAIN}")
# STARTTLS on 587 (default), implicit TLS on 465, plaintext only when explicitly 0.
SMTP_TLS = os.getenv("SMTP_TLS", "starttls").strip().lower()  # starttls | ssl | none
SMTP_TIMEOUT = int(os.getenv("SMTP_TIMEOUT", "15") or 15)
EMAIL_OK = bool(SMTP_HOST)

# Require a verified email before an account may post. Off by default so existing
# installs keep working; enable with REQUIRE_EMAIL_VERIFICATION=1 once SMTP works.
REQUIRE_EMAIL_VERIFICATION = os.getenv("REQUIRE_EMAIL_VERIFICATION", "0") == "1"

# Passwordless sign-in. MAGIC_LINK=1 on the server sends one-time login links.
MAGIC_LINK = os.getenv("MAGIC_LINK", "0") == "1" and EMAIL_OK
MAGIC_LINK_TTL_MINUTES = int(os.getenv("MAGIC_LINK_TTL_MINUTES", "20") or 20)
EMAIL_TOKEN_TTL_MINUTES = int(os.getenv("EMAIL_TOKEN_TTL_MINUTES", "1440") or 1440)
