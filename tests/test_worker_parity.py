"""Worker counterparts of tests that read Flask's on-disk layout (uploads dir, backup ZIP with demo.sqlite, launcher),
plus hosted-only security checks (demo gate, no persona switch, no reset). Same assertions, against D1 + local R2.
Runs only with ICHEMC_TARGET=worker."""
import glob
import hashlib
import io
import json
import os
import shutil
import sqlite3
import subprocess
import zipfile
from pathlib import Path

import pyotp
import pytest
import requests
from pypdf import PdfReader

from ichemc.db import connect
from tests.conftest import PW, TARGET, Client

pytestmark = pytest.mark.skipif(TARGET != "worker", reason="Worker-only counterparts")
if TARGET == "worker":
    from tests import worker_target as wt


def rows(app, sql, *a):
    c = connect(app.config["DATABASE"])
    try:
        return c.execute(sql, a).fetchall()
    finally:
        c.close()


def val(app, sql, *a):
    r = rows(app, sql, *a)
    return r[0][0] if r else None


def run(app, sql, *a):
    c = connect(app.config["DATABASE"])
    try:
        c.execute(sql, a)
        c.commit()
    finally:
        c.close()


def admin(app):
    return Client(app).switch("admin")


class R2:
    """Local R2 bucket as stored by miniflare (object index in SQLite + blob files)."""

    def __init__(self):
        base = wt.STATE / "v3" / "r2"
        self.meta = glob.glob(str(base / "miniflare-R2BucketObject" / "*.sqlite"))[0]
        self.blobs = base / "ichemc-demo-files" / "blobs"

    def _q(self, sql, *a, write=False):
        c = sqlite3.connect(self.meta, timeout=30)
        try:
            r = c.execute(sql, a).fetchall()
            if write:
                c.commit()
            return r
        finally:
            c.close()

    def keys(self, prefix):
        return sorted(k for (k,) in self._q("SELECT key FROM _mf_objects WHERE key LIKE ? || '%'", prefix))

    def read(self, key):
        (bid,) = self._q("SELECT blob_id FROM _mf_objects WHERE key = ?", key)[0]
        return (self.blobs / bid).read_bytes()

    def delete(self, key):
        self._q("DELETE FROM _mf_objects WHERE key = ?", key, write=True)

    def put_copy(self, src_key, dst_key):
        r = self._q("SELECT blob_id, version, size, etag, uploaded, checksums, http_metadata, custom_metadata FROM _mf_objects WHERE key = ?", src_key)[0]
        self._q("INSERT OR REPLACE INTO _mf_objects VALUES (?,?,?,?,?,?,?,?,?)", dst_key, *r, write=True)


def uploads(r2):
    return [k for k in r2.keys("uploads/")]


def latest_backup(r2, kind=""):
    names = [k for k in r2.keys("backups/") if kind in k and k.endswith(".zip")]
    return names[-1]


def make_backup(app, r2):
    before = set(r2.keys("backups/"))
    assert admin(app).post("/admin/backups/create").status_code == 302
    new = sorted(set(r2.keys("backups/")) - before)
    assert len(new) == 1
    return new[0]


# ---------- seed / restart ----------
def test_seed_counts_and_valid_pdfs(app):
    c = connect(app.config["DATABASE"])
    assert c.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 8
    assert c.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 3
    assert c.execute("SELECT COUNT(*) FROM articles WHERE state='published'").fetchone()[0] >= 12
    assert c.execute("SELECT COUNT(*) FROM submissions").fetchone()[0] >= 10
    states = {r[0] for r in c.execute("SELECT state FROM submissions")}
    assert {"draft", "submitted", "under_review", "revision_requested", "revised", "accepted", "rejected", "published"} <= states
    assert {r[0] for r in c.execute("SELECT state FROM payments")} == {"succeeded", "failed", "cancelled", "pending"}
    assert {r[0] for r in c.execute("SELECT state FROM registrations")} >= {"pending_payment", "confirmed", "refunded"}
    ed, n = Client(app).switch("editor"), 0
    for (fid,) in c.execute("SELECT id FROM files"):
        r = ed.get(f"/files/{fid}")
        assert r.status_code == 200 and len(PdfReader(io.BytesIO(r.data)).pages) >= 1
        n += 1
    assert n >= 20
    assert c.execute("PRAGMA foreign_key_check").fetchall() == []


