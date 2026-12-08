from flask import g

from ..db import q


def site_setting(key, default=""):
    if "_settings" not in g:
        g._settings = {r["key"]: r["value"] for r in q("SELECT key, value FROM settings")}
    return g._settings.get(key, default)
