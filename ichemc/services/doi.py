"""MOCK DOI REGISTRATION: local identifiers only, nothing is deposited and no resolver link is created.
State machine: not_requested -> queued -> registered | failed (failed may be re-queued)."""
from .. import db
from ..util import utcnow
from . import audit


class DoiError(ValueError):
    pass


def local_identifier(article_id):
    return f"DEMO-ARTICLE-{article_id}"


def get(article_id):
    return db.one("SELECT * FROM doi_records WHERE article_id=?", (article_id,))


def preview(article_id):
    return local_identifier(article_id)


def apply(article_id, action):
    now = utcnow()
    rec = get(article_id)
    if action == "queue":
        if rec and rec["state"] not in ("not_requested", "failed"):
            raise DoiError("A mock DOI is already queued or registered.")
        if rec:
            db.execute("UPDATE doi_records SET state='queued', error_text=NULL, updated_at=? WHERE id=?", (now, rec["id"]))
        else:
            db.execute(
                "INSERT INTO doi_records(article_id, local_identifier, state, created_at, updated_at) VALUES (?,?,?,?,?)",
                (article_id, local_identifier(article_id), "queued", now, now),
            )
    elif action in ("register", "fail"):
        if not rec or rec["state"] != "queued":
            raise DoiError("Queue the mock DOI first.")
        if action == "register":
            db.execute("UPDATE doi_records SET state='registered', updated_at=? WHERE id=?", (now, rec["id"]))
        else:
            db.execute(
                "UPDATE doi_records SET state='failed', error_text='Simulated registry failure (mock)', updated_at=? WHERE id=?",
                (now, rec["id"]),
            )
    else:
        raise DoiError("Unknown DOI action.")
    audit.log(f"doi.{action}", "article", article_id, summary="MOCK DOI simulation")
