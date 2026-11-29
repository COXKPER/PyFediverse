import os
from dotenv import load_dotenv

load_dotenv()

SITENAME = os.getenv("SITENAME", "PyFediverse")
SITE_DESCRIPTION = os.getenv(
    "SITE_DESCRIPTION",
    "A friendly, open-source Python ActivityPub Fediverse server for sharing posts, media, and connecting across the decentralized web.",
)
FEDIWEB = os.getenv("FEDIWEB", "http://localhost:8000").rstrip("/")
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
