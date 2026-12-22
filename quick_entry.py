"""Quick entry (backlog B-005): one phone screen for the things logged most
often in the grow room: new block, move to fruiting (B-010), harvest, block
ended.

Every save writes the data rows and one entry_log row in a single BEGIN
IMMEDIATE transaction, so the weekly review sees exactly what each tap wrote.
Each form carries a one-time token (entry_log.form_token, UNIQUE): a double
submit fails the UNIQUE check, rolls back and writes nothing. The token is
HMAC-bound to a random per-session value, so it also guards against CSRF.

How it differs from the existing routes:
- New block mirrors /batch/add with an otherwise empty form (status
  colonizing, inoculation and colonization start = date), and also writes
  batches.wet_weight_g plus a batch note with the wet weight.
  B-010 (Paul's rule: the stage reflects the location): a new block goes to
  the incubation room, so chamber_id is NULL and colonization_chamber_id is
  the active chamber whose chamber_type starts with "incubation" (picked when
  there are several; refused when there is none). colonization_target_temp_f
  comes from the species (B-008). Fruiting targets are set species-first only:
  a species match stores them with targets_source 'species'; otherwise they
  stay NULL (targets_source NULL) until the move, because the tent is not
  known yet and a chamber or default fallback would not be honest.
  B-011: the species is a BLOCK_CODES code or any species_db species
  ("db:" + code shown + ":" + exact common_name); codes for the latter are
  derived and kept unique by species_picker (see its docstring for the rule),
  and a save is refused when the code changed since the page loaded.
- Move to fruiting (B-010) is one transaction: chamber_id = the tent, status
  'colonized', colonization_end_date = fruiting_start_date = the move date,
  fruiting targets re-resolved by resolve_targets(species, tent, species_db)
  (species, else tent, else 72 F / 90 %) with targets_source updated, except
  when targets_source is 'manual': Paul's own targets are kept. Only an
  open 'colonizing' block can move, only into an active non-incubation chamber.
- Harvest differs from /batch/<id>/flush/add: the flush number is always
  total_flushes + 1 (not typed), pinning_date comes from
  batches.pinning_started_at and may be NULL, no quality rating or notes.
  Totals and status='resting' are updated exactly as flush_add does.
- Block ended differs from /batch/<id>/update: only done / contaminated /
  aborted; the note goes to batch_notes (batches.notes is never overwritten);
  no contamination_type is set. Date fields follow batch_update.

B-026: after a new-block save the page shows one Label button per block (the
label PNG from labels.py, opened in a new tab); the entry log links them too.
B-033: after a move to fruiting (which sets colonization_end_date) the page
shows a "Print new label" button for the block (labels.offer_reprint).

Photos are saved only under $MUSHROOM_OPS_DIR/inbox/photos/, never in the
repo. The file name is built from the batch id and a [A-Za-z0-9_-] slug of
the label; the upload is capped at 25 MB while streaming (request limit set
per request in this blueprint, not app-wide).

Before the first start with this code: back up the live DB (sqlite3 backup
API, a closed copy into $MUSHROOM_OPS_DIR/backups/). init_db() then moves it
to schema 3 (entry_log table, batches.wet_weight_g column).

Undo: tools/apply_changeset.py only does row ops (no DDL) and refuses when the
DB and code versions differ, so the order matters:
1. Stop the app (a running init_db() would set version 3 again).
2. Apply a change set, still on this code: upsert _meta
   {key: schema_version, value: "2"} (optionally delete entry_log rows).
3. git revert the B-005 commit and restart.
entry_log and batches.wet_weight_g are left in place: they are additive and
the old code ignores them. Dropping them is a manual DDL step outside
apply_changeset (DROP TABLE entry_log; ALTER TABLE batches DROP COLUMN
wet_weight_g needs SQLite 3.35+; the bundled Python has 3.50).
"""
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import uuid
from datetime import date, datetime
from pathlib import Path

