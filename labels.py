"""Printable labels (backlog B-026): a 40 x 30 mm black-and-white PNG per
block (batch), grain jar, LC jar or slant, for a die-cut label printed from
the label maker's phone app. Nothing is sent to a printer from here.

GET /label/<kind>/<id>.png   kind: batch, grain-jar, lc-jar, slant
    optional ?dpi=300 (default DPI, 203, a common thermal-printer resolution)

The label shows the code (large, bold), the species (shrunk and wrapped to
fit), the date the object was made, and a QR code linking to its page:

    kind       code                 date                         page
    batch      batches.label        inoculation_date             /batch/<id>
    grain-jar  GJ-<id, 3 digits>    inoculation_date             /grain-jars/<id>/edit
    lc-jar     LCJ-<id, 3 digits>   prepared_date                /lc-jars/<id>/edit
    slant      slants.label         made_date                    /slants/<id>

grain_jars and lc_jars have no label column, so their code is derived from
the id (not stored). When the date column is empty, the date part of
created_at is used instead.

QR base URL (label_base_url): MUSHROOM_LABEL_BASE_URL when set (for example
http://<the PC's LAN address>:5000); otherwise the address the page was
opened with, except that localhost / 127.x is replaced by the PC's LAN
address (found with a UDP socket connect, which sends no packets) so a phone
can open it. The QR is drawn by qr_encode (pure Python, level M).

The DB is opened read-only.
"""
import ipaddress
import os
import re
import socket
import sqlite3
from io import BytesIO
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from flask import Blueprint, abort, request, send_file

import mushroom_tracker as _mt
import qr_encode

bp = Blueprint("labels", __name__)

LABEL_MM = (40, 30)            # width x height of the die-cut label
DPI = 203                      # default output resolution
ALLOWED_DPI = (203, 300)
QR_MAX_MM = 22                 # QR plus its quiet zone fits in this square
QR_QUIET_MODULES = 4
MARGIN_MM = 1.2                # white edge around the text
FONT_DIR = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
FONT_REGULAR = ("arial.ttf", "DejaVuSans.ttf")
FONT_BOLD = ("arialbd.ttf", "DejaVuSans-Bold.ttf")
BASE_URL_ENV = "MUSHROOM_LABEL_BASE_URL"


def mm_to_px(mm, dpi=DPI):
    return int(round(mm * dpi / 25.4))


# ── Data ──────────────────────────────────────────────────────────────────────

def _derived(prefix):
    return lambda row: f"{prefix}-{row['id']:03d}"


KINDS = {
    "batch": {"table": "batches", "code": lambda r: r["label"],
              "date": "inoculation_date", "path": "/batch/{id}"},
    "grain-jar": {"table": "grain_jars", "code": _derived("GJ"),
                  "date": "inoculation_date", "path": "/grain-jars/{id}/edit"},
    "lc-jar": {"table": "lc_jars", "code": _derived("LCJ"),
               "date": "prepared_date", "path": "/lc-jars/{id}/edit"},
    "slant": {"table": "slants", "code": lambda r: r["label"],
              "date": "made_date", "path": "/slants/{id}"},
}


def label_data(conn, kind, obj_id):
    """{'code', 'species', 'date', 'path'} for one object, or None."""
    spec = KINDS.get(kind)
    if spec is None:
        return None
    conn.row_factory = sqlite3.Row
    row = conn.execute(f"SELECT * FROM {spec['table']} WHERE id=?", (obj_id,)).fetchone()
    if row is None:
        return None
    day = (row[spec["date"]] or row["created_at"] or "")[:10]
    return {"code": (spec["code"](row) or "").strip() or f"#{obj_id}",
            "species": (row["species"] or "").strip() or "Species not set",
            "date": day,
            "path": spec["path"].format(id=obj_id)}


# ── QR base URL ───────────────────────────────────────────────────────────────

def lan_ip():
    """This PC's LAN IPv4 address, or None. connect() on a UDP socket only
    picks the outgoing interface; no packet is sent."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        ip = s.getsockname()[0]
    except OSError:
        return None
    finally:
        s.close()
    return None if ip.startswith("127.") or ip == "0.0.0.0" else ip


def _is_loopback(host):
    if host in ("localhost",) or host.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def label_base_url(env_value, host_url, find_lan_ip=lan_ip):
    """Base URL (no trailing slash) for the label QR codes; see the module docstring."""
    env_value = (env_value or "").strip()
    if re.match(r"^https?://[^/\s]+", env_value):
        return env_value.rstrip("/")
    parts = urlsplit(host_url)
    host = parts.hostname or ""
    if _is_loopback(host):
        ip = find_lan_ip()
        if ip:
            netloc = ip + (f":{parts.port}" if parts.port else "")
            parts = parts._replace(netloc=netloc)
    return urlunsplit((parts.scheme, parts.netloc, "", "", "")).rstrip("/")


# ── Rendering ─────────────────────────────────────────────────────────────────

def _font_loader(names):
    """size -> font: the first TrueType font found, else Pillow's own font."""
    from PIL import ImageFont
    for name in names:
        for path in (FONT_DIR / name, Path(name)):
            try:
                ImageFont.truetype(str(path), 10)
                return lambda size, p=str(path): ImageFont.truetype(p, size)
            except OSError:
                continue
    # Fallback: Pillow's bundled font (scalable from Pillow 10.1).
    return lambda size: ImageFont.load_default(size)


