"""FastAPI entry point for Home WMS (works standalone and inside Home Assistant Ingress)."""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles

from app.database import init_db
from app.routes import ai, grocery, items, labels, leftovers, recipes, scan, settings, sources, zones

STATIC_DIR = Path(__file__).resolve().parent / "static"


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    yield


app = FastAPI(
    title="Home WMS",
    version="0.2.3",
    description="Home Warehouse Management System add-on for Home Assistant",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Register API routers
app.include_router(zones.router)
app.include_router(sources.router)
app.include_router(items.router)
app.include_router(scan.router)
app.include_router(leftovers.router)
app.include_router(grocery.router)
app.include_router(labels.router)
app.include_router(ai.router)
app.include_router(recipes.router)
app.include_router(settings.router)


@app.get("/api/health")
def health_check() -> dict:
    return {"status": "ok", "app": "Home WMS", "version": "0.2.1"}


if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


def _serve_index() -> FileResponse:
    return FileResponse(str(STATIC_DIR / "index.html"), headers={"Cache-Control": "no-store"})


@app.get("/")
def index() -> FileResponse:
    return _serve_index()


@app.get("/c/{code}")
def qr_lot_landing(code: str) -> HTMLResponse:
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    html = html.replace("<head>", '<head>\n  <base href="/">', 1)
    return HTMLResponse(content=html, headers={"Cache-Control": "no-store"})


@app.get("/b/{code}")
def qr_bin_landing(code: str) -> HTMLResponse:
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    html = html.replace("<head>", '<head>\n  <base href="/">', 1)
    return HTMLResponse(content=html, headers={"Cache-Control": "no-store"})
