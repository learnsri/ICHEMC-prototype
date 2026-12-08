"""Run the existing black-box tests against the Cloudflare Worker (wrangler dev, local D1 + R2).

Select with ICHEMC_TARGET=worker. The Worker is built, migrated and seeded from the reference seed once per session;
each test gets the seeded D1 state restored. app.config mimics the Flask keys the tests read.
"""
import contextlib
import glob
import json
import os
import re
import secrets
import shutil
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
W = ROOT / "worker"
STATE = W / ".wrangler" / "test-state"  # no '~' short names: local D1 fails on them
PORT = int(os.environ.get("ICHEMC_WORKER_PORT", "8788"))
BASE = f"http://127.0.0.1:{PORT}"
WRANGLER = ["node", str(W / "node_modules" / "wrangler" / "bin" / "wrangler.js")]
ENV = {**os.environ, "CI": "1", "WRANGLER_SEND_METRICS": "false", "NO_PROXY": "127.0.0.1,localhost"}


def _run(args, **kw):
    r = subprocess.run(WRANGLER + args, cwd=W, env=ENV, capture_output=True, text=True, encoding="utf-8", errors="replace", **kw)
    if r.returncode:
        raise RuntimeError(f"wrangler {' '.join(args[:3])} failed:\n{r.stdout[-2000:]}\n{r.stderr[-2000:]}")
    return r.stdout


def d1_file():
    files = [f for f in glob.glob(str(STATE / "v3" / "d1" / "**" / "*.sqlite"), recursive=True) if "metadata" not in f]
    assert len(files) == 1, files
    return files[0]


