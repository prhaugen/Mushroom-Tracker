"""Shared test helpers: build a tracker DB in a temp dir (never the live DB)."""
import re
import sqlite3
import sys
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

import mushroom_tracker  # noqa: E402


def _prepare_fresh(path):
    """Work around two existing init_db() bugs on a brand-new file.

    init_db() ALTERs expense_logs before it creates it, so pre-create that one
    table from its own CREATE statement in mushroom_tracker.py. (The other bug,
    species seeding before the description column exists, is stubbed in
    init_temp_db.)
    """
    if Path(path).exists():
        return
    src = Path(mushroom_tracker.__file__).read_text(encoding="utf-8")
    sql = re.search(r"CREATE TABLE IF NOT EXISTS expense_logs \(.*?\n\s*\)", src, re.S)
    if sql:
        conn = sqlite3.connect(path)
        conn.execute(sql[0])
        conn.commit()
        conn.close()


def init_temp_db(path):
    """Run init_db() against path, restoring DB_PATH afterwards."""
    _prepare_fresh(path)
    saved = mushroom_tracker.DB_PATH
    mushroom_tracker.DB_PATH = Path(path)
    try:
        with mock.patch.object(mushroom_tracker, "_seed_species_db", lambda c: None):
            mushroom_tracker.init_db()
    finally:
        mushroom_tracker.DB_PATH = saved


def query(path, sql, params=()):
    conn = sqlite3.connect(f"file:{Path(path).as_posix()}?mode=ro", uri=True)
    try:
        return conn.execute(sql, params).fetchall()
    finally:
        conn.close()
