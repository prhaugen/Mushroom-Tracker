"""Batch lifecycle for the grow-room kiosk (B-032, A-0058).

The one table of which actions a block's current state allows, with the labels
the kiosk shows. The kiosk never knows the states: it draws the actions the
server sends, so a new state or action here needs no reflash.

Transition table approved by Paul 2026-12-21 ("good enough for now"):

    colonizing  Move to tent (pick a tent), Contaminated, Discard
    colonized   Pinning, Contaminated, Discard
    pinning     Fruiting, Harvest, Contaminated
    fruiting    Harvest, Contaminated
    resting     Pinning (next flush), Done, Contaminated

Every open block also takes the care actions (Misted, FAE check, Looked OK):
an entry_log row plus a short batch note, no schema change (Paul: option A).

Writes reuse quick_entry (move_to_fruiting, log_harvest, end_block), so the
rules there (B-010 location, one transaction, entry_log, UNIQUE form_token)
apply unchanged. Only the two status steps (Pinning, Fruiting) and the care
notes are new, and they follow batch_update's date rules.

/batch/<id>/update and the CLI still accept any status; moving them onto this
table is a separate change (not part of B-032).
"""
import json

import quick_entry
from quick_entry import AlreadySaved, EntryError, before_image

OPEN_STATES = ("colonizing", "colonized", "pinning", "fruiting", "resting")

STATE_LABELS = {
    "colonizing": "Colonizing", "colonized": "Colonized", "pinning": "Pinning",
    "fruiting": "Fruiting", "resting": "Resting", "done": "Done",
    "contaminated": "Contaminated", "aborted": "Discarded",
}

# action id -> (label, extra fields for the kiosk)
ACTIONS = {
    "move_to_fruiting": ("Move to tent", {}),
    "set:pinning":      ("Pinning", {}),
    "set:fruiting":     ("Fruiting", {}),
    "harvest":          ("Harvest", {"input": {"type": "grams", "min": 1,
                                               "max": quick_entry.MAX_GRAMS}}),
    "end:done":         ("Done", {"confirm": True}),
    "end:contaminated": ("Contaminated", {"confirm": True, "style": "danger"}),
    "end:aborted":      ("Discard", {"confirm": True, "style": "danger"}),
}

STATE_ACTIONS = {
    "colonizing": ("move_to_fruiting", "end:contaminated", "end:aborted"),
    "colonized":  ("set:pinning", "end:contaminated", "end:aborted"),
    "pinning":    ("set:fruiting", "harvest", "end:contaminated"),
    "fruiting":   ("harvest", "end:contaminated"),
    "resting":    ("set:pinning", "end:done", "end:contaminated"),
}

# Care actions: allowed on every open block. id -> (button label, note text)
CARE_ACTIONS = {
    "misted":    ("Misted", "Misted"),
    "fae_check": ("FAE check", "FAE check"),
    "observed":  ("Looked OK", "Checked, looked OK"),
}

# Status steps outside quick_entry: new status -> date column set to the day,
# and whether an existing date is kept (batch_update's rules).
_STATUS_DATES = {
    "pinning":  ("pinning_started_at", False),   # each flush restarts pinning
    "fruiting": ("fruiting_start_date", True),
}
STATUS_COLUMNS = ("status", "pinning_started_at", "fruiting_start_date")


class InvalidTransition(EntryError):
    """The action is not allowed in the block's current state."""

    def __init__(self, message, code="invalid_transition"):
        super().__init__(message)
        self.code = code


def allowed_actions(batch, chambers=()):
    """The actions the kiosk may offer for this batch row, in display order."""
    out = []
    for action_id in STATE_ACTIONS.get(batch["status"], ()):
        label, extra = ACTIONS[action_id]
        item = {"id": action_id, "label": label, **extra}
        if action_id == "move_to_fruiting":
            if not chambers:
                continue   # nowhere to move to: don't offer it
            item["input"] = {"type": "choice", "field": "chamber_id",
                             "options": [{"value": ch["id"], "label": ch["name"]}
                                         for ch in chambers]}
        out.append(item)
    return out


def care_actions():
    return [{"id": k, "label": v[0]} for k, v in CARE_ACTIONS.items()]


def check_allowed(batch, action):
    """Raise InvalidTransition unless action is valid for the batch now."""
    if batch["status"] not in OPEN_STATES:
        raise InvalidTransition(f"{batch['label']} is closed ({batch['status']}).", "batch_closed")
    if action in CARE_ACTIONS:
        return
    if action not in STATE_ACTIONS.get(batch["status"], ()):
        label = ACTIONS.get(action, (action,))[0]
        raise InvalidTransition(f"{batch['label']} is {batch['status']}: "
                                f"'{label}' is not allowed now.")


def apply(conn, batch, action, params, day, token, source="kiosk", meta=None, replay=False):
    """Run one action. Returns (message, entry_log id). Raises EntryError
    (or InvalidTransition / AlreadySaved) and writes nothing on failure.
    meta is logged with the entry (the kiosk sends device_ts); replay marks an
    event sent late from the kiosk's offline queue."""
    check_allowed(batch, action)
    bid = batch["id"]
    if action == "move_to_fruiting":
        return quick_entry.move_to_fruiting(
            conn, {"batch_id": bid, "chamber_id": params.get("chamber_id"),
                   "date": day, "form_token": token}, source=source, meta=meta)
    if action == "harvest":
        if replay:
            _refuse_repeat_harvest(conn, batch, params.get("grams"), day)
        return quick_entry.log_harvest(
            conn, {"batch_id": bid, "weight_g": params.get("grams"),
                   "harvest_date": day, "form_token": token}, source=source, meta=meta)
    if action.startswith("end:"):
        return quick_entry.end_block(
            conn, {"batch_id": bid, "outcome": action[4:], "note": "",
                   "form_token": token}, source=source, meta=meta, day=day)
    if action.startswith("set:"):
        return _set_status(conn, batch, action[4:], day, token, source, meta)
    if action in CARE_ACTIONS:
        return _care(conn, batch, action, day, token, source, meta)
    raise InvalidTransition(f"Unknown action '{action}'.")


