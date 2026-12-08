"""Backup (SQLite online backup + private uploads in a checksummed ZIP) and validated restore with rollback."""
import hashlib
import json
import os
import re
import shutil
import sqlite3
import stat
import tempfile
import zipfile
from pathlib import Path

from ..db import SCHEMA_VERSION, connect
from ..util import now_iso, utcnow

FORMAT = "ichemc-demo-backup"
MAX_FILES, MAX_TOTAL, MAX_ONE = 2000, 512 * 1024 * 1024, 100 * 1024 * 1024
NAME_OK = re.compile(r"^uploads/[A-Za-z0-9][A-Za-z0-9._-]{0,100}$")
REQUIRED_TABLES = {"users", "events", "registrations", "submissions", "articles", "audit_events", "files", "schema_version"}


class BackupError(Exception):
    pass


def _sha(path_or_bytes):
    h = hashlib.sha256()
    if isinstance(path_or_bytes, (bytes, bytearray)):
        h.update(path_or_bytes)
    else:
        with open(path_or_bytes, "rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
    return h.hexdigest()


def create_backup(app, label="manual"):
    """Returns (filename, sha256 of zip). Secret key, logs, MFA secrets and reset tokens are never included."""
    inst, bdir, upl = Path(app.config["INSTANCE_DIR"]), Path(app.config["BACKUP_DIR"]), Path(app.config["UPLOAD_DIR"])
    stamp = utcnow().strftime("%Y%m%d-%H%M%S")
    name = f"ichemc-{label}-{stamp}.zip"
    n = 1
    while (bdir / name).exists():
        n += 1
        name = f"ichemc-{label}-{stamp}-{n}.zip"
    with tempfile.TemporaryDirectory(dir=inst) as tmp:
        snap = Path(tmp) / "demo.sqlite"
        src, dst = connect(app.config["DATABASE"]), sqlite3.connect(snap)
        src.backup(dst)  # online backup API, safe while the DB is open
        src.close()
        dst.execute("PRAGMA secure_delete = ON")
        dst.execute("UPDATE users SET mfa_secret = NULL, mfa_enabled = 0")
        dst.execute("DELETE FROM password_resets")
        dst.execute("DELETE FROM auth_attempts")
        dst.commit()
        dst.execute("VACUUM")  # rewrite pages so redacted secrets do not linger as free-space remnants
        dst.close()
        files = {"demo.sqlite": snap}
        for p in sorted(upl.iterdir()):
            if p.is_file() and not p.is_symlink() and NAME_OK.match("uploads/" + p.name):
                files["uploads/" + p.name] = p
        manifest = {"format": FORMAT, "schema_version": SCHEMA_VERSION, "app_version": app.config["APP_VERSION"], "created_at": now_iso(),
                    "files": {k: {"sha256": _sha(v), "size": v.stat().st_size} for k, v in files.items()}}
        out = Path(tmp) / "out.zip"
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("manifest.json", json.dumps(manifest, indent=1))
            for k, v in files.items():
                z.write(v, k)
        checksum = _sha(out)
        shutil.move(str(out), bdir / name)
    return name, checksum


def _stage(app, zip_path, stage):
    """Validate an archive and extract it into `stage`. Raises BackupError."""
    try:
        z = zipfile.ZipFile(zip_path)
    except (zipfile.BadZipFile, OSError):
        raise BackupError("Not a valid ZIP archive.")
    with z:
        infos = z.infolist()
        if len(infos) > MAX_FILES:
            raise BackupError("Archive has too many entries.")
        names = set()
        for i in infos:
            n = i.filename
            if n != "manifest.json" and n != "demo.sqlite" and not NAME_OK.match(n):
                raise BackupError(f"Unexpected path in archive: {n[:60]!r}")
            if stat.S_ISLNK(i.external_attr >> 16) or n in names:
                raise BackupError("Symlinks and duplicate entries are not allowed.")
            if i.file_size > MAX_ONE:
                raise BackupError("An archive member is too large.")
            names.add(n)
        if sum(i.file_size for i in infos) > MAX_TOTAL:
            raise BackupError("Archive expands beyond the size limit.")
        if "manifest.json" not in names or "demo.sqlite" not in names:
            raise BackupError("Archive is missing manifest.json or demo.sqlite.")
        try:
            man = json.loads(z.read("manifest.json"))
        except ValueError:
            raise BackupError("manifest.json is corrupt.")
        if man.get("format") != FORMAT or man.get("schema_version") != SCHEMA_VERSION:
            raise BackupError("Unsupported backup format or schema version.")
        listed = man.get("files", {})
        if set(listed) != names - {"manifest.json"}:
            raise BackupError("Manifest does not match the archive contents.")
        total = 0
        for n in listed:
            dest = (stage / n).resolve()
            if stage.resolve() not in dest.parents:
                raise BackupError("Path traversal rejected.")
            dest.parent.mkdir(parents=True, exist_ok=True)
            h, size = hashlib.sha256(), 0
            with z.open(n) as src, open(dest, "wb") as out:
                for chunk in iter(lambda: src.read(1 << 20), b""):
                    size += len(chunk)
                    total += len(chunk)
                    if size > MAX_ONE or total > MAX_TOTAL:
                        raise BackupError("Archive expands beyond the size limit.")
                    h.update(chunk)
                    out.write(chunk)
            if h.hexdigest() != listed[n].get("sha256"):
                raise BackupError(f"Checksum mismatch for {n}.")
    c = None
    try:
        c = sqlite3.connect(f"file:{stage / 'demo.sqlite'}?mode=ro", uri=True)
        ok = c.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        fk = c.execute("PRAGMA foreign_key_check").fetchall()
        tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        ver = c.execute("SELECT MAX(version) FROM schema_version").fetchone()[0] if "schema_version" in tables else None
    except sqlite3.DatabaseError:
        raise BackupError("The database inside the archive is corrupt.")
    finally:
        if c is not None:
            c.close()  # must close before the staging dir is removed (Windows file locks)
    if not ok or fk or not REQUIRED_TABLES <= tables or ver != SCHEMA_VERSION:
        raise BackupError("The database inside the archive failed integrity checks.")
    (stage / "uploads").mkdir(exist_ok=True)


def restore(app, zip_path):
    """Validate, snapshot, swap, verify, roll back on failure. Caller must have closed its DB handle."""
    inst = Path(app.config["INSTANCE_DIR"])
    db_path, upl = Path(app.config["DATABASE"]), Path(app.config["UPLOAD_DIR"])
    stage = Path(tempfile.mkdtemp(dir=inst, prefix="restore-"))
    old_db, old_upl = db_path.with_suffix(".rollback"), upl.with_name("uploads.rollback")
    try:
        _stage(app, zip_path, stage)
        snap, _ = create_backup(app, "pre-restore")
        app.config["MAINTENANCE"] = True
        swapped_db = swapped_upl = False
        try:
            for p in (old_db, ):
                p.unlink(missing_ok=True)
            shutil.rmtree(old_upl, ignore_errors=True)
            os.replace(db_path, old_db); swapped_db = True
            shutil.copy2(stage / "demo.sqlite", db_path)
            os.replace(upl, old_upl); swapped_upl = True
            shutil.move(str(stage / "uploads"), str(upl))
            c = connect(db_path)
            try:
                c.execute("SELECT COUNT(*) FROM users").fetchone()
                if c.execute("PRAGMA foreign_key_check").fetchall():
                    raise BackupError("Restored database failed verification.")
                c.execute("DELETE FROM password_resets")  # revoke reset links
                c.execute("UPDATE users SET mfa_secret = NULL, mfa_enabled = 0")  # force MFA re-enrolment
                c.commit()
            finally:
                c.close()
        except Exception:
            if swapped_upl:
                shutil.rmtree(upl, ignore_errors=True)
                os.replace(old_upl, upl)
            if swapped_db:
                os.replace(old_db, db_path)
            raise
        else:
            old_db.unlink(missing_ok=True)
            shutil.rmtree(old_upl, ignore_errors=True)
        return snap
    finally:
        app.config["MAINTENANCE"] = False
        shutil.rmtree(stage, ignore_errors=True)