class Server:
    def __init__(self):
        self.secret = secrets.token_hex(32)
        self.proc = None
        shutil.rmtree(STATE, ignore_errors=True)
        subprocess.run(["node", "tools/build.mjs"], cwd=W, check=True, capture_output=True)
        subprocess.run([sys.executable, "tools/seed_export.py", "--local-test"], cwd=W, check=True, capture_output=True,
                       env={**os.environ, "ICHEMC_SECRET_KEY": self.secret})
        common = ["--local", "--persist-to", str(STATE)]
        _run(["d1", "migrations", "apply", "DB"] + common)
        _run(["d1", "execute", "DB", "--file", "seed/seed.sql"] + common)
        for f in sorted((W / "seed" / "files").iterdir()):
            ct = "application/pdf" if f.suffix == ".pdf" else "image/png" if f.suffix == ".png" else "image/jpeg"
            _run(["r2", "object", "put", f"ichemc-demo-files/uploads/{f.name}", "--file", str(f), "--content-type", ct] + common)
        self.start()
        self._make_baseline()
        self.snapshot = STATE / "seed-snapshot.sqlite"
        src = sqlite3.connect(d1_file(), timeout=30)
        dst = sqlite3.connect(self.snapshot)
        src.backup(dst)
        src.close(), dst.close()

    def _make_baseline(self):
        """Store the seeded state as backups/_baseline.zip (used by the local-only reset), then remove the traces."""
        s = requests.Session()
        s.trust_env = False
        tok = lambda: re.search(r'name="csrf-token" content="([^"]+)"', s.get(BASE + "/help").text).group(1)
        uid = sqlite3.connect(d1_file()).execute("SELECT id FROM users WHERE email='admin@ichemc.example'").fetchone()[0]
        assert s.post(BASE + "/demo/switch", data={"persona": str(uid), "csrf_token": tok()}, allow_redirects=False).status_code == 302
        assert s.post(BASE + "/admin/backups/create", data={"csrf_token": tok()}, allow_redirects=False).status_code == 302
        meta = glob.glob(str(STATE / "v3" / "r2" / "miniflare-R2BucketObject" / "*.sqlite"))[0]
        m = sqlite3.connect(meta, timeout=30)
        (key,) = m.execute("SELECT key FROM _mf_objects WHERE key LIKE 'backups/ichemc-manual-%'").fetchone()
        m.execute("UPDATE _mf_objects SET key = 'backups/_baseline.zip' WHERE key = ?", (key,))
        m.commit(), m.close()
        c = sqlite3.connect(d1_file(), timeout=30, isolation_level=None)
        trig = c.execute("SELECT name, sql FROM sqlite_master WHERE type='trigger' AND tbl_name='audit_events'").fetchall()
        c.execute("BEGIN IMMEDIATE")
        for n, _ in trig:
            c.execute(f'DROP TRIGGER "{n}"')
        c.execute("DELETE FROM audit_events WHERE action LIKE 'backup.%' OR action LIKE 'demo.%' OR action LIKE 'auth.%'")
        c.execute("DELETE FROM backup_runs")
        for _, sql in trig:
            c.execute(sql)
        c.execute("COMMIT")
        c.close()

    def start(self):
        self.log = open(STATE / "dev.log", "a", encoding="utf-8")
        self.proc = subprocess.Popen(WRANGLER + ["dev", "--local", "--port", str(PORT), "--persist-to", str(STATE), "--show-interactive-dev-session=false",
                                                 "--var", f"SECRET_KEY:{self.secret}", "--var", "PERSONA_SWITCH:1", "--var", "ALLOWED_HOSTS:"],
                                     cwd=W, env=ENV, stdout=self.log, stderr=subprocess.STDOUT)
        for _ in range(120):
            try:
                if requests.get(BASE + "/help", timeout=5).status_code == 200:
                    return
            except requests.RequestException:
                pass
            time.sleep(1)
        raise RuntimeError("wrangler dev did not start; see " + str(STATE / "dev.log"))

    def stop(self):
        if self.proc:
            subprocess.run(f"taskkill /F /T /PID {self.proc.pid}", shell=True, capture_output=True) if os.name == "nt" else self.proc.kill()
            self.proc.wait(timeout=30)
            self.proc = None
            self.log.close()

    def restart(self):
        self.stop()
        self.start()

    def reset(self):
        """Restore every app table (incl. append-only audit_events) to the seeded state."""
        for attempt in range(30):  # the Worker may still hold the write lock from the previous test's last request
            try:
                return self._reset()
            except sqlite3.OperationalError as e:
                if "locked" not in str(e) or attempt == 29:
                    raise
                time.sleep(1)

    def _reset(self):
        c = sqlite3.connect(d1_file(), timeout=30, isolation_level=None)
        try:
            c.execute("PRAGMA foreign_keys=OFF")
            c.execute("ATTACH DATABASE ? AS s", (str(self.snapshot),))
            tables = [r[0] for r in c.execute("SELECT name FROM s.sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' AND name NOT LIKE '_cf_%' AND name <> 'd1_migrations'")]
            trig = c.execute("SELECT name, sql FROM s.sqlite_master WHERE type='trigger'").fetchall()
            c.execute("BEGIN IMMEDIATE")
            for name, _ in trig:
                c.execute(f'DROP TRIGGER IF EXISTS main."{name}"')
            for t in tables:
                c.execute(f'DELETE FROM main."{t}"')
                c.execute(f'INSERT INTO main."{t}" SELECT * FROM s."{t}"')
            for _, sql in trig:
                c.execute(sql)
            c.execute("COMMIT")
            c.execute("DETACH DATABASE s")
        finally:
            c.close()


class Resp:
    def __init__(self, r):
        self._r, self.status_code, self.data, self.headers = r, r.status_code, r.content, r.headers
        self.mimetype = (r.headers.get("Content-Type") or "").split(";")[0]
        self.content_type = r.headers.get("Content-Type")
        self.location = r.headers.get("Location")
        self.request = type("Req", (), {"path": requests.utils.urlparse(r.url).path})()

    def get_data(self, as_text=False):
        return self._r.text if as_text else self.data

    @property
    def text(self):
        return self._r.text

    @property
    def json(self):
        try:
            return self._r.json()
        except ValueError:
            return None

    def get_json(self):
        return self.json


class TestClient:
    """The subset of werkzeug's test client the tests use, over real HTTP."""

    def __init__(self):
        self.s = requests.Session()
        self.s.trust_env = False

    def open(self, method, path, data=None, json=None, headers=None, follow_redirects=False, content_type=None, query_string=None, environ_base=None, **kw):
        files, form = {}, None
        if isinstance(data, dict):
            form = []
            for k, v in data.items():
                for item in (v if isinstance(v, list) else [v]):
                    if isinstance(item, tuple):
                        f = item[0]
                        files.setdefault(k, []).append((item[1], f.read() if hasattr(f, "read") else f, item[2] if len(item) > 2 else None))
                    elif item is not None:
                        form.append((k, item if isinstance(item, (str, bytes)) else str(item)))
        elif data is not None:
            form = data
        h = dict(headers or {})
        if content_type and not files and "multipart" not in content_type:
            h["Content-Type"] = content_type
        r = self.s.request(method, BASE + path, params=query_string, data=form, json=json, headers=h, allow_redirects=follow_redirects,
                           files=[(k, x) for k, lst in files.items() for x in lst] or None, timeout=60)
        return Resp(r)

    def get(self, path, **kw):
        return self.open("GET", path, **kw)

    def post(self, path, **kw):
        return self.open("POST", path, **kw)

    def head(self, path, **kw):
        return self.open("HEAD", path, **kw)


