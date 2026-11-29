import os
from contextlib import asynccontextmanager
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from app import activitypub, api, image_proxy
from app.config import DOMAIN, FEDIWEB, IMAGE_CACHE_DIR, SITENAME, SITE_DESCRIPTION, UPLOAD_DIR
from app.database import init_db

@asynccontextmanager
async def lifespan(app: FastAPI):
    os.makedirs(IMAGE_CACHE_DIR, exist_ok=True)
    os.makedirs(UPLOAD_DIR, exist_ok=True)
    await init_db()
    sched = AsyncIOScheduler()
    sched.add_job(image_proxy.cleanup_expired_cache, "interval", hours=6, id="cache_cleanup", replace_existing=True)
    sched.start()
    yield
    sched.shutdown(wait=False)


app = FastAPI(title=SITENAME, lifespan=lifespan)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    return response


BASE_DIR = os.path.dirname(os.path.dirname(__file__))
app.mount("/static", StaticFiles(directory=os.path.join(BASE_DIR, "static")), name="static")
templates = Jinja2Templates(directory=os.path.join(BASE_DIR, "templates"))

app.include_router(activitypub.router)
app.include_router(api.router)
app.include_router(image_proxy.router)


@app.get("/", response_class=HTMLResponse)
@app.get("/@{username}", response_class=HTMLResponse)
@app.get("/posts/{post_id}", response_class=HTMLResponse)
async def index(request: Request):
    return templates.TemplateResponse(
        "index.html",
        {"request": request, "sitename": SITENAME, "site_description": SITE_DESCRIPTION, "fediweb": FEDIWEB, "domain": DOMAIN},
    )


@app.get("/sw.js")
async def service_worker():
    """Served from the root so its scope covers the whole app."""
    path = os.path.join(BASE_DIR, "static", "sw.js")
    return FileResponse(path, media_type="application/javascript", headers={"Cache-Control": "no-cache"})
