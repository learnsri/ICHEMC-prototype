"""Private file storage: validated uploads, opaque names, permission-checked reads."""
import hashlib
import io
import uuid
from pathlib import Path

from flask import abort, current_app
from PIL import Image
from werkzeug.utils import secure_filename

from ..db import ex, q1
from ..util import now_iso

MAX_BYTES = 10 * 1024 * 1024
MIME = {"pdf": "application/pdf", "png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg"}
ACTIVE_PDF_MARKERS = (b"/JavaScript", b"/JS ", b"/JS(", b"/Launch", b"/EmbeddedFile")


class UploadError(ValueError):
    pass


def _validate(data, ext):
    if not data:
        raise UploadError("The file is empty.")
    if len(data) > MAX_BYTES:
        raise UploadError("The file is larger than 10 MiB.")
    if ext == "pdf":
        if not data.startswith(b"%PDF-") or b"%%EOF" not in data[-2048:]:
            raise UploadError("The file is not a valid PDF.")
        if any(m in data for m in ACTIVE_PDF_MARKERS):
            raise UploadError("PDFs with scripts or embedded files are not accepted.")
    else:
        sig = {"png": b"\x89PNG\r\n\x1a\n", "jpg": b"\xff\xd8\xff", "jpeg": b"\xff\xd8\xff"}[ext]
        if not data.startswith(sig):
            raise UploadError("The file content does not match its extension.")
        try:
            with Image.open(io.BytesIO(data)) as im:
                im.verify()
        except Exception:
            raise UploadError("The image could not be decoded.")


def save_bytes(data, original_name, purpose, owner_id, kinds=("pdf",)):
    name = secure_filename(original_name or "") or "upload"
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    if ext not in kinds:
        raise UploadError("Allowed file types: " + ", ".join(k.upper() for k in kinds) + ".")
    _validate(data, ext)
    storage = f"{uuid.uuid4().hex}.{ext}"
    with open(Path(current_app.config["UPLOAD_DIR"]) / storage, "xb") as fh:
        fh.write(data)
    cur = ex("INSERT INTO files (storage_name, original_name, mime, byte_size, sha256, owner_id, purpose, created_at) VALUES (?,?,?,?,?,?,?,?)",
             (storage, name[:120], MIME[ext], len(data), hashlib.sha256(data).hexdigest(), owner_id, purpose, now_iso()))
    return cur.lastrowid


def save_upload(fs, purpose, owner_id, kinds=("pdf",)):
    data = fs.read(MAX_BYTES + 1)
    return save_bytes(data, fs.filename, purpose, owner_id, kinds)


def disk_path(row):
    base = Path(current_app.config["UPLOAD_DIR"]).resolve()
    p = (base / row["storage_name"]).resolve()
    if p.parent != base or not p.is_file():
        abort(404)
    return p


def can_read(user, roles, f):
    """Object-level permission for a files row."""
    fid = f["id"]
    if q1("""SELECT 1 FROM articles a LEFT JOIN issues i ON i.id = a.issue_id LEFT JOIN journals j ON j.id = i.journal_id
             WHERE a.approved_file_id = ? AND a.state = 'published' AND (a.event_id IS NOT NULL OR (i.state = 'published' AND j.published = 1))""", (fid,)):
        return True
    if q1("SELECT 1 FROM guidelines WHERE file_id = ? AND published = 1", (fid,)):
        return True
    if not user:
        return False
    if f["owner_id"] == user["id"] or roles & {"editor", "admin"}:
        return True
    sub = q1("""SELECT s.id, s.owner_id, mv.id AS vid FROM manuscript_versions mv JOIN submissions s ON s.id = mv.submission_id WHERE mv.file_id = ?
                UNION SELECT s.id, s.owner_id, sf.version_id FROM supporting_files sf JOIN submissions s ON s.id = sf.submission_id WHERE sf.file_id = ?""", (fid, fid))
    if not sub:
        return False
    if sub["owner_id"] == user["id"]:
        return True
    return bool(q1("SELECT 1 FROM review_assignments WHERE version_id = ? AND reviewer_id = ? AND state = 'accepted'", (sub["vid"], user["id"])))