def test_restart_keeps_data_and_secret(app):
    c = Client(app).login("author")
    run(app, "UPDATE pages SET title='Edited by user' WHERE slug='about'")
    app.server.restart()
    assert "Edited by user" in Client(app).get("/about").get_data(as_text=True)
    assert c.get("/dashboard").status_code == 200  # same SECRET_KEY: existing signed session still valid
    assert val(app, "SELECT COUNT(*) FROM users") == 8


# ---------- private files (R2) ----------
def test_private_file_access_matrix(app):
    c = Client(app).switch("author")
    fid = val(app, "SELECT mv.file_id FROM manuscript_versions mv JOIN submissions s ON s.id = mv.submission_id JOIN users u ON u.id = s.owner_id "
                   "WHERE u.email='author@ichemc.example' AND s.state='draft' AND mv.file_id IS NOT NULL LIMIT 1") or \
        val(app, "SELECT f.id FROM files f JOIN users u ON u.id = f.owner_id WHERE u.email='author@ichemc.example' AND f.id NOT IN "
                 "(SELECT approved_file_id FROM articles WHERE approved_file_id IS NOT NULL) LIMIT 1")
    assert c.get(f"/files/{fid}").status_code == 200
    assert Client(app).get(f"/files/{fid}").status_code == 404
    assert Client(app).switch("participant").get(f"/files/{fid}").status_code == 404
    assert Client(app).switch("editor").get(f"/files/{fid}").status_code == 200
    name = val(app, "SELECT storage_name FROM files WHERE id=?", fid)
    assert Client(app).get(f"/static/{name}").status_code == 404 and Client(app).get(f"/media/{name}").status_code == 404
    assert Client(app).get("/_media/logos/ichemc-logo-M-n-01.png").status_code == 404  # build dir is not routable
    R2().delete("uploads/" + name)
    assert c.get(f"/files/{fid}").status_code == 404  # missing in storage


def test_operations_health_is_measured(app):
    r2, ad = R2(), admin(app)
    html = ad.get("/admin/operations").get_data(as_text=True)
    n_files = len(uploads(r2))
    assert f"Private upload files</dt><dd>{n_files} " in html and "ILLUSTRATIVE" in html and "<dd>ok " in html
    used = val(app, "SELECT storage_name FROM files LIMIT 1")
    r2.delete("uploads/" + used)
    assert "DB rows pointing to missing files</dt><dd>1</dd>" in ad.get("/admin/operations").get_data(as_text=True)
    ad.post("/admin/operations/record", {"title": "Checked disk space", "description": "ok"})
    assert "Checked disk space" in ad.get("/admin/operations").get_data(as_text=True)
    j = Client(app).get("/healthz").get_json()
    assert j["status"] == "ok" and j["version"]


# ---------- backup / restore ----------
def test_backup_contents_checksums_and_redaction(app, tmp_path):
    r2 = R2()
    c = Client(app).login("admin")
    c.post("/account/security", {"action": "begin", "password": PW})
    sec = val(app, "SELECT mfa_secret FROM users WHERE email='admin@ichemc.example'")
    c.post("/account/security", {"action": "confirm", "code": pyotp.TOTP(sec).now()})
    Client(app).post("/auth/forgot", {"email": "author@ichemc.example"})
    c.post("/admin/backups/create")
    raw_zip = r2.read(latest_backup(r2))
    with zipfile.ZipFile(io.BytesIO(raw_zip)) as zf:
        names = set(zf.namelist())
        man = json.loads(zf.read("manifest.json"))
        assert "manifest.json" in names and "data/users.json" in names and not any("secret" in n or n.endswith(".log") for n in names)
        assert man["format"] == "ichemc-demo-backup" and man["schema_version"] == 1
        for n, meta in man["files"].items():
            assert hashlib.sha256(zf.read(n)).hexdigest() == meta["sha256"]
        assert sum(1 for n in names if n.startswith("uploads/")) == len(uploads(r2))
        assert all(not n.startswith(("/", "..")) and ":" not in n for n in names)
        blob = b"".join(zf.read(n) for n in names)
        assert app.config["SECRET_KEY"].encode() not in blob and sec.encode() not in blob
        users = json.loads(zf.read("data/users.json"))
        u = dict(zip(users["columns"], next(r for r in users["rows"] if r[users["columns"].index("email")] == "admin@ichemc.example")))
        assert (u["mfa_secret"], u["mfa_enabled"]) == (None, 0)
        assert json.loads(zf.read("data/password_resets.json"))["rows"] == [] and json.loads(zf.read("data/auth_attempts.json"))["rows"] == []
    assert val(app, "SELECT mfa_enabled FROM users WHERE email='admin@ichemc.example'") == 1  # live DB untouched
    assert val(app, "SELECT COUNT(*) FROM backup_runs") == 1


