"""Grow-room kiosk API (B-032, A-0058): /api/kiosk/*.

Thin client: the kiosk (ESP32 CYD) renders what these endpoints return and
sends events. Business rules live in lifecycle.py and quick_entry.py.

Contract: OPS/lab/data-contract.md section 4. Summary:
- Auth: "Authorization: Bearer <token>". Tokens come from the env var
  MUSHROOM_DEVICE_TOKENS ("device_id=token,..."; Windows user registry
  fallback, like GOVEE_API_KEY), never from source or the DB. Only device ids
  starting with "kiosk" may use these endpoints (sensor tokens can't log harvests).
- Always the production DB (no session cookie), like the device ingest plan.
- Compact JSON, ASCII only (the kiosk's fonts), every response has "v": 1.
- Errors: {"v":1,"error":{"code":..., "message": <=80 chars}}.
- Events carry a client UUID; entry_log.form_token = "kiosk:<uuid>" (UNIQUE)
  dedupes replays with no schema change. Undo token: "kiosk-undo:<uuid>".
"""
import hashlib
import hmac
import json
import logging
import os
import re
import sqlite3
import threading
import time
import unicodedata
import uuid as uuidlib
from collections import defaultdict, deque
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from flask import Blueprint, Response, request, send_file
from werkzeug.exceptions import HTTPException

import lifecycle
import mushroom_tracker as _mt
import quick_entry
from quick_entry import AlreadySaved, EntryError

log = logging.getLogger(__name__)
bp = Blueprint("kiosk", __name__, url_prefix="/api/kiosk")

API_VERSION = 1
MAX_BODY = 16 * 1024
MAX_EVENTS = 50
MAX_BATCHES = 40
MAX_DUE = 8
SUMMARY_CHARS = 600
TEXT_CHARS = 60
RATE_PER_MIN = 120
FUTURE_SKEW = timedelta(minutes=5)
MAX_AGE = timedelta(days=30)
BUSY_MS = 10000              # wait this long for the web app's write lock
UNDO_WINDOW_S = 120          # server side; the kiosk shows Undo for 10 s
REPLAY_AFTER = timedelta(minutes=10)   # older events came from the offline queue
FW_SETTLE_S = 30             # a firmware file must be unchanged this long to be offered
MAX_CHAMBER_OPTIONS = 8
FW_NAME_RE = re.compile(r"kiosk-([0-9]+)\.([0-9]+)\.([0-9]+)\.bin")
VERSION_RE = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+")
ACTION_RE = re.compile(r"[a-z_]+(:[a-z_]+)?")


# ── Responses ─────────────────────────────────────────────────────────────────

def _json(obj, status=200):
    body = json.dumps({"v": API_VERSION, **obj}, separators=(",", ":"), ensure_ascii=True)
    return Response(body, status=status, mimetype="application/json")


def _err(status, code, message):
    return _json({"error": {"code": code, "message": ascii_text(message, 80)}}, status)


_SUBS = {"\u2013": "-", "\u2014": "-", "\u2018": "'", "\u2019": "'", "\u201c": '"',
         "\u201d": '"', "\u2026": "...", "\u00b0": "", "\u2192": "->", "\u00d7": "x"}


def ascii_text(text, limit=None):
    """Plain ASCII for the kiosk font, cut to limit chars (sentence, else word)."""
    if text is None:
        return ""
    s = "".join(_SUBS.get(ch, ch) for ch in str(text))
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode("ascii")
    s = " ".join(s.split())
    if limit is None or len(s) <= limit:
        return s
    cut = s[:limit]
    end = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "))
    if end >= limit // 2:
        return cut[:end + 1]
    space = cut.rfind(" ", 0, limit - 3)
    return (cut[:space] if space > 0 else cut[:limit - 3]).rstrip(",;:") + "..."


@bp.errorhandler(Exception)
def _unexpected(exc):
    """Every kiosk error is JSON, never Flask's HTML page."""
    if isinstance(exc, HTTPException):
        return _err(exc.code or 500, "http_error", exc.description or exc.name)
    if isinstance(exc, sqlite3.OperationalError):
        log.warning("kiosk: database busy: %s", exc)
        return _err(503, "busy", "Tracker database is busy; try again.")
    log.exception("kiosk: unexpected error")
    return _err(500, "server_error", "Server error; try again later.")


# ── Auth and rate limit ───────────────────────────────────────────────────────

def _token_setting():
    value = os.environ.get("MUSHROOM_DEVICE_TOKENS")
    if value:
        return value
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as reg:
            return winreg.QueryValueEx(reg, "MUSHROOM_DEVICE_TOKENS")[0]
    except Exception:
        return ""