from flask import Blueprint, flash, redirect, render_template, request, session, url_for
from werkzeug.exceptions import RequestEntityTooLarge

import labels as _labels
import mushroom_tracker as _mt
import species_picker
from species_targets import SPECIES_DB_COLUMNS, resolve_targets

bp = Blueprint("quick", __name__)

REPO_ROOT = Path(__file__).resolve().parent

# Confirmed block-code table (B-011: defined in species_picker, the one code resolver).
BLOCK_CODES = species_picker.BLOCK_CODES
CODE_TO_SPECIES = {code: species for code, _, species in BLOCK_CODES}

CLOSED_STATUSES = ("done", "contaminated", "aborted")
MAX_GRAMS = 20000          # per block or per harvest
MAX_COUNT = 24             # blocks in one save
MAX_PHOTO_BYTES = 25 * 1024 * 1024
PHOTO_EXTS = {".jpg", ".jpeg", ".png", ".heic", ".heif", ".webp"}
REQUEST_LIMIT = MAX_PHOTO_BYTES + 1024 * 1024   # photo plus form fields
TOKEN_RE = re.compile(r"^[0-9a-f]{32}\.[0-9a-f]{32}$")


class EntryError(ValueError):
    """Bad input: shown to the user, nothing is written."""


class AlreadySaved(EntryError):
    """The form token was used before: a double submit."""


# ── Form tokens (one-time, session-bound) ─────────────────────────────────────

def _session_key():
    if "quick_csrf" not in session:
        session["quick_csrf"] = secrets.token_hex(16)
    return session["quick_csrf"].encode()


def new_form_token():
    nonce = uuid.uuid4().hex
    sig = hmac.new(_session_key(), nonce.encode(), hashlib.sha256).hexdigest()[:32]
    return f"{nonce}.{sig}"


def check_form_token(token):
    """Raise EntryError unless token is well formed and issued to this session."""
    token = (token or "").strip()
    if not TOKEN_RE.match(token) or "quick_csrf" not in session:
        raise EntryError("This form has expired. Reload the page and try again.")
    nonce, sig = token.split(".")
    good = hmac.new(_session_key(), nonce.encode(), hashlib.sha256).hexdigest()[:32]
    if not hmac.compare_digest(sig, good):
        raise EntryError("This form has expired. Reload the page and try again.")
    return token


def _form_token(form):
    token = (form.get("form_token") or "").strip()
    if not token:
        raise EntryError("Missing form token. Reload the page and try again.")
    return token


# ── DB helpers ────────────────────────────────────────────────────────────────