class Config(dict):
    """Flask-style config; MAINTENANCE maps to the Worker's settings row."""

    def __init__(self, server, db):
        super().__init__(DATABASE=db, SECRET_KEY=server.secret, DEMO_MODE=True, TESTING=True)
        self._db = db

    def __getitem__(self, k):
        if k == "MAINTENANCE":
            c = sqlite3.connect(self._db)
            try:
                r = c.execute("SELECT value FROM settings WHERE key='maintenance'").fetchone()
            finally:
                c.close()
            return bool(r and r[0] == "1")
        return super().__getitem__(k)

    def __setitem__(self, k, v):
        if k == "MAINTENANCE":
            c = sqlite3.connect(self._db)
            c.execute("INSERT INTO settings (key, value) VALUES ('maintenance', ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value", ("1" if v else "0",))
            c.commit(), c.close()
            return
        super().__setitem__(k, v)


class WorkerApp:
    def __init__(self, server, tmp_path):
        self.server = server
        self.config = Config(server, d1_file())
        self._tmp = tmp_path
        self._flask = None

    def test_client(self):
        return TestClient()

    def app_context(self):
        """Flask app on the same D1 file, for tests that compute values with reference helpers (e.g. ticket tokens)."""
        if self._flask is None:
            sys.path.insert(0, str(ROOT))
            from ichemc import create_app
            self._flask = create_app({"INSTANCE_DIR": self._tmp / "flask-ref", "DATABASE": self.config["DATABASE"], "SECRET_KEY": self.server.secret, "TESTING": True})
        return self._flask.app_context()


# Tests that read Flask's on-disk layout or Flask-only process behaviour; each has a Worker counterpart in
# tests/test_worker_parity.py with the same assertions against R2/D1 (named in the reason).
FLASK_ONLY = {
    "test_foundation_auth.py::test_seed_counts_and_valid_pdfs": "reads uploads from disk -> test_worker_parity::test_seed_counts_and_valid_pdfs",
    "test_foundation_auth.py::test_repeat_startup_keeps_data_and_secret": "Flask create_app restart -> test_worker_parity::test_restart_keeps_data_and_secret",
    "test_foundation_auth.py::test_port_in_use_fails_without_fallback": "python app.py launcher only (not part of the Worker)",
    "test_foundation_auth.py::test_demo_switch_gating": "REMOTE_ADDR/DEMO_MODE toggles -> test_worker_parity::test_hosted_gate_and_persona_switch_blocked",
    "test_publishing.py::test_private_file_access_matrix": "deletes upload from disk -> test_worker_parity::test_private_file_access_matrix",
    "test_admin_ops.py::test_operations_health_is_measured": "unlinks upload on disk -> test_worker_parity::test_operations_health_is_measured",
}
BACKUP_FS = ("test_backup_", "test_restore_", "test_malicious_and_corrupt_archives", "test_zip_bomb", "test_failed_swap", "test_reset_")


def skip_reason(nodeid):
    tail = nodeid.split("tests/")[-1]
    for k, v in FLASK_ONLY.items():
        if tail.startswith(k):
            return v
    fn = tail.split("::")[-1]
    if tail.startswith("test_admin_ops.py") and fn.startswith(BACKUP_FS):
        return "Flask backup ZIP/SQLite file format and BACKUP_DIR -> test_worker_parity::test_backup_* / test_restore_*"
    return None


def backup_limits():
    """MAX_FILES, MAX_ONE, MAX_TOTAL as declared in worker/src/services/backup.ts."""
    src = (W / "src" / "services" / "backup.ts").read_text(encoding="utf-8")
    m = re.search(r"MAX_FILES = ([\d* ]+), MAX_TOTAL = ([\d* ]+), MAX_ONE = ([\d* ]+);", src)
    ev = lambda e: eval(e, {"__builtins__": {}})  # simple integer products like 16 * 1024 * 1024
    return ev(m.group(1)), ev(m.group(3)), ev(m.group(2))
