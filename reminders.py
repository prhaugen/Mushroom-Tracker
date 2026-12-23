"""Dated reminders from a plain CSV in the private ops folder (B-034).

File: $MUSHROOM_OPS_DIR/reminders.csv with a header row `date,text`; date is
YYYY-MM-DD local time. The daily briefing (mushroom_agent) and the dashboard
list the rows due today. No env var, no file, an unreadable file or a bad row
means no reminders (a bad row is skipped), never an error.

No Flask, no DB and no side effects on import, so the app and the briefing can
both use it.
"""
import csv
import logging
import os
from datetime import date
from pathlib import Path

REMINDERS_FILE = 'reminders.csv'

log = logging.getLogger(__name__)


def reminders_path():
    """$MUSHROOM_OPS_DIR/reminders.csv, or None when the env var is unset."""
    ops = os.environ.get('MUSHROOM_OPS_DIR', '').strip()
    return Path(ops) / REMINDERS_FILE if ops else None


def _text(raw):
    """The text column: everything after the date's comma, so an unquoted
    comma stays part of the text; a quoted value is unquoted the CSV way."""
    raw = raw.strip()
    if len(raw) >= 2 and raw[0] == raw[-1] == '"':
        try:
            return next(csv.reader([raw]))[0].strip()
        except (csv.Error, StopIteration, IndexError):
            pass
    return raw


def reminders_due(today=None, path=None):
    """Texts of the reminders dated today, in file order."""
    today = today or date.today()
    path = path or reminders_path()
    if path is None or not Path(path).is_file():
        return []
    try:
        with open(path, encoding='utf-8-sig') as f:
            lines = f.read().splitlines()
    except (OSError, UnicodeDecodeError) as e:
        log.warning("reminders file not read: %s", e)
        return []
    if not lines or [h.strip().lower() for h in lines[0].split(',')] != ['date', 'text']:
        if lines:
            log.warning("reminders file skipped: header must be 'date,text'")
        return []
    out = []
    for line in lines[1:]:
        when, sep, raw = line.partition(',')
        if not sep:
            continue
        try:
            when = date.fromisoformat(when.strip())
        except ValueError:
            continue
        text = _text(raw)
        if when == today and text:
            out.append(text)
    return out