def test_backup_download_admin_only_and_safe_names(app):
    name = make_backup(app, R2()).split("/", 1)[1]
    ad = admin(app)
    r = ad.get(f"/admin/backups/{name}/download")
    assert r.status_code == 200 and r.data[:2] == b"PK"
    assert ad.get("/admin/backups/..%2f..%2fdemo.sqlite/download").status_code == 404
    assert ad.get("/admin/backups/secret_key/download").status_code == 404
    assert Client(app).switch("editor").get(f"/admin/backups/{name}/download").status_code == 403


def test_restore_round_trip_with_snapshot_and_files(app):
    r2 = R2()
    name = make_backup(app, r2).split("/", 1)[1]
    files_before, secret = uploads(r2), app.config["SECRET_KEY"]
    ad = admin(app)
    run(app, "UPDATE pages SET title='CHANGED AFTER BACKUP' WHERE slug='about'")
    run(app, "DELETE FROM notifications")
    r2.put_copy(files_before[1], "uploads/" + "f" * 32 + ".pdf")  # extra object not in the backup
    r2.delete(files_before[0])  # object lost after the backup
    assert ad.post("/admin/backups/restore", {"existing": name, "confirm": "nope"}).status_code == 302
    assert val(app, "SELECT title FROM pages WHERE slug='about'") == "CHANGED AFTER BACKUP"  # not confirmed -> unchanged
    r = ad.post("/admin/backups/restore", {"existing": name, "confirm": "RESTORE"})
    assert r.status_code == 302
    assert val(app, "SELECT title FROM pages WHERE slug='about'") != "CHANGED AFTER BACKUP"
    assert val(app, "SELECT COUNT(*) FROM notifications") > 0
    assert uploads(r2) == files_before
    assert any(k.startswith("backups/ichemc-pre-restore-") for k in r2.keys("backups/"))
    assert app.config["SECRET_KEY"] == secret and app.config["MAINTENANCE"] is False
    assert val(app, "SELECT COUNT(*) FROM audit_events WHERE action='backup.restore'") == 1
    assert ad.get("/admin/backups").status_code == 200  # session survives (same admin id)
    from ichemc.services import commerce
    rid = val(app, "SELECT registration_id FROM tickets LIMIT 1")
    nonce = val(app, "SELECT nonce FROM tickets WHERE registration_id=?", rid)
    assert commerce.token_hash(commerce.ticket_token(rid, nonce, secret)) == val(app, "SELECT token_hash FROM tickets WHERE registration_id=?", rid)
    assert connect(app.config["DATABASE"]).execute("PRAGMA foreign_key_check").fetchall() == []


def test_restore_from_uploaded_archive_and_reset_mfa_and_links(app):
    r2 = R2()
    raw = r2.read(make_backup(app, r2))
    Client(app).post("/auth/forgot", {"email": "author@ichemc.example"})
    assert val(app, "SELECT COUNT(*) FROM password_resets") == 1
    r = admin(app).post("/admin/backups/restore", {"archive": (io.BytesIO(raw), "b.zip"), "confirm": "RESTORE"})
    assert r.status_code == 302
    assert val(app, "SELECT COUNT(*) FROM password_resets") == 0  # reset links revoked