def _connect():
    """Autocommit connection on the active DB; callers manage transactions."""
    conn = sqlite3.connect(str(_mt.DB_PATH), timeout=10, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


def _connect_ro():
    uri = f"file:{Path(_mt.DB_PATH).resolve().as_posix()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


def _log_entry(conn, action, label, values, row_ids, token, source="quick", meta=None):
    """source is 'quick' for the phone page, 'kiosk' for the grow-room kiosk (B-032).
    B-032: when values has "before", the same batch columns as written are added as
    "after" (read inside the same transaction), so an undo can check that nothing
    else changed them since. meta (e.g. the kiosk's device_ts) is merged into values."""
    if values.get("before") and values.get("batch_id") is not None:
        cols = list(values["before"])
        row = conn.execute(f"SELECT {', '.join(cols)} FROM batches WHERE id=?",
                           (values["batch_id"],)).fetchone()
        values["after"] = {col: row[i] for i, col in enumerate(cols)} if row else None
    if meta:
        values.update(meta)
    cur = conn.execute(
        "INSERT INTO entry_log (action, batch_label, values_json, row_ids_json, source, form_token) "
        "VALUES (?,?,?,?,?,?)",
        (action, label, json.dumps(values, sort_keys=True), json.dumps(row_ids, sort_keys=True),
         source, token))
    return cur.lastrowid


def _run_tx(conn, work):
    """Run work(conn) in one IMMEDIATE transaction; roll back on any error."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        result = work(conn)
        conn.execute("COMMIT")
        return result
    except sqlite3.IntegrityError as exc:
        conn.execute("ROLLBACK")
        if "form_token" in str(exc):
            raise AlreadySaved("Already saved: this form was sent before.") from exc
        raise
    except BaseException:
        conn.execute("ROLLBACK")
        raise


def next_label(conn, code):
    """Next free number for a code prefix, zero-padded to 3 (KO-006)."""
    max_seq = 0
    for (label,) in conn.execute("SELECT label FROM batches WHERE label LIKE ?", (f"{code}-%",)):
        prefix, _, num = label.rpartition("-")
        if prefix.upper() == code and num.isdigit():
            max_seq = max(max_seq, int(num))
    return max_seq


# ── Validation ────────────────────────────────────────────────────────────────

def _grams(raw, what):
    try:
        g = float(str(raw).strip())
    except (TypeError, ValueError):
        raise EntryError(f"{what}: enter a number of grams.")
    if g != g or g <= 0:
        raise EntryError(f"{what} must be more than 0 g.")
    if g > MAX_GRAMS:
        raise EntryError(f"{what} of {g:.0f} g looks wrong (limit {MAX_GRAMS} g).")
    return g


def _date(raw):
    raw = (raw or "").strip()
    if not raw:
        return str(date.today())
    try:
        return datetime.strptime(raw, "%Y-%m-%d").date().isoformat()
    except ValueError:
        raise EntryError("Date must look like 2026-01-31.")


def _open_batch(conn, raw_id):
    try:
        batch_id = int(raw_id)
    except (TypeError, ValueError):
        raise EntryError("Pick a block from the list.")
    batch = conn.execute("SELECT * FROM batches WHERE id=?", (batch_id,)).fetchone()
    if not batch:
        raise EntryError("That block is not in the tracker.")
    if batch["status"] in CLOSED_STATUSES:
        raise EntryError(f"{batch['label']} is already closed ({batch['status']}).")
    return batch


def _still_open(conn, batch_id):
    """Re-read inside the write transaction so a concurrent close is caught."""
    b = conn.execute("SELECT * FROM batches WHERE id=?", (batch_id,)).fetchone()
    if not b or b["status"] in CLOSED_STATUSES:
        raise EntryError("That block was closed or removed just now; nothing saved.")
    return b


def photo_dir():
    """$MUSHROOM_OPS_DIR/inbox/photos, or None when unset or inside the repo."""
    ops = os.environ.get("MUSHROOM_OPS_DIR", "").strip()
    if not ops:
        return None
    ops_path = Path(ops).resolve()
    if ops_path == REPO_ROOT or REPO_ROOT in ops_path.parents:
        return None
    return ops_path / "inbox" / "photos"


def photo_target(target, batch_id, label, ext):
    """Safe file path in target: batch id + [A-Za-z0-9_-] slug of the label."""
    slug = re.sub(r"[^A-Za-z0-9_-]+", "_", label or "").strip("_")[:40] or "block"
    name = f"{date.today().isoformat()}-b{int(batch_id)}-{slug}-{uuid.uuid4().hex[:8]}{ext}"
    path = (target / name).resolve()
    if path.parent != target.resolve():
        raise EntryError("Photo file name was not safe; nothing saved.")
    return path


def save_photo_capped(stream, path, limit=MAX_PHOTO_BYTES, chunk=64 * 1024):
    """Copy stream to a new file, aborting (and deleting it) once over limit."""
    total = 0
    try:
        with open(path, "xb") as out:
            while True:
                buf = stream.read(chunk)
                if not buf:
                    break
                total += len(buf)
                if total > limit:
                    raise EntryError("Photo is over 25 MB.")
                out.write(buf)
    except BaseException:
        if path.exists():
            path.unlink()
        raise
    return total


# ── Writers (each one transaction, one entry_log row) ─────────────────────────

def pick_incubation_chamber(conn, raw_id):
    """The incubation chamber a new block goes to (B-010).

    One active incubation chamber: used silently. Several: raw_id must be one
    of them. None: EntryError telling Paul to add one.
    """
    inc = _mt.incubation_chambers(conn)
    if not inc:
        raise EntryError("No incubation chamber. Add one under Chambers with type "
                         "Incubation (or clear its Retired date), then log the block.")
    if len(inc) == 1:
        return inc[0]
    try:
        wanted = int(raw_id or 0)
    except (TypeError, ValueError):
        wanted = 0
    for ch in inc:
        if ch["id"] == wanted:
            return ch
    raise EntryError("Pick the incubation chamber.")


def _species_choice(picker, raw):
    """B-011: the picked species, refusing unknown values and stale codes."""
    choice, shown = picker.parse(raw)
    if choice is None:
        raise EntryError("Pick a species from the list.")
    if choice["code"] != shown:
        raise EntryError(f"The code for {choice['name']} changed to {choice['code']} since the "
                         "page loaded; check and save again.")
    return choice


def add_blocks(conn, form):
    raw_species = form.get("code")
    _species_choice(species_picker.build(conn, BLOCK_CODES), raw_species)   # B-011
    wet_g = _grams(form.get("wet_weight_g"), "Wet weight")
    try:
        count = int(form.get("count") or 1)
    except ValueError:
        raise EntryError("Count must be a whole number.")
    if not 1 <= count <= MAX_COUNT:
        raise EntryError(f"Count must be 1 to {MAX_COUNT}.")
    incubator = pick_incubation_chamber(conn, form.get("colonization_chamber_id"))  # B-010
    sourcing = form.get("sourcing")
    if sourcing not in ("own", "bought"):
        raise EntryError("Pick own or bought.")
    sourced = 1 if sourcing == "bought" else 0
    day = _date(form.get("date"))
    token = _form_token(form)

    def work(c):
        # B-011: rebuild inside the write lock so the code and its label series
        # are consistent with what is in the DB right now.
        choice = _species_choice(species_picker.build(c, BLOCK_CODES), raw_species)
        code, species = choice["code"], choice["species"]
        t = resolve_targets(species, None, _species_rows(c))
        if t["targets_source"] != "species":
            # B-010: no tent yet, so no chamber/default fallback: set at the move.
            t.update(target_temp_f=None, target_humidity_rh=None, targets_source=None)
        start = next_label(c, code)
        labels, batch_ids, note_ids = [], [], []
        for i in range(1, count + 1):
            label = f"{code}-{start + i:03d}"
            # Same columns as /batch/add with an otherwise empty form; targets per
            # B-008; in the incubator with no fruiting chamber yet (B-010).
            cur = c.execute("""INSERT INTO batches
                (chamber_id, colonization_chamber_id, label, species, target_temp_f, target_humidity_rh,
                 colonization_target_temp_f, targets_source,
                 straw_pct, hardwood_pct, bran_pct, gypsum_pct, coco_pct,
                 inoculation_date, colonization_start_date, sourced_block, status, wet_weight_g)
                VALUES (NULL,?,?,?,?,?,?,?,0,0,0,0,0,?,?,?,'colonizing',?)""",
                (incubator["id"], label, species, t["target_temp_f"], t["target_humidity_rh"],
                 t["colonization_target_temp_f"], t["targets_source"],
                 day, day, sourced, wet_g))
            bid = cur.lastrowid
            # Wet weight also goes in a note so it shows in the block's discussion.
            ncur = c.execute("INSERT INTO batch_notes (batch_id, body) VALUES (?,?)",
                             (bid, f"Wet weight at logging: {wet_g:g} g (quick entry)"))
            labels.append(label); batch_ids.append(bid); note_ids.append(ncur.lastrowid)
        values = {"code": code, "species": species, "species_source": choice["source"],
                  "count": count, "wet_weight_g": wet_g,
                  "chamber_id": None, "colonization_chamber_id": incubator["id"],
                  "sourced_block": sourced, "date": day,
                  "labels": labels, "targets": t}
        label_text = labels[0] if count == 1 else f"{labels[0]}..{labels[-1]}"
        log_id = _log_entry(c, "new_block", label_text, values,
                            {"batches": batch_ids, "batch_notes": note_ids}, token)
        return f"Added {', '.join(labels)} to {incubator['name']}. {targets_text(t)}", log_id

    return _run_tx(conn, work)


def _species_rows(c):
    return c.execute(f"SELECT {', '.join(SPECIES_DB_COLUMNS)} FROM species_db ORDER BY id").fetchall()


def targets_text(t):
    """One line for the confirmation: fruiting targets, their source, colonizing."""
    notes = []
    if t.get("species_match_type") == "word":
        notes.append(f"matched '{t['species_match']}'")
    if t["species_range_too_wide"]:
        notes.append("species range too wide")
    note = ": " + "; ".join(notes) if notes else ""
    if t["target_temp_f"] is None:
        why = "species range too wide" if t["species_range_too_wide"] else "no species match"
        text = f"Fruiting targets set at the move to fruiting ({why})"
    else:
        text = (f"Targets {t['target_temp_f']:g} F / {t['target_humidity_rh']:g} % RH "
                f"({t['targets_source']}{note})")
    if t["colonization_target_temp_f"] is not None:
        text += f", colonizing {t['colonization_target_temp_f']:g} F"
    return text


def before_image(row, columns):
    """B-032: the batch columns an action is about to change, as they were. Logged in
    values_json["before"] so the kiosk's undo can restore exactly what was there."""
    return {col: row[col] for col in columns}


MOVE_COLUMNS = ("chamber_id", "status", "colonization_end_date", "fruiting_start_date",
                "target_temp_f", "target_humidity_rh", "targets_source")
HARVEST_COLUMNS = ("total_flushes", "total_yield_g", "status")
END_COLUMNS = ("status", "block_end_date", "contamination_flag", "abort_flag", "abort_date")


def _days_between(start, end):
    try:
        return (date.fromisoformat(end[:10]) - date.fromisoformat(start[:10])).days
    except (TypeError, ValueError):
        return None


def move_to_fruiting(conn, form, source="quick", meta=None):
    """B-010: a colonizing block leaves the incubator for a fruiting chamber."""
    token = _form_token(form)
    # A resubmitted move would otherwise fail the 'colonizing' check below;
    # name it as the double submit it is.
    if conn.execute("SELECT 1 FROM entry_log WHERE form_token=?", (token,)).fetchone():
        raise AlreadySaved("Already saved: this form was sent before.")
    batch = _open_batch(conn, form.get("batch_id"))
    if batch["status"] != "colonizing":
        raise EntryError(f"{batch['label']} is {batch['status'] or 'no status'}, not colonizing; "
                         "only colonizing blocks can move to fruiting.")
    try:
        chamber_id = int(form.get("chamber_id") or 0)
    except ValueError:
        chamber_id = 0
    tent = conn.execute("SELECT * FROM chambers WHERE id=?", (chamber_id,)).fetchone()
    if not tent:
        raise EntryError("Pick a fruiting chamber.")
    if _mt.is_retired(tent):
        raise EntryError(f"{tent['name']} is retired; pick an active fruiting chamber.")
    if _mt.is_incubation(tent):
        raise EntryError(f"{tent['name']} is an incubation chamber; pick a fruiting chamber.")
    day = _date(form.get("date"))
    block_in = batch["colonization_start_date"] or batch["inoculation_date"]
    col_days = _days_between(block_in, day)
    if col_days is not None and col_days < 0:
        raise EntryError(f"Move date {day} is before {batch['label']} went in ({block_in[:10]}).")

    def work(c):
        b = _still_open(c, batch["id"])
        if b["status"] != "colonizing":
            raise EntryError(f"{b['label']} is no longer colonizing; nothing saved.")
        if b["targets_source"] == "manual":
            # Paul typed these targets himself: keep them.
            t = {"target_temp_f": b["target_temp_f"], "target_humidity_rh": b["target_humidity_rh"],
                 "targets_source": "manual", "kept_manual": True}
        else:
            t = resolve_targets(b["species"], tent, _species_rows(c))
        before = before_image(b, MOVE_COLUMNS)
        c.execute("""UPDATE batches SET chamber_id=?, status='colonized',
                     colonization_end_date=?, fruiting_start_date=?,
                     target_temp_f=?, target_humidity_rh=?, targets_source=?
                     WHERE id=?""",
                  (tent["id"], day, day, t["target_temp_f"], t["target_humidity_rh"],
                   t["targets_source"], b["id"]))
        values = {"batch_id": b["id"], "previous_status": b["status"], "status": "colonized",
                  "previous_chamber_id": b["chamber_id"],
                  "colonization_chamber_id": b["colonization_chamber_id"],
                  "chamber_id": tent["id"], "date": day,
                  "colonization_end_date": day, "fruiting_start_date": day,
                  "previous_targets": {"target_temp_f": b["target_temp_f"],
                                       "target_humidity_rh": b["target_humidity_rh"],
                                       "targets_source": b["targets_source"]},
                  "targets": t, "colonization_days": col_days, "before": before}
        log_id = _log_entry(c, "move_to_fruiting", b["label"], values,
                            {"batches": [b["id"]]}, token, source, meta)
        days_text = f" after {col_days} days colonizing" if col_days is not None else ""
        if t.get("kept_manual"):
            tt = " / ".join(x for x in (
                f"{t['target_temp_f']:g} F" if t["target_temp_f"] is not None else "",
                f"{t['target_humidity_rh']:g} % RH" if t["target_humidity_rh"] is not None else "") if x)
            ttext = f"Kept your manual targets ({tt or 'none set'})"
        else:
            ttext = targets_text(t)
        return f"{b['label']} moved to {tent['name']} on {day}{days_text}. {ttext}", log_id

    return _run_tx(conn, work)


def log_harvest(conn, form, source="quick", meta=None):
    batch = _open_batch(conn, form.get("batch_id"))
    weight_g = _grams(form.get("weight_g"), "Harvest")
    day = _date(form.get("harvest_date"))
    token = _form_token(form)

    def work(c):
        b = _still_open(c, batch["id"])
        before = before_image(b, HARVEST_COLUMNS)
        flush_num = (b["total_flushes"] or 0) + 1
        # Mirrors flush_add: insert the flush, then set totals and status 'resting'.
        cur = c.execute("""INSERT INTO flushes
            (batch_id, flush_number, pinning_date, harvest_date, fresh_weight_g, quality_rating, notes)
            VALUES (?,?,?,?,?,NULL,NULL)""",
            (b["id"], flush_num, b["pinning_started_at"] or None, day, weight_g))
        c.execute("UPDATE batches SET total_flushes=?, total_yield_g=total_yield_g+?, "
                  "status='resting' WHERE id=?", (flush_num, weight_g, b["id"]))
        values = {"batch_id": b["id"], "flush_number": flush_num, "weight_g": weight_g,
                  "harvest_date": day, "status": "resting", "previous_status": b["status"],
                  "before": before}
        log_id = _log_entry(c, "harvest", b["label"], values,
                            {"flushes": [cur.lastrowid], "batches": [b["id"]]}, token, source, meta)
        return f"{b['label']} flush #{flush_num}: {weight_g:g} g", log_id

    return _run_tx(conn, work)


def end_block(conn, form, photo=None, source="quick", meta=None, day=None):
    """day: the date to record (default today); the kiosk passes the tap's date."""
    batch = _open_batch(conn, form.get("batch_id"))
    outcome = form.get("outcome")
    if outcome not in CLOSED_STATUSES:
        raise EntryError("Pick done, contaminated or aborted.")
    note = (form.get("note") or "").strip()
    token = _form_token(form)

    has_photo = photo is not None and bool(getattr(photo, "filename", ""))
    photo_path = None
    if has_photo:
        target = photo_dir()
        if target is None:
            raise EntryError("Photo not saved: MUSHROOM_OPS_DIR is not set (or points "
                             "inside the app folder). Save without the photo.")
        ext = Path(photo.filename).suffix.lower()
        if ext not in PHOTO_EXTS:
            raise EntryError("Photo must be a JPG, PNG, HEIC or WEBP image.")
        target.mkdir(parents=True, exist_ok=True)
        photo_path = photo_target(target, batch["id"], batch["label"], ext)
        save_photo_capped(photo.stream, photo_path)

    def work(c):
        b = _still_open(c, batch["id"])
        today = day or str(date.today())
        before = before_image(b, END_COLUMNS)
        # Mirrors batch_update for the three closing statuses.
        updates = {"status": outcome}
        if outcome == "done" and not b["block_end_date"]:
            updates["block_end_date"] = today
        if outcome == "contaminated":
            updates["contamination_flag"] = 1
        if outcome == "aborted":
            updates["abort_flag"] = 1
            updates["abort_date"] = today
        sql = ", ".join(f"{k}=?" for k in updates)
        c.execute(f"UPDATE batches SET {sql} WHERE id=?", (*updates.values(), b["id"]))
        note_ids = []
        body = note
        if photo_path is not None:
            body = (body + " " if body else "") + f"(photo: {photo_path.name})"
        if body:
            ncur = c.execute("INSERT INTO batch_notes (batch_id, body) VALUES (?,?)", (b["id"], body))
            note_ids.append(ncur.lastrowid)
        values = {"batch_id": b["id"], "previous_status": b["status"], **updates,
                  "note": note or None, "photo": photo_path.name if photo_path else None,
                  "before": before}
        row_ids = {"batches": [b["id"]]}
        if note_ids:
            row_ids["batch_notes"] = note_ids
        log_id = _log_entry(c, "block_ended", b["label"], values, row_ids, token, source, meta)
        return f"{b['label']} marked {outcome}", log_id

    try:
        return _run_tx(conn, work)
    except BaseException:
        if photo_path is not None and photo_path.exists():
            photo_path.unlink()
        raise


# ── Routes ────────────────────────────────────────────────────────────────────

def _page(status=200, error=None, active=None, form=None, new_labels=()):
    conn = _connect()
    try:
        # B-009: no retired chambers. B-010: incubators for new blocks, the rest for moves.
        incubators = _mt.incubation_chambers(conn)
        tents = _mt.fruiting_chambers(conn)
        # B-010: chamber_name is where the block is now (its incubator while colonizing).
        open_batches = conn.execute(f"""
            SELECT b.id, b.label, b.species, b.status, b.total_flushes,
                   b.colonization_start_date, b.inoculation_date, c.name AS chamber_name
            FROM batches b LEFT JOIN chambers c ON c.id = {_mt.location_chamber_sql('b')}
            WHERE b.status IS NULL OR b.status NOT IN ({','.join('?' * len(CLOSED_STATUSES))})
            ORDER BY b.label""", CLOSED_STATUSES).fetchall()
        picker = species_picker.build(conn, BLOCK_CODES)   # B-011
    finally:
        conn.close()
    today = str(date.today())
    colonizing = [{**dict(b), "days_in": _days_between(b["colonization_start_date"]
                                                       or b["inoculation_date"], today)}
                  for b in open_batches if b["status"] == "colonizing"]
    return render_template("quick_entry.html", picker=picker,
                           incubators=incubators, tents=tents, colonizing=colonizing,
                           open_batches=open_batches,
                           photos_enabled=photo_dir() is not None, error=error,
                           active=active, form=form or {}, max_count=MAX_COUNT,
                           new_labels=new_labels,
                           tokens={a: new_form_token() for a in ("block", "move", "harvest", "end")},
                           today=today), status


@bp.before_request
def _limit_request_size():
    # Per-request limit (Flask 3.1+), scoped to this blueprint; Werkzeug enforces
    # it while reading the body, whatever Content-Length says.
    request.max_content_length = REQUEST_LIMIT


@bp.route("/quick")
def quick():
    _mt.init_db()
    # B-026: Label buttons for the blocks the last save added (shown once).
    return _page(active=request.args.get("a"), new_labels=session.pop("quick_new_labels", ()))


def _new_block_labels(conn, log_id):
    """[(batch_id, label), ...] written by one new_block entry_log row."""
    row = conn.execute("SELECT values_json, row_ids_json FROM entry_log WHERE id=?",
                       (log_id,)).fetchone()
    if row is None:
        return []
    ids = json.loads(row["row_ids_json"] or "{}").get("batches", [])
    labels = json.loads(row["values_json"] or "{}").get("labels", [])
    return [[bid, lab] for bid, lab in zip(ids, labels)]


def _offer_move_reprint(conn, log_id):
    """B-033: the move sets colonization_end_date, so the block's label gains
    its Coloniz line; offer a reprint on the next page."""
    row = conn.execute("SELECT row_ids_json FROM entry_log WHERE id=?", (log_id,)).fetchone()
    ids = json.loads((row["row_ids_json"] if row else None) or "{}").get("batches", [])
    for bid in ids:
        b = conn.execute("SELECT id, label FROM batches WHERE id=?", (bid,)).fetchone()
        if b is not None:
            _labels.offer_reprint("batch", b["id"], b["label"])


_ACTIONS = {"block": add_blocks, "move": move_to_fruiting, "harvest": log_harvest, "end": end_block}


@bp.route("/quick/<action>", methods=["POST"])
def quick_save(action):
    writer = _ACTIONS.get(action)
    if writer is None:
        return _page(404, "Unknown action.")
    try:
        form = request.form
        photo = request.files.get("photo") if action == "end" else None
    except RequestEntityTooLarge:
        return _page(413, "Upload too large (25 MB limit).", action)
    try:
        check_form_token(form.get("form_token"))
    except EntryError as exc:
        return _page(400, str(exc), action, form)
    conn = _connect()
    try:
        if action == "end":
            message, log_id = writer(conn, form, photo)
        else:
            message, log_id = writer(conn, form)
        if action == "block":
            session["quick_new_labels"] = _new_block_labels(conn, log_id)
        elif action == "move":
            _offer_move_reprint(conn, log_id)
    except AlreadySaved as exc:
        # Do not pre-fill: a fresh token plus the old values invites a real duplicate.
        return _page(409, str(exc), action)
    except EntryError as exc:
        return _page(400, str(exc), action, form)
    except RequestEntityTooLarge:
        return _page(413, "Upload too large (25 MB limit).", action)
    finally:
        conn.close()
    flash(f"{message}. Saved (log #{log_id}).", "success")
    return redirect(url_for("quick.quick", a=action))


@bp.route("/quick/log")
def quick_log():
    """Read-only list of recent quick entries for the weekly review."""
    _mt.init_db()
    try:
        days = max(1, min(int(request.args.get("days", 14)), 365))
    except ValueError:
        days = 14
    conn = _connect_ro()
    try:
        rows = conn.execute(
            "SELECT * FROM entry_log WHERE logged_at >= datetime('now','localtime',?) "
            "ORDER BY id DESC LIMIT 500", (f"-{days} days",)).fetchall()
    finally:
        conn.close()
    entries = []
    for r in rows:
        entry = dict(r)
        entry["values"] = json.loads(r["values_json"] or "{}")
        entry["row_ids"] = json.loads(r["row_ids_json"] or "{}")
        entries.append(entry)
    return render_template("quick_log.html", entries=entries, days=days)
