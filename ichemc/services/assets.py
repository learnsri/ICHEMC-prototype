"""Registered project Assets -> safe /media URLs."""
from flask import g, url_for

from ..db import q

FALLBACK = "/static/img/fallback.svg"
ALLOWED_EXT = {".jpg", ".jpeg", ".png", ".webp"}


def asset_url(asset_id):
    if not asset_id:
        return FALLBACK
    cache = g.setdefault("_assets", {})
    if not cache:
        cache.update({r["id"]: r["relative_path"] for r in q("SELECT id, relative_path FROM assets")})
    rel = cache.get(asset_id)
    if rel and rel.startswith("static/"):  # generated demo images (e.g. fictional sponsor logos)
        return url_for("static", filename=rel[len("static/"):])
    return url_for("public.media", rel=rel) if rel else FALLBACK


def asset_ids_by_path():
    return {r["relative_path"]: r["id"] for r in q("SELECT id, relative_path FROM assets")}