def device_tokens():
    """{device_id: token} from MUSHROOM_DEVICE_TOKENS; bad entries ignored."""
    out = {}
    for part in (_token_setting() or "").split(","):
        dev, sep, tok = part.strip().partition("=")
        if sep and dev.strip() and len(tok.strip()) >= 16:
            out[dev.strip()] = tok.strip()
    return out


_rate_lock = threading.Lock()
_rate = defaultdict(deque)


def _rate_ok(device):
    now = time.monotonic()
    with _rate_lock:
        q = _rate[device]
        while q and now - q[0] > 60:
            q.popleft()
        if len(q) >= RATE_PER_MIN:
            return False
        q.append(now)
        return True


@bp.before_request
def _auth():
    header = request.headers.get("Authorization", "")
    if not header.startswith("Bearer "):
        return _err(401, "unauthorized", "Missing token.")
    given = header[7:].strip().encode()
    device = None
    for dev, tok in device_tokens().items():
        if hmac.compare_digest(given, tok.encode()):
            device = dev
    if device is None:
        return _err(401, "unauthorized", "Bad token.")
    if not device.startswith("kiosk"):
        return _err(403, "forbidden", "This device may not use the kiosk API.")
    if not _rate_ok(device):
        return _err(429, "rate_limited", "Too many requests; slow down.")
    request.kiosk_device = device
    return None


# ── DB ────────────────────────────────────────────────────────────────────────

# Set by mushroom_app.configure_kiosk() right after the blueprint is registered:
# the production DB path and two app helpers, passed in so this module never
# imports mushroom_app (which may be running as __main__).
_hooks = {"prod_db": None, "harvest_forecast": None, "timeline": None}


def configure(prod_db, harvest_forecast=None, timeline=None):
    """prod_db() -> Path; harvest_forecast(conn) -> list; timeline(species, conn) -> dict."""
    _hooks.update(prod_db=prod_db, harvest_forecast=harvest_forecast, timeline=timeline)


def db_path():
    """Always production (device rule), never the session's sandbox choice."""
    if _hooks["prod_db"] is None:
        raise RuntimeError("kiosk_api.configure() was not called")
    return Path(_hooks["prod_db"]())


