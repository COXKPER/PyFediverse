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
DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///./pyfediverse.db")

# Derived
DOMAIN = FEDIWEB.split("://", 1)[-1].split("/")[0]
IMAGE_CACHE_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "static", "cache", "images")
IMAGE_CACHE_MAX_AGE_DAYS = 3
UPLOAD_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "static", "uploads")
JWT_ALGORITHM = "HS256"
JWT_EXPIRE_HOURS = 72
