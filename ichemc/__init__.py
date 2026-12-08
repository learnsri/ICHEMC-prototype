"""IChemC local demo: Flask application factory."""
import os
import secrets
from pathlib import Path

from flask import Flask, g, jsonify, redirect, render_template, request, session, url_for
from flask_wtf.csrf import CSRFError, CSRFProtect
from werkzeug.exceptions import HTTPException

from . import db as dbm
from .util import fmt_date, fmt_dt, money, paragraphs, utc_to_input

ROOT = Path(__file__).resolve().parent.parent
APP_VERSION = "1.0.0-demo"
LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "[::1]"}
LOOPBACK_PEERS = {"127.0.0.1", "::1"}
csrf = CSRFProtect()


def create_app(test_config=None):
    app = Flask(__name__, instance_path=str(ROOT / "instance"))
    cfg = dict(test_config or {})
    inst = Path(cfg.get("INSTANCE_DIR") or os.environ.get("ICHEMC_INSTANCE") or ROOT / "instance").resolve()
    for sub in ("", "uploads", "backups"):
        (inst / sub).mkdir(parents=True, exist_ok=True)
    secret_file = inst / "secret_key"
    if not secret_file.exists() and not os.environ.get("ICHEMC_SECRET_KEY"):
        secret_file.write_text(secrets.token_hex(32))
    app.config.update(
        DEMO_MODE=True, INSTANCE_DIR=inst, DATABASE=str(inst / "demo.sqlite"), UPLOAD_DIR=inst / "uploads",
        BACKUP_DIR=inst / "backups", ASSETS_DIR=ROOT / "Assets", SECRET_KEY=os.environ.get("ICHEMC_SECRET_KEY") or secret_file.read_text().strip(),
        MAX_CONTENT_LENGTH=10 * 1024 * 1024, SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=os.environ.get("ICHEMC_SECURE_COOKIES") == "1",  # set 1 when served over HTTPS
        PERMANENT_SESSION_LIFETIME=8 * 3600, MAINTENANCE=False, APP_VERSION=APP_VERSION,
        ALLOWED_HOSTS=LOOPBACK_HOSTS | {h.strip() for h in os.environ.get("ICHEMC_ALLOWED_HOSTS", "").split(",") if h.strip()},
        ALLOWED_PEERS=LOOPBACK_PEERS, WTF_CSRF_TIME_LIMIT=None)
    app.config.update(cfg)
    csrf.init_app(app)

    if not Path(app.config["DATABASE"]).exists():
        from .services.seed import seed_all
        seed_all(app)

    app.teardown_appcontext(dbm.close_db)
    app.jinja_env.filters.update(money=money, dt=fmt_dt, date=fmt_date, paragraphs=paragraphs, tinput=utc_to_input)

    from . import admin, auth, events, public, publishing
    for mod in (public, auth, events, publishing, admin):
        app.register_blueprint(mod.bp)

    from .auth import load_user, persona_list
    from .services.assets import asset_url

    @app.before_request
    def guard():
        host = request.host.rsplit(":", 1)[0] if not request.host.startswith("[") else request.host.split("]")[0] + "]"
        if host not in app.config["ALLOWED_HOSTS"]:
            return render_template("error.html", code=400, title="Untrusted host", msg="This demo only answers on localhost."), 400
        if app.config["MAINTENANCE"] and request.method not in ("GET", "HEAD") and not request.path.startswith("/static"):
            return render_template("error.html", code=503, title="Maintenance", msg="A restore is in progress. Try again shortly."), 503
        load_user()

    @app.after_request
    def finish(resp):
        if resp.status_code < 500 and "db" in g:
            g.db.commit()
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["Referrer-Policy"] = "same-origin"
        # style 'unsafe-inline': the vendored QR scanner sets inline styles; scripts stay self-only.
        resp.headers["Content-Security-Policy"] = (
            "default-src 'self'; img-src 'self' data: blob:; style-src 'self' 'unsafe-inline'; script-src 'self'; "
            "media-src 'self' blob:; worker-src blob:; frame-ancestors 'none'; form-action 'self'; base-uri 'self'")
        if request.endpoint and request.endpoint != "static" and "Cache-Control" not in resp.headers:
            resp.headers["Cache-Control"] = "no-store" if g.get("user") else "no-cache"
        return resp

    @app.context_processor
    def inject():
        from .services.settings import site_setting
        return dict(user=g.get("user"), roles=g.get("roles", set()), personas=persona_list() if app.config["DEMO_MODE"] else [],
                    demo_mode=app.config["DEMO_MODE"], asset_url=asset_url, site=site_setting, app_version=APP_VERSION,
                    demo_bypass=session.get("demo_bypass"))

    def wants_json():
        return request.is_json or request.headers.get("X-Requested-With") == "fetch"

    def err(code, title, msg):
        if wants_json():
            return jsonify(ok=False, error=title, message=msg), code
        return render_template("error.html", code=code, title=title, msg=msg), code

    @app.errorhandler(CSRFError)
    def _csrf(e):
        return err(400, "Security check failed", "Your form expired or was not sent from this site. Reload the page and try again.")

    @app.errorhandler(HTTPException)
    def _http(e):
        msgs = {400: "The request could not be understood.", 403: "You do not have permission to view this.", 404: "That page or record does not exist.",
                405: "That action is not allowed here.", 409: "That action conflicts with the current state of the record.",
                413: "The upload is too large (limit 10 MiB).", 503: "Service temporarily unavailable."}
        return err(e.code, e.name, msgs.get(e.code, e.description or "Request failed."))

    @app.errorhandler(Exception)
    def _500(e):
        app.logger.exception("Unhandled error")
        if "db" in g:
            g.db.rollback()
        return err(500, "Something went wrong", "The error was logged locally. Your data was not changed by this request.")

    @app.cli.command("seed")
    def seed_cmd():
        """Reset the demo database and uploads to the deterministic seed."""
        from .services.seed import reset_demo
        reset_demo(app)
        print("Demo data reset.")

    @app.cli.command("reminders")
    def reminders_cmd():
        from .services.reminders import run_reminders
        with app.app_context():
            print(f"Reminders created: {run_reminders()}")
            dbm.get_db().commit()

    return app