def _connect():
    conn = sqlite3.connect(str(db_path()), timeout=BUSY_MS / 1000, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute(f"PRAGMA busy_timeout={int(BUSY_MS)}")
    return conn


_OPEN_SQL = ",".join("?" * len(lifecycle.OPEN_STATES))
_BATCH_SQL = f"""
    SELECT b.*, c.name AS loc_name,
           (SELECT MAX(harvest_date) FROM flushes f WHERE f.batch_id = b.id) AS last_harvest
    FROM batches b
    LEFT JOIN chambers c ON c.id = {_mt.location_chamber_sql('b')}
"""


def _days_since(day_str, today):
    try:
        return (today - date.fromisoformat(str(day_str)[:10])).days
    except (TypeError, ValueError):
        return None


def state_since(b):
    """Date the block entered its current state, from the stage date columns."""
    s = b["status"]
    if s == "colonizing":
        return b["colonization_start_date"] or b["inoculation_date"]
    if s == "colonized":
        return b["colonization_end_date"] or b["fruiting_start_date"]
    if s == "pinning":
        return b["pinning_started_at"]
    if s == "fruiting":
        return b["fruiting_start_date"] or b["pinning_started_at"]
    if s == "resting":
        return b["last_harvest"]
    return b["block_end_date"] or b["abort_date"]


def _batch_summary(b, today):
    return {"id": b["id"], "label": ascii_text(b["label"], 16),
            "species": ascii_text(b["species"], 24), "state": b["status"],
            "state_label": lifecycle.STATE_LABELS.get(b["status"], b["status"]),
            "days": _days_since(state_since(b), today),
            "loc": ascii_text(b["loc_name"], 12)}


# ── Home ──────────────────────────────────────────────────────────────────────

_SEV_RANK = {"critical": 0, "warning": 1, "info": 2}


def _briefing(conn, today):
    row = conn.execute("SELECT briefing_date, raw_json FROM daily_briefings "
                       "ORDER BY briefing_date DESC LIMIT 1").fetchone()
    if not row or row["briefing_date"] < str(today - timedelta(days=1)):
        return None, []
    try:
        data = json.loads(row["raw_json"])
    except (TypeError, ValueError):
        return None, []
    items = [i for i in data.get("attention_required") or [] if isinstance(i, dict)]
    brief = {"date": row["briefing_date"],
             "summary": ascii_text(data.get("summary"), SUMMARY_CHARS),
             "critical": sum(1 for i in items if i.get("severity") == "critical"),
             "attention": len(items)}
    return brief, items


def due_today(conn, today, attention):
    """What needs doing, worst first, one line per block (Paul: good enough for now):
    briefing attention items, open harvest windows, blocks colonizing past their
    species' range."""
    found = {}

    def add(batch_id, label, text, sev):
        if batch_id is None:
            return
        cur = found.get(batch_id)
        if cur is None or _SEV_RANK[sev] < _SEV_RANK[cur["sev"]]:
            found[batch_id] = {"batch_id": batch_id, "label": ascii_text(label, 16),
                               "text": ascii_text(text, TEXT_CHARS), "sev": sev}

    open_rows = {r["id"]: r for r in conn.execute(
        f"{_BATCH_SQL} WHERE b.status IN ({_OPEN_SQL})", lifecycle.OPEN_STATES)}

    for item in attention:
        try:
            bid = int(item.get("batch_id"))
        except (TypeError, ValueError):
            continue
        if bid in open_rows:
            sev = item.get("severity") if item.get("severity") in _SEV_RANK else "info"
            add(bid, open_rows[bid]["label"],
                item.get("suggested_action") or item.get("issue"), sev)

    if _hooks["harvest_forecast"] is not None:
        try:
            for f in _hooks["harvest_forecast"](conn):
                lo = f.get("proj_lo")
                if f.get("status") in ("pinning", "fruiting") and lo and lo <= today:
                    add(f["batch_id"], f["label"], f"Harvest window open ({f['display_range']})",
                        "warning")
        except Exception:
            log.exception("kiosk: harvest forecast failed")
    if _hooks["timeline"] is not None:
        try:
            for b in open_rows.values():
                if b["status"] != "colonizing":
                    continue
                days = _days_since(state_since(b), today)
                hi = _hooks["timeline"](b["species"], conn)["colonization_days"][1]
                if days is not None and days > hi:
                    add(b["id"], b["label"], f"Colonizing {days} d (expected <= {hi})", "info")
        except Exception:
            log.exception("kiosk: colonizing check failed")

    return sorted(found.values(), key=lambda d: (_SEV_RANK[d["sev"]], d["label"]))[:MAX_DUE]


@bp.get("/home")
def home():
    today = date.today()
    conn = _connect()
    try:
        brief, attention = _briefing(conn, today)
        due = due_today(conn, today, attention)
        active = conn.execute(f"SELECT COUNT(*) FROM batches WHERE status IN ({_OPEN_SQL})",
                              lifecycle.OPEN_STATES).fetchone()[0]
    finally:
        conn.close()
    return _json({"server_time": _utc_now().strftime("%Y-%m-%dT%H:%M:%SZ"),
                  "briefing": brief, "due": due, "active_count": active,
                  "quick_actions": lifecycle.care_actions()})


# ── Batches ───────────────────────────────────────────────────────────────────

@bp.get("/batches")
def batches():
    today = date.today()
    conn = _connect()
    try:
        rows = conn.execute(f"{_BATCH_SQL} WHERE b.status IN ({_OPEN_SQL}) ORDER BY b.label",
                            lifecycle.OPEN_STATES).fetchall()
    finally:
        conn.close()
    return _json({"batches": [_batch_summary(b, today) for b in rows[:MAX_BATCHES]],
                  "more": max(0, len(rows) - MAX_BATCHES)})


@bp.get("/batches/<int:batch_id>")
def batch_detail(batch_id):
    today = date.today()
    conn = _connect()
    try:
        b = conn.execute(f"{_BATCH_SQL} WHERE b.id=?", (batch_id,)).fetchone()
        if b is None:
            return _err(404, "not_found", "No such block.")
        note = conn.execute("SELECT body FROM batch_notes WHERE batch_id=? "
                            "ORDER BY id DESC LIMIT 1", (batch_id,)).fetchone()
        chambers = ([{"id": ch["id"], "name": ascii_text(ch["name"], 16)}
                     for ch in _mt.fruiting_chambers(conn)][:MAX_CHAMBER_OPTIONS]
                    if b["status"] == "colonizing" else ())
    finally:
        conn.close()
    open_ = b["status"] in lifecycle.OPEN_STATES
    return _json({**_batch_summary(b, today),
                  "flushes": b["total_flushes"] or 0,
                  "yield_g": round(b["total_yield_g"] or 0),
                  "last_note": ascii_text(note["body"], 80) if note else "",
                  "actions": lifecycle.allowed_actions(b, chambers) if open_ else [],
                  "quick_actions": lifecycle.care_actions() if open_ else []})


# ── Events ────────────────────────────────────────────────────────────────────

def _utc_now():
    return datetime.now(timezone.utc)


class CodedError(EntryError):
    def __init__(self, message, code):
        super().__init__(message)
        self.code = code


def _parse_ts(raw):
    """ts_future: keep the event and retry (a clock problem). ts_too_old: final."""
    if not isinstance(raw, str) or not raw.endswith("Z"):
        raise CodedError("ts must be UTC like 2026-12-21T14:05:00Z.", "invalid_field")
    try:
        ts = datetime.fromisoformat(raw[:-1] + "+00:00")
    except ValueError:
        raise CodedError("ts must be UTC like 2026-12-21T14:05:00Z.", "invalid_field")
    now = _utc_now()
    if ts > now + FUTURE_SKEW:
        raise CodedError("ts is in the future; check the kiosk clock.", "ts_future")
    if ts < now - MAX_AGE:
        raise CodedError("ts is more than 30 days old.", "ts_too_old")
    return ts


def _event_uuid(raw):
    try:
        return str(uuidlib.UUID(str(raw)))
    except (ValueError, TypeError, AttributeError):
        raise EntryError("uuid is missing or not a UUID.")


def _run_event(conn, ev):
    """One event -> result dict. Each event is its own transaction."""
    if not isinstance(ev, dict):
        return {"uuid": None, "status": "rejected",
                "error": {"code": "invalid_field", "message": "Event must be an object."}}
    raw_uuid = ev.get("uuid")
    try:
        uid = _event_uuid(raw_uuid)
    except EntryError as exc:
        return {"uuid": raw_uuid if isinstance(raw_uuid, str) else None, "status": "rejected",
                "error": {"code": "invalid_field", "message": str(exc)}}
    result = {"uuid": uid}
    token = f"kiosk:{uid}"
    try:
        if conn.execute("SELECT 1 FROM entry_log WHERE form_token=?", (token,)).fetchone():
            return {**result, "status": "duplicate", "message": "Already saved."}
        ts = _parse_ts(ev.get("ts"))
        action = ev.get("action")
        if not isinstance(action, str) or not ACTION_RE.fullmatch(action):
            raise EntryError("action is missing or malformed.")
        params = ev.get("params") or {}
        if not isinstance(params, dict):
            raise EntryError("params must be an object.")
        try:
            batch_id = int(ev.get("batch_id"))
        except (TypeError, ValueError):
            raise EntryError("batch_id must be a number.")
        batch = conn.execute("SELECT * FROM batches WHERE id=?", (batch_id,)).fetchone()
        if batch is None:
            return {**result, "status": "rejected",
                    "error": {"code": "not_found", "message": "No such block."}}
        day = ts.astimezone().date().isoformat()     # PC-local date of the tap
        replay = ts < _utc_now() - REPLAY_AFTER
        message, _ = lifecycle.apply(conn, batch, action, params, day, token,
                                     meta={"device_ts": ev.get("ts")}, replay=replay)
        return {**result, "status": "ok", "message": ascii_text(message, 80)}
    except AlreadySaved:
        return {**result, "status": "duplicate", "message": "Already saved."}
    except EntryError as exc:
        code = getattr(exc, "code", "invalid_field")
        status = "retry" if code == "ts_future" else "rejected"
        return {**result, "status": status,
                "error": {"code": code, "message": ascii_text(exc, 80)}}
    except sqlite3.Error as exc:
        # Nothing was written for this event (its transaction rolled back): the
        # kiosk keeps it and sends it again.
        log.warning("kiosk: event %s not saved: %s", uid, exc)
        return {**result, "status": "retry",
                "error": {"code": "busy", "message": "Tracker busy; will retry."}}


@bp.post("/events")
def events():
    if (request.content_length or 0) > MAX_BODY:
        return _err(413, "too_large", f"Body over {MAX_BODY} bytes.")
    body = request.get_data(cache=False)
    if len(body) > MAX_BODY:
        return _err(413, "too_large", f"Body over {MAX_BODY} bytes.")
    try:
        data = json.loads(body)
    except (ValueError, UnicodeDecodeError):
        return _err(400, "bad_json", "Body is not JSON.")
    evs = data.get("events") if isinstance(data, dict) else None
    if not isinstance(evs, list) or not evs:
        return _err(400, "bad_json", "Body needs a non-empty 'events' list.")
    if len(evs) > MAX_EVENTS:
        return _err(413, "too_large", f"At most {MAX_EVENTS} events per post.")
    conn = _connect()
    try:
        results = [_run_event(conn, ev) for ev in evs]
    finally:
        conn.close()
    return _json({"results": results})


@bp.delete("/events/<raw_uuid>")
def undo_event(raw_uuid):
    try:
        uid = _event_uuid(raw_uuid)
    except EntryError:
        return _err(400, "invalid_field", "Not a UUID.")
    conn = _connect()
    try:
        entry = conn.execute("SELECT * FROM entry_log WHERE form_token=?",
                             (f"kiosk:{uid}",)).fetchone()
        if entry is None:
            return _err(404, "not_found", "No kiosk entry with that id.")
        if conn.execute("SELECT 1 FROM entry_log WHERE form_token=?",
                        (f"kiosk-undo:{uid}",)).fetchone():
            return _json({"uuid": uid, "status": "duplicate", "message": "Already undone."})
        try:
            logged = datetime.strptime(entry["logged_at"][:19], "%Y-%m-%d %H:%M:%S")
        except (TypeError, ValueError):
            logged = None
        if logged is None or (datetime.now() - logged).total_seconds() > UNDO_WINDOW_S:
            return _err(409, "undo_expired", "Too late to undo here; fix it on the PC.")
        try:
            message, _ = lifecycle.undo(conn, entry, f"kiosk-undo:{uid}")
        except sqlite3.Error:
            return _err(503, "busy", "Tracker busy; try undo again.")
        except AlreadySaved:
            return _json({"uuid": uid, "status": "duplicate", "message": "Already undone."})
        except EntryError as exc:
            return _err(409, "undo_refused", str(exc))
    finally:
        conn.close()
    return _json({"uuid": uid, "status": "undone", "message": ascii_text(message, 80)})


# ── Firmware (OTA) ────────────────────────────────────────────────────────────

def firmware_dir():
    """MUSHROOM_KIOSK_FIRMWARE_DIR, else $MUSHROOM_OPS_DIR/lab/firmware/kiosk.
    Binaries never go in the repo. Paul copying a kiosk-X.Y.Z.bin here is his
    yes to that update (A-0058)."""
    explicit = os.environ.get("MUSHROOM_KIOSK_FIRMWARE_DIR", "").strip()
    if explicit:
        return Path(explicit)
    ops = os.environ.get("MUSHROOM_OPS_DIR", "").strip()
    return Path(ops) / "lab" / "firmware" / "kiosk" if ops else None


_sha_cache = {}


def _sha256(path):
    st = path.stat()
    key = (str(path), st.st_mtime_ns, st.st_size)
    if key not in _sha_cache:
        h = hashlib.sha256()
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(65536), b""):
                h.update(chunk)
        _sha_cache[key] = h.hexdigest()
    return _sha_cache[key], st.st_size


