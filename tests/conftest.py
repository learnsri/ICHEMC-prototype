import os
import re
import secrets
import shutil
import tempfile
from pathlib import Path

import pytest

from ichemc import create_app

PW = os.environ.setdefault("ICHEMC_DEMO_PASSWORD", secrets.token_urlsafe(12))  # per-run password for seeded test accounts
TARGET = os.environ.get("ICHEMC_TARGET", "flask")  # "worker" runs the same tests against the Cloudflare Worker


if TARGET == "worker":
    from tests import worker_target as wt

    @pytest.fixture(scope="session")
    def worker_server():
        srv = wt.Server()
        yield srv
        srv.stop()

    @pytest.fixture()
    def app(worker_server, tmp_path):
        worker_server.reset()
        return wt.WorkerApp(worker_server, tmp_path)

    def pytest_collection_modifyitems(config, items):
        for it in items:
            why = wt.skip_reason(it.nodeid)
            if why:
                it.add_marker(pytest.mark.skip(reason="flask-only: " + why))


@pytest.fixture(scope="session")
def seed_dir():
    d = Path(tempfile.mkdtemp(prefix="ichemc-seed-"))
    create_app({"INSTANCE_DIR": d, "TESTING": True})
    yield d
    shutil.rmtree(d, ignore_errors=True)


@pytest.fixture(name="app" if TARGET != "worker" else "flask_app")
def _flask_app(seed_dir, tmp_path):
    d = tmp_path / "inst"
    shutil.copytree(seed_dir, d)
    a = create_app({"INSTANCE_DIR": d, "TESTING": True})
    a.config["PROPAGATE_EXCEPTIONS"] = False
    return a


class Client:
    """Test client that always sends a real CSRF token (CSRF stays enabled)."""

    def __init__(self, app):
        self.app, self.c = app, app.test_client()

    def token(self):
        html = self.c.get("/help").get_data(as_text=True)
        return re.search(r'name="csrf-token" content="([^"]+)"', html).group(1)

    def get(self, path, **kw):
        return self.c.get(path, **kw)

    def post(self, path, data=None, token=True, **kw):
        data = dict(data or {})
        if token:
            data["csrf_token"] = self.token()
        return self.c.post(path, data=data, **kw)

    def login(self, who, password=PW):
        r = self.post("/auth/login", {"email": f"{who}@ichemc.example", "password": password})
        assert r.status_code == 302, r.get_data(as_text=True)[:300]
        return self

    def switch(self, who):
        from ichemc.db import connect
        c = connect(self.app.config["DATABASE"])
        try:
            uid = c.execute("SELECT id FROM users WHERE email = ?", (f"{who}@ichemc.example",)).fetchone()[0]
        finally:
            c.close()
        r = self.post("/demo/switch", {"persona": str(uid)})
        assert r.status_code == 302
        return self

    def db(self):
        from ichemc.db import connect
        return connect(self.app.config["DATABASE"])


@pytest.fixture()
def cl(app):
    return Client(app)


def as_user(app, who):
    return Client(app).login(who)
