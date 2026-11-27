"""Web UI for the hex tile generator.

    uv run uvicorn app:app --reload        # then open http://127.0.0.1:8000

Icons come from icons/aws (see import_icons.py). Tiles are built on demand
with hex_tiles.build_tile and cached in memory.

Deployed behind CloudFront (see infra/): HEX_ORIGIN_SECRET makes the app
refuse requests that didn't come through CloudFront.
"""
from __future__ import annotations

import json
import os
import secrets
import threading
from functools import lru_cache
from pathlib import Path
from typing import Literal

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles

import claims
from hex_tiles import Tile, TileOptions, build_tile, mesh_bytes

ROOT = Path(__file__).parent
ICONS = ROOT / "icons" / "aws"
INDEX = {e["id"]: e for e in json.loads((ICONS / "index.json").read_text())}

ORIGIN_SECRET = os.environ.get("HEX_ORIGIN_SECRET", "")

app = FastAPI(title="Hex tiles", docs_url=None, redoc_url=None, openapi_url=None)
claims.init(set(INDEX))
app.include_router(claims.router)
if not os.environ.get("HEX_ADMIN_KEY"):
    print(f"Claims admin: /admin?key=<key in {claims.KEY_FILE}>")


@app.middleware("http")
async def edge(request: Request, call_next):
    # Only CloudFront knows the origin secret, so direct hits on the API Gateway URL
    # (which could spoof CloudFront-Viewer-Address to dodge rate limits) are refused.
    if ORIGIN_SECRET and not secrets.compare_digest(
            request.headers.get("x-origin-verify", ""), ORIGIN_SECRET):
        return PlainTextResponse("Forbidden", status_code=403)
    resp = await call_next(request)
    if "cache-control" not in resp.headers:
        path = request.url.path
        dynamic = path.startswith(("/api/", "/admin"))
        resp.headers["Cache-Control"] = "no-store" if dynamic else "public, max-age=300"
    return resp


_build_lock = threading.Lock()


@lru_cache(maxsize=128)
def _cached_tile(service: str, opts: TileOptions) -> Tile:
    return build_tile(ICONS / INDEX[service]["file"], opts)


def get_tile(service: str, opts: TileOptions) -> Tile:
    if service not in INDEX:
        raise HTTPException(404, f"unknown service {service!r}")
    if opts.logo > opts.flat * 0.8:
        raise HTTPException(422, "logo is too large for the tile (max 80% of the tile size)")
    if opts.rim < opts.depth * 0.3:
        raise HTTPException(422, "rim is too thin to hold the dovetail joints")
    with _build_lock:  # geometry is CPU-bound; also avoids building the same tile twice at once
        try:
            return _cached_tile(service, opts)
        except ValueError as e:
            raise HTTPException(422, str(e)) from e


def options(
    style: Literal["skeleton", "raised"] = "skeleton",
    flat: float = Query(100, ge=60, le=180),
    base: float = Query(4.0, ge=1.6, le=10),
    relief: float = Query(2.0, ge=0.4, le=6),
    logo: float = Query(58, ge=20, le=140),
    clearance: float = Query(0.15, ge=0, le=0.6),
    rim: float = Query(4.0, ge=2.4, le=10),
    bridge: float = Query(2.4, ge=1.2, le=6),
    min_line: float = Query(0.35, ge=0, le=1.2),
) -> TileOptions:
    # Round so tiny slider noise doesn't defeat the cache.
    r = lambda v: round(v, 2)  # noqa: E731
    return TileOptions(style=style, flat=r(flat), base=r(base), relief=r(relief), logo=r(logo),
                       clearance=r(clearance), rim=r(rim), bridge=r(bridge), min_line=r(min_line))


@app.get("/api/services")
def services(response: Response):
    response.headers["Cache-Control"] = "public, max-age=300"
    return [{k: e[k] for k in ("id", "name", "category", "color")} | {"ok": e.get("ok", True)}
            for e in INDEX.values()]


@app.get("/api/icons/{service}.svg")
def icon(service: str):
    if service not in INDEX:
        raise HTTPException(404)
    return FileResponse(ICONS / INDEX[service]["file"], media_type="image/svg+xml",
                        headers={"Cache-Control": "public, max-age=86400"})


PARTS = Literal["base.stl", "top.stl", "tile.stl", "tile.3mf"]


@app.get("/api/tile/{service}/{part}")
def tile(service: str, part: PARTS, opts: TileOptions = Depends(options)):
    t = get_tile(service, opts)
    style, flat = opts.style, opts.flat
    headers = {"X-Tile-Pieces": str(t.pieces), "Cache-Control": "public, max-age=3600"}
    if part == "base.stl":
        return Response(mesh_bytes(t.base), media_type="model/stl", headers=headers)
    if part == "top.stl":
        return Response(mesh_bytes(t.top), media_type="model/stl", headers=headers)
    fname = f"{service}_{style}_{flat:g}mm"
    if part == "tile.stl":
        headers["Content-Disposition"] = f'attachment; filename="{fname}.stl"'
        return Response(t.stl(), media_type="model/stl", headers=headers)
    headers["Content-Disposition"] = f'attachment; filename="{fname}.3mf"'
    return Response(t.threemf(), media_type="model/3mf", headers=headers)


# Locally the app also serves the page; in AWS the page is on S3 behind CloudFront.
if (ROOT / "web").is_dir():
    app.mount("/", StaticFiles(directory=ROOT / "web", html=True), name="web")
