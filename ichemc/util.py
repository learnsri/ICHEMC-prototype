"""Small shared helpers: time, money, text, CSV safety."""
import re
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation

from markupsafe import Markup, escape

LK = timezone(timedelta(hours=5, minutes=30))  # Sri Lanka has no DST
ISO = "%Y-%m-%dT%H:%M:%SZ"


def utcnow():
    return datetime.now(timezone.utc).replace(microsecond=0)


def iso(dt):
    return dt.astimezone(timezone.utc).strftime(ISO)


def now_iso():
    return iso(utcnow())


def parse_iso(s):
    return datetime.strptime(s, ISO).replace(tzinfo=timezone.utc) if s else None


def fmt_dt(s, with_tz=True):
    if not s:
        return "—"
    d = parse_iso(s).astimezone(LK)
    out = d.strftime("%d %b %Y, %H:%M")
    return out + (" (Sri Lanka time)" if with_tz else "")


def fmt_date(s):
    return parse_iso(s).astimezone(LK).strftime("%d %b %Y") if s else "—"


def local_input_to_utc(s):
    """datetime-local value (Sri Lanka time) -> UTC ISO; ValueError if invalid."""
    d = datetime.strptime(s.strip(), "%Y-%m-%dT%H:%M").replace(tzinfo=LK)
    return iso(d)


def utc_to_input(s):
    return parse_iso(s).astimezone(LK).strftime("%Y-%m-%dT%H:%M") if s else ""


def money(minor, cur="LKR"):
    minor = int(minor or 0)
    sign = "-" if minor < 0 else ""
    minor = abs(minor)
    return f"{sign}{cur} {minor // 100:,}.{minor % 100:02d}"


def parse_money(s):
    """'1,500.50' -> 150050 minor units, no floats. ValueError if bad."""
    try:
        d = Decimal(s.replace(",", "").strip())
    except (InvalidOperation, AttributeError):
        raise ValueError("Enter an amount such as 1500.00")
    if d < 0 or d.as_tuple().exponent < -2:
        raise ValueError("Amount must be non-negative with at most 2 decimals")
    return int(d * 100)


def paragraphs(text):
    parts = [p.strip() for p in re.split(r"\n\s*\n", text or "") if p.strip()]
    return Markup("".join(f"<p>{escape(p).replace(chr(10), Markup('<br>'))}</p>" for p in parts))


def slugify(s):
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")[:80] or "item"


def safe_next(url, default="/dashboard"):
    if url and url.startswith("/") and not url.startswith("//") and "\\" not in url and "\n" not in url:
        return url
    return default


def csv_cell(v):
    """Neutralise spreadsheet formulas in user-controlled text."""
    if v is None:
        return ""
    if isinstance(v, str):
        if v[:1] in ("=", "+", "-", "@", "\t", "\r", "\n"):
            return "'" + v
        return v.replace("\n", " ").replace("\r", " ")
    return v