def _text_w(draw, text, font):
    left, _, right, _ = draw.textbbox((0, 0), text, font=font)
    return right - left


def _line_h(font):
    ascent, descent = font.getmetrics()
    return ascent + descent


def _wrap(draw, text, font, width):
    """Greedy word wrap; None if a single word is wider than width."""
    lines, cur = [], ""
    for word in text.split():
        trial = f"{cur} {word}".strip()
        if _text_w(draw, trial, font) <= width:
            cur = trial
        elif cur and _text_w(draw, word, font) <= width:
            lines.append(cur)
            cur = word
        else:
            return None
    if cur:
        lines.append(cur)
    return lines


def fit_code(draw, text, load, width, max_size, min_size=10):
    for size in range(max_size, min_size - 1, -1):
        font = load(size)
        if _text_w(draw, text, font) <= width:
            return font
    return load(min_size)


def fit_species(draw, text, load, width, height, max_size, min_size=9, max_lines=3):
    """(font, lines) for the largest size where text wraps into the box."""
    for size in range(max_size, min_size - 1, -1):
        font = load(size)
        lines = _wrap(draw, text, font, width)
        if lines and len(lines) <= max_lines and len(lines) * _line_h(font) <= height:
            return font, lines
    font = load(min_size)
    lines = _wrap(draw, text, font, width) or [text]
    while len(lines) > 1 and len(lines) * _line_h(font) > height:
        lines = lines[:-1]
    return font, lines


def qr_image(url, max_px):
    """1-bit QR image with its quiet zone, integer pixels per module."""
    from PIL import Image
    matrix = qr_encode.encode(url)
    n = len(matrix) + 2 * QR_QUIET_MODULES
    scale = max(1, max_px // n)
    img = Image.new("1", (n * scale, n * scale), 1)
    px = img.load()
    q = QR_QUIET_MODULES
    for r, row in enumerate(matrix):
        for c, dark in enumerate(row):
            if dark:
                for y in range((r + q) * scale, (r + q + 1) * scale):
                    for x in range((c + q) * scale, (c + q + 1) * scale):
                        px[x, y] = 0
    return img


def render_label(code, species, day, url, dpi=DPI):
    """The label as a PIL image in mode '1' (pure black and white)."""
    from PIL import Image, ImageDraw
    w, h = mm_to_px(LABEL_MM[0], dpi), mm_to_px(LABEL_MM[1], dpi)
    img = Image.new("1", (w, h), 1)
    draw = ImageDraw.Draw(img)
    draw.fontmode = "1"                                 # no antialiasing on a 1-bit image
    bold, regular = _font_loader(FONT_BOLD), _font_loader(FONT_REGULAR)

    qr = qr_image(url, mm_to_px(QR_MAX_MM, dpi))
    img.paste(qr, (w - qr.width, (h - qr.height) // 2))

    m = mm_to_px(MARGIN_MM, dpi)
    text_w = w - qr.width - m                           # the QR quiet zone is the gap
    y = m
    code_font = fit_code(draw, code, bold, text_w, max_size=mm_to_px(6.5, dpi))
    draw.text((m, y), code, font=code_font, fill=0)
    y += _line_h(code_font) + mm_to_px(0.6, dpi)

    date_font = fit_code(draw, day or "0", regular, text_w, max_size=mm_to_px(3.0, dpi))
    date_y = h - m - _line_h(date_font)
    sp_font, lines = fit_species(draw, species, regular, text_w, date_y - y - mm_to_px(0.5, dpi),
                                 max_size=mm_to_px(3.6, dpi))
    for line in lines:
        draw.text((m, y), line, font=sp_font, fill=0)
        y += _line_h(sp_font)
    if day:
        draw.text((m, date_y), day, font=date_font, fill=0)
    return img


def png_bytes(img, dpi=DPI):
    buf = BytesIO()
    img.save(buf, format="PNG", dpi=(dpi, dpi))
    return buf.getvalue()


# ── Route ─────────────────────────────────────────────────────────────────────

def _connect_ro():
    uri = f"file:{Path(_mt.DB_PATH).resolve().as_posix()}?mode=ro"
    return sqlite3.connect(uri, uri=True, timeout=10)


@bp.route("/label/<kind>/<int:obj_id>.png")
def label_png(kind, obj_id):
    if kind not in KINDS:
        abort(404)
    try:
        dpi = int(request.args.get("dpi", DPI))
    except ValueError:
        dpi = DPI
    if dpi not in ALLOWED_DPI:
        dpi = DPI
    try:
        conn = _connect_ro()
    except sqlite3.OperationalError:
        abort(404)
    try:
        data = label_data(conn, kind, obj_id)
    finally:
        conn.close()
    if data is None:
        abort(404)
    try:
        import PIL  # noqa: F401
    except ImportError:
        return "Labels need Pillow: pip install pillow", 503
    url = label_base_url(os.environ.get(BASE_URL_ENV), request.host_url, lan_ip) + data["path"]
    img = render_label(data["code"], data["species"], data["date"], url, dpi)
    name = re.sub(r"[^A-Za-z0-9_-]+", "_", data["code"]).strip("_") or f"{kind}-{obj_id}"
    resp = send_file(BytesIO(png_bytes(img, dpi)), mimetype="image/png",
                     download_name=f"{name}.png", as_attachment=False)
    resp.headers["Cache-Control"] = "no-cache"
    return resp