def _refuse_repeat_harvest(conn, batch, grams, day):
    """A queued harvest sent late may already have been logged another way (the PC
    or the phone): the same block, day and weight is refused, not counted twice."""
    try:
        g = float(grams)
    except (TypeError, ValueError):
        return          # log_harvest rejects it with the proper message
    if conn.execute("SELECT 1 FROM flushes WHERE batch_id=? AND harvest_date=? "
                    "AND ABS(fresh_weight_g - ?) < 0.05", (batch["id"], day, g)).fetchone():
        raise InvalidTransition(f"{batch['label']} already has a {g:g} g harvest on {day}.",
                                "possible_duplicate")


def _set_status(conn, batch, new_status, day, token, source, meta=None):
    col, keep_existing = _STATUS_DATES[new_status]

    def work(c):
        b = quick_entry._still_open(c, batch["id"])
        check_allowed(b, f"set:{new_status}")     # re-check inside the lock
        if b["chamber_id"] is None:
            # B-010: a block in incubation only leaves through Move to tent.
            raise InvalidTransition(f"{b['label']} has no tent yet; move it first.")
        before = before_image(b, STATUS_COLUMNS)
        updates = {"status": new_status}
        if not (keep_existing and b[col]):
            updates[col] = day
        sql = ", ".join(f"{k}=?" for k in updates)
        c.execute(f"UPDATE batches SET {sql} WHERE id=?", (*updates.values(), b["id"]))
        values = {"batch_id": b["id"], "previous_status": b["status"], **updates,
                  "date": day, "before": before}
        log_id = quick_entry._log_entry(c, "status", b["label"], values,
                                        {"batches": [b["id"]]}, token, source, meta)
        return f"{b['label']} marked {new_status}", log_id

    return quick_entry._run_tx(conn, work)


def _care(conn, batch, action, day, token, source, meta=None):
    text = CARE_ACTIONS[action][1]

    def work(c):
        b = quick_entry._still_open(c, batch["id"])
        cur = c.execute("INSERT INTO batch_notes (batch_id, body) VALUES (?,?)",
                        (b["id"], f"{text} ({source}, {day})"))
        values = {"batch_id": b["id"], "care": action, "date": day}
        log_id = quick_entry._log_entry(c, "care", b["label"], values,
                                        {"batch_notes": [cur.lastrowid]}, token, source, meta)
        return f"{b['label']}: {text.lower()}", log_id

    return quick_entry._run_tx(conn, work)


# ── Undo ──────────────────────────────────────────────────────────────────────

UNDOABLE = ("move_to_fruiting", "harvest", "block_ended", "status", "care")


class UndoRefused(EntryError):
    """The entry can no longer be undone safely."""


def undo(conn, entry, token, source="kiosk"):
    """Reverse one entry_log row written by an action above. Restores the
    'before' columns, deletes the rows it inserted, logs an 'undo' entry.
    Refused when a later entry touched the same block or the block changed."""
    if entry["action"] not in UNDOABLE:
        raise UndoRefused("That entry can't be undone here.")
    values = json.loads(entry["values_json"])
    row_ids = json.loads(entry["row_ids_json"])
    batch_id = values.get("batch_id")

    def work(c):
        later = c.execute(
            "SELECT 1 FROM entry_log WHERE id > ? AND batch_label = ? LIMIT 1",
            (entry["id"], entry["batch_label"])).fetchone()
        if later:
            raise UndoRefused("A later entry changed this block; undo it on the PC.")
        b = c.execute("SELECT * FROM batches WHERE id=?", (batch_id,)).fetchone()
        if b is None:
            raise UndoRefused("That block is no longer in the tracker.")
        before = values.get("before")
        after = values.get("after")
        if entry["action"] != "care" and not (before and after):
            raise UndoRefused("This entry has no saved before-values; undo it on the PC.")
        # Pages on the PC write no entry_log row: compare every column this entry
        # wrote with what is there now, so a fix made since is never overwritten.
        if after and any(b[col] != val for col, val in after.items()):
            raise UndoRefused(f"{b['label']} changed since; undo it on the PC.")
        for table in ("flushes", "batch_notes"):
            for rid in row_ids.get(table, ()):
                if not c.execute(f"SELECT 1 FROM {table} WHERE id=?", (rid,)).fetchone():
                    raise UndoRefused(f"{b['label']} changed since; undo it on the PC.")
        if entry["action"] == "harvest":
            f = c.execute("SELECT fresh_weight_g FROM flushes WHERE id=?",
                          (row_ids["flushes"][0],)).fetchone()
            if f["fresh_weight_g"] != values.get("weight_g"):
                raise UndoRefused(f"{b['label']} harvest was edited since; undo it on the PC.")
        if before:
            sql = ", ".join(f"{k}=?" for k in before)
            c.execute(f"UPDATE batches SET {sql} WHERE id=?", (*before.values(), batch_id))
        for table in ("flushes", "batch_notes"):
            for rid in row_ids.get(table, ()):
                c.execute(f"DELETE FROM {table} WHERE id=?", (rid,))
        log_id = quick_entry._log_entry(
            c, "undo", entry["batch_label"],
            {"batch_id": batch_id, "undid_entry": entry["id"], "undid_action": entry["action"],
             "restored": before}, {"batches": [batch_id]}, token, source)
        return f"Undone: {entry['batch_label']}", log_id

    return quick_entry._run_tx(conn, work)