def mutate_zip(raw, dst, edit):
    with zipfile.ZipFile(io.BytesIO(raw)) as zin, zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as zout:
        items = {i.filename: zin.read(i.filename) for i in zin.infolist()}
        extra = edit(items)
        extra = extra if isinstance(extra, dict) else {}
        for n, d in list(items.items()) + list(extra.items()):
            zout.writestr(n, d)


def bad_archives(tmp, good):
    import stat
    out = {}

    def add(name, fn):
        p = tmp / f"{name}.zip"
        mutate_zip(good, p, fn)
        out[name] = p
    add("traversal", lambda i: {"../evil.txt": b"x"})
    add("absolute", lambda i: {"/abs.txt": b"x"})
    add("unexpected", lambda i: {"other/file.txt": b"x"})
    add("extra_unlisted", lambda i: {"uploads/" + "e" * 32 + ".pdf": b"%PDF-1.4"})
    add("bad_checksum", lambda i: i.__setitem__("data/pages.json", i["data/pages.json"] + b" "))
    add("no_manifest", lambda i: i.pop("manifest.json"))
    add("bad_manifest", lambda i: i.__setitem__("manifest.json", b"{not json"))

    def schema(i):
        m = json.loads(i["manifest.json"]); m["schema_version"] = 99; i["manifest.json"] = json.dumps(m).encode()
    add("schema_version", schema)

    def corrupt(i):
        d = b"this is not json" * 100
        m = json.loads(i["manifest.json"]); m["files"]["data/pages.json"] = {"sha256": hashlib.sha256(d).hexdigest(), "size": len(d)}
        i["manifest.json"] = json.dumps(m).encode(); i["data/pages.json"] = d
    add("corrupt_db", corrupt)
    (tmp / "notzip.zip").write_bytes(b"PK this is not a zip")
    out["notzip"] = tmp / "notzip.zip"
    sp = tmp / "symlink.zip"
    with zipfile.ZipFile(io.BytesIO(good)) as zin, zipfile.ZipFile(sp, "w") as zout:
        for n in zin.namelist():
            zout.writestr(n, zin.read(n))
        zi = zipfile.ZipInfo("uploads/" + "a" * 32 + ".pdf")
        zi.external_attr = (stat.S_IFLNK | 0o777) << 16
        zout.writestr(zi, "/etc/passwd")
    out["symlink"] = sp
    return out


def test_malicious_and_corrupt_archives_rejected_without_changes(app, tmp_path):
    r2 = R2()
    good = r2.read(make_backup(app, r2))
    ad = admin(app)
    run(app, "UPDATE pages SET title='MARKER' WHERE slug='about'")
    snaps_before = len([k for k in r2.keys("backups/") if "pre-restore" in k])
    files_before = uploads(r2)
    for name, p in bad_archives(tmp_path, good).items():
        ad.post("/admin/backups/restore", {"archive": (io.BytesIO(p.read_bytes()), "x.zip"), "confirm": "RESTORE"})
        assert val(app, "SELECT title FROM pages WHERE slug='about'") == "MARKER", name
        assert app.config["MAINTENANCE"] is False, name
    assert len([k for k in r2.keys("backups/") if "pre-restore" in k]) == snaps_before  # validated before any snapshot/swap
    assert uploads(r2) == files_before and not any("evil" in k for k in r2.keys(""))