def latest_firmware():
    d = firmware_dir()
    if d is None or not d.is_dir():
        return None
    best = None
    settled = time.time() - FW_SETTLE_S
    for p in d.iterdir():
        m = FW_NAME_RE.fullmatch(p.name)
        # Skip a file still being copied in: offer it once it has sat unchanged.
        if m and p.is_file() and p.stat().st_mtime <= settled:
            ver = tuple(int(x) for x in m.groups())
            if best is None or ver > best[0]:
                best = (ver, p)
    return best


@bp.get("/firmware")
def firmware():
    current = request.args.get("current", "")
    best = latest_firmware()
    if best is None:
        return _json({"version": None, "update": False})
    ver, path = best
    version = ".".join(map(str, ver))
    if not VERSION_RE.fullmatch(current):
        # Never offer an update to a kiosk that can't say what it runs: it would
        # reflash on every check.
        return _json({"version": version, "update": False,
                      "error": {"code": "invalid_field", "message": "current must be X.Y.Z"}})
    cur = tuple(int(x) for x in current.split("."))
    sha, size = _sha256(path)
    return _json({"version": version, "update": ver > cur,
                  "url": f"/api/kiosk/firmware/{version}.bin", "sha256": sha, "size": size})


@bp.get("/firmware/<version>.bin")
def firmware_bin(version):
    if not VERSION_RE.fullmatch(version):
        return _err(404, "not_found", "No such firmware.")
    d = firmware_dir()
    path = d / f"kiosk-{version}.bin" if d else None
    if path is None or not path.is_file():
        return _err(404, "not_found", "No such firmware.")
    return send_file(path, mimetype="application/octet-stream", max_age=0)
