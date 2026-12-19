"""Shared test helpers: build a tracker DB in a temp dir (never the live DB)."""
import sqlite3
import sys
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

import mushroom_tracker  # noqa: E402


def init_temp_db(path, seed_species=False):
    """Run the real init_db() against path, restoring DB_PATH afterwards.

    By default species_db is left empty so tests control their own species
    fixtures; pass seed_species=True for the full catalog seed.
    """
    saved = mushroom_tracker.DB_PATH
    mushroom_tracker.DB_PATH = Path(path)
    try:
        if seed_species:
            mushroom_tracker.init_db()
        else:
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