def test_zip_bomb_limits(app, tmp_path):
    MAX_FILES, MAX_ONE, MAX_TOTAL = wt.backup_limits()
    r2 = R2()
    good = r2.read(make_backup(app, r2))
    ad = admin(app)
    run(app, "UPDATE pages SET title='MARKER' WHERE slug='about'")
    cases = {
        "one_member_too_large": lambda i: {"uploads/" + "b" * 32 + ".pdf": b"\0" * (MAX_ONE + 1)},
        "too_many_files": lambda i: {f"uploads/{n:032x}.pdf": b"x" for n in range(MAX_FILES + 1)},
        "total_too_large": lambda i: {f"uploads/{n:032x}.pdf": b"\0" * (MAX_ONE - 10) for n in range(MAX_TOTAL // MAX_ONE + 1)},
    }
    for name, fn in cases.items():
        p = tmp_path / f"{name}.zip"
        mutate_zip(good, p, fn)
        assert p.stat().st_size < 10 * 1024 * 1024, name  # deflated: fits the request limit, expands past the cap
        r = ad.post("/admin/backups/restore", {"archive": (io.BytesIO(p.read_bytes()), "x.zip"), "confirm": "RESTORE"}, follow_redirects=True)
        html = r.get_data(as_text=True)
        assert ("too large" in html or "size limit" in html or "too many" in html), name
        assert val(app, "SELECT title FROM pages WHERE slug='about'") == "MARKER", name


def test_restore_requires_admin_and_csrf(app):
    name = make_backup(app, R2()).split("/", 1)[1]
    assert Client(app).switch("editor").post("/admin/backups/restore", {"existing": name, "confirm": "RESTORE"}).status_code == 403
    assert admin(app).post("/admin/backups/restore", {"existing": name, "confirm": "RESTORE"}, token=False).status_code == 400
    assert admin(app).post("/admin/backups/restore", {"existing": "../../etc/passwd", "confirm": "RESTORE"}).status_code == 404


# ---------- reset (local test config only; 404 on the hosted config, see below) ----------
def test_reset_restores_seed_and_preserves_inputs(app):
    r2, ad = R2(), admin(app)
    ad.post("/admin/pages/new", {"slug": "temp-page", "title": "Temp", "plain_body": "b", "kind": "page", "published": "on"})
    Client(app).post("/auth/signup", {"email": "temp@example.org", "display_name": "Temp User", "password": "Longer#Pass1", "password2": "Longer#Pass1"})
    assert ad.post("/admin/demo/reset", {"confirm": "no"}).status_code == 302 and val(app, "SELECT COUNT(*) FROM pages WHERE slug='temp-page'") == 1
    assert Client(app).switch("editor").post("/admin/demo/reset", {"confirm": "RESET"}).status_code == 403
    r = ad.post("/admin/demo/reset", {"confirm": "RESET"})
    assert r.status_code == 302 and "/auth/login" in r.headers["Location"]
    assert val(app, "SELECT COUNT(*) FROM pages WHERE slug='temp-page'") == 0 and val(app, "SELECT COUNT(*) FROM users WHERE email='temp@example.org'") == 0
    assert val(app, "SELECT COUNT(*) FROM users") == 8 and val(app, "SELECT COUNT(*) FROM articles WHERE state='published'") >= 12
    assert any("pre-reset" in k for k in r2.keys("backups/"))
    n = len(uploads(r2))
    assert n >= 20 and connect(app.config["DATABASE"]).execute("PRAGMA foreign_key_check").fetchall() == []
    for k in uploads(r2):
        assert len(PdfReader(io.BytesIO(r2.read(k))).pages) >= 1
    admin(app).post("/admin/demo/reset", {"confirm": "RESET"})  # idempotent
    assert val(app, "SELECT COUNT(*) FROM users") == 8 and len(uploads(r2)) == n


# ---------- hosted configuration (no PERSONA_SWITCH, demo gate on, real hostname) ----------
@pytest.fixture()
def hosted(app, tmp_path):
    """Second Worker instance with the production-like vars on a copy of the seeded state."""
    state = wt.W / ".wrangler" / "test-hosted"
    shutil.rmtree(state, ignore_errors=True)
    shutil.copytree(wt.STATE, state, ignore=shutil.ignore_patterns("*.log"))
    port = wt.PORT + 1
    proc = subprocess.Popen(wt.WRANGLER + ["dev", "--local", "--port", str(port), "--persist-to", str(state), "--show-interactive-dev-session=false",
                                           "--var", f"SECRET_KEY:{app.config['SECRET_KEY']}", "--var", "ALLOWED_HOSTS:demo.test",
                                           "--var", "DEMO_GATE_PASSPHRASE:correct horse battery staple"],
                            cwd=wt.W, env=wt.ENV, stdout=open(tmp_path / "hosted.log", "w"), stderr=subprocess.STDOUT)
    base = f"http://127.0.0.1:{port}"
    s = requests.Session()
    s.trust_env = False
    import time
    for _ in range(120):
        try:
            s.get(base + "/", headers={"Host": "demo.test"}, timeout=5)
            break
        except requests.RequestException:
            time.sleep(1)
    yield base, s
    subprocess.run(f"taskkill /F /T /PID {proc.pid}", shell=True, capture_output=True) if os.name == "nt" else proc.kill()
    shutil.rmtree(state, ignore_errors=True)


def test_hosted_gate_and_persona_switch_blocked(hosted):
    base, s = hosted
    H = {"Host": "demo.test"}
    get = lambda p, **kw: s.get(base + p, headers={**H, **kw.pop("headers", {})}, allow_redirects=False, **kw)
    # gate in front of pages, files, static, media, health, admin and reset
    for p in ["/", "/files/1", "/static/css/tokens.css", "/media/logos/ichemc-logo-M-n-01.png", "/healthz", "/admin", "/admin/demo/reset", "/auth/login"]:
        r = get(p)
        assert r.status_code == 401 and "Demo passphrase" in r.text, p
    assert s.post(base + "/demo/switch", headers=H, data={"persona": "1"}, allow_redirects=False).status_code == 401
    assert s.get(base + "/", headers={"Host": "evil.test"}).status_code == 400  # untrusted host
    bad = s.post(base + "/__demo-gate", headers=H, data={"passphrase": "wrong", "next": "/"}, allow_redirects=False)
    assert bad.status_code == 401 and "ichemc_gate" not in bad.headers.get("Set-Cookie", "")
    ok = s.post(base + "/__demo-gate", headers=H, data={"passphrase": "correct horse battery staple", "next": "/conferences"}, allow_redirects=False)
    assert ok.status_code == 303 and ok.headers["Location"] == "/conferences"
    sc = ok.headers["Set-Cookie"]
    assert "HttpOnly" in sc and "Secure" in sc and "SameSite=Lax" in sc
    gate = {"Cookie": sc.split(";")[0]}  # Secure cookie: send explicitly over local http
    assert get("/", headers=gate).status_code == 200
    assert "Not an official IChemC service" in get("/", headers=gate).text
    assert get("/static/css/tokens.css", headers=gate).status_code == 200
    html = get("/", headers=gate).text
    assert "DEMO persona" not in html  # persona switch hidden
    # persona switch and reset are unreachable even with the gate cookie
    tok = get("/help", headers=gate).text.split('name="csrf-token" content="')[1].split('"')[0]
    cookies = "; ".join([gate["Cookie"]] + [c.split(";")[0] for c in [get("/help", headers=gate).headers.get("Set-Cookie", "")] if c])
    assert s.post(base + "/demo/switch", headers={**H, "Cookie": cookies}, data={"persona": "8", "csrf_token": tok}).status_code in (400, 404)
    assert get("/admin/demo/reset", headers=gate).status_code in (302, 404)  # login required or not found, never the reset form
    # forged gate cookie rejected
    assert get("/", headers={"Cookie": "ichemc_gate=9999999999.AAAA"}).status_code == 401


def test_hosted_without_gate_passphrase_fails_closed(app, tmp_path):
    port = wt.PORT + 2
    proc = subprocess.Popen(wt.WRANGLER + ["dev", "--local", "--port", str(port), "--persist-to", str(tmp_path / "s"), "--show-interactive-dev-session=false",
                                           "--var", f"SECRET_KEY:{app.config['SECRET_KEY']}", "--var", "ALLOWED_HOSTS:demo.test"],
                            cwd=wt.W, env=wt.ENV, stdout=open(tmp_path / "nogate.log", "w"), stderr=subprocess.STDOUT)
    s = requests.Session()
    s.trust_env = False
    import time
    try:
        for _ in range(120):
            try:
                r = s.get(f"http://127.0.0.1:{port}/", headers={"Host": "demo.test"}, timeout=5)
                break
            except requests.RequestException:
                time.sleep(1)
        assert r.status_code == 503
    finally:
        subprocess.run(f"taskkill /F /T /PID {proc.pid}", shell=True, capture_output=True) if os.name == "nt" else proc.kill()
