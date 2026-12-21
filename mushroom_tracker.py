"""
Mushroom Growing Tracker — CLI
Schema v2: batches, flushes, environment_logs, sales

Usage:
    python mushroom_tracker.py setup
    python mushroom_tracker.py status
    python mushroom_tracker.py batch add
    python mushroom_tracker.py batch list
    python mushroom_tracker.py batch update <id>
    python mushroom_tracker.py flush log <batch_id>
    python mushroom_tracker.py flush list
    python mushroom_tracker.py env log
    python mushroom_tracker.py env history
    python mushroom_tracker.py report
"""

import sqlite3
import argparse
import sys
from datetime import datetime, date
from pathlib import Path

DB_PATH = Path(__file__).parent / "mushroom_data.db"

try:
    from rich.console import Console
    from rich.table import Table
    from rich.panel import Panel
    from rich import box
    console = Console()
    RICH = True
except ImportError:
    RICH = False

SCHEMA_VERSION = "7"  # 3: entry_log, batches.wet_weight_g (B-005); 4: batches.colonization_target_temp_f, targets_source (B-008); 5: chambers.retired_at (B-009); 6: env_alert_sensor_state (B-023); 7: environment_logs.sensor_key, env_alert_sensor_state.detail (B-029)
STATUSES    = ["colonizing","colonized","pinning","fruiting","resting","done","contaminated","aborted"]
LIFECYCLE   = ["colonizing","colonized","pinning","fruiting","resting"]
SPAWN_TYPES = ["grain","sawdust","plug","liquid_culture","agar","other"]
STERIL_METHODS = ["pressure_cooker","autoclave","pasteurization","lime_treat","cold_water","none"]
DESTINATIONS   = ["farmers_market","restaurant","personal","wholesale","csa","other"]
CUT_TYPES      = ["top","large_x","small_x","u","horizontal"]
SPECIES = [
    "Blue Oyster",
    "Pearl Oyster",
    "Pink Oyster",
    "Golden Oyster",
    "Elm Oyster",
    "White Oyster",
    "Snow Oyster",
    "Black Oyster",
    "King Oyster",
    "Lions Mane",
    "Shiitake",
    "Chestnut",
    "Reishi",
    "Maitake",
    "Nameko",
    "Pioppino",
    "Enoki",
    "Golden Enoki",
    "Cordyceps",
    "Turkey Tail",
    "Wine Cap",
    "Bunashimeji",
]

SPECIES_CODES = {s.lower(): code for s, code in [
    ("Blue Oyster",   "BO"),
    ("Pearl Oyster",  "PO"),
    ("Pink Oyster",   "PK"),
    ("Golden Oyster", "GO"),
    ("Elm Oyster",    "EO"),
    ("White Oyster",  "WO"),
    ("Snow Oyster",   "SNO"),
    ("Black Oyster",  "BLK"),
    ("King Oyster",   "KO"),
    ("Lions Mane",    "LM"),
    ("Shiitake",      "SHI"),
    ("Chestnut",      "CH"),
    ("Reishi",        "REI"),
    ("Maitake",       "MAI"),
    ("Nameko",        "NAM"),
    ("Pioppino",      "PIO"),
    ("Enoki",         "ENO"),
    ("Golden Enoki",  "GEN"),
    ("Cordyceps",     "COR"),
    ("Turkey Tail",   "TT"),
    ("Wine Cap",      "WC"),
    ("Bunashimeji",   "BUN"),
]}


def species_code(species: str) -> str:
    """Return a 2-4 char uppercase code for a species name."""
    key = species.strip().lower()
    if key in SPECIES_CODES:
        return SPECIES_CODES[key]
    words = key.split()
    code = "".join(w[0] for w in words if w)[:4].upper()
    return code or "XX"


def next_batch_label(conn, species: str) -> str:
    """Return the next sequential label for a species, e.g. BO-003.

    B-011: the code comes from species_picker.code_for, the same resolver quick
    entry uses, so every path gives a species the same code and one series.
    """
    import species_picker  # here, not at the top: species_picker imports this module
    code = species_picker.code_for(conn, species)
    return species_picker.next_label(conn, code)


def get_all_species(conn) -> list:
    """Return sorted union of species_db, built-in SPECIES list, and custom species."""
    db_species = [r[0] for r in conn.execute(
        "SELECT DISTINCT common_name FROM species_db WHERE common_name IS NOT NULL ORDER BY common_name"
    ).fetchall()]
    custom = [r[0] for r in conn.execute(
        "SELECT name FROM custom_species ORDER BY name"
    ).fetchall()]
    combined = sorted(set(SPECIES) | set(db_species) | set(custom), key=str.casefold)
    return combined


def get_substrate_other_options(conn) -> list:
    """Return all previously saved substrate_other values for datalist suggestions."""
    return [r[0] for r in conn.execute(
        "SELECT value FROM custom_substrate_other ORDER BY value"
    ).fetchall()]


def get_spawn_source_options(conn) -> list:
    """Return all previously saved spawn source/supplier values for datalist suggestions."""
    return [r[0] for r in conn.execute(
        "SELECT value FROM custom_spawn_source ORDER BY value"
    ).fetchall()]


CHAMBER_TYPES  = [
    "Shotgun Fruiting Chamber (SGFC)",
    "Martha Tent",
    "Mono Tub",
    "Automated Grow Tent",
    "Grow Cabinet",
    "Modified Freezer / Refrigerator",
    "Fruiting Room",
    "Dedicated Grow Room",
    "Still Air Box (SAB)",
    "Incubation Chamber",
    "Other",
]


def get_db():
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


def _parse_species_entry(entry):
    import re as _re
    raw = entry.get('name', '').strip()
    m = _re.match(r'^(.*?)\s*\(([^)]+)\)\s*(.*?)$', raw)
    if m:
        common     = m.group(1).strip()
        scientific = m.group(2).strip()
        strain     = m.group(3).strip() or None
    else:
        common, scientific, strain = raw, None, None
    desc = (entry.get('description') or '').strip() or None
    return common, scientific, strain, entry.get('url') or None, desc


def _seed_species_db(c):
    import json as _json
    from pathlib import Path as _Path
    catalog = _Path(__file__).parent / 'species_catalog.json'
    if not catalog.exists():
        return
    data = _json.loads(catalog.read_text(encoding='utf-8'))
    _skip = {'5 pack', '10 pack'}
    for entry in data.get('species', []):
        raw = entry.get('name', '').strip()
        if not raw or any(raw.lower().startswith(s) for s in _skip):
            continue
        common, scientific, strain, url, desc = _parse_species_entry(entry)
        c.execute(
            "INSERT INTO species_db (common_name, scientific_name, strain, source_url, description) "
            "VALUES (?,?,?,?,?)",
            (common, scientific, strain, url, desc)
        )


def _migrate_species_descriptions(c):
    import json as _json
    from pathlib import Path as _Path
    catalog = _Path(__file__).parent / 'species_catalog.json'
    if not catalog.exists():
        return
    data = _json.loads(catalog.read_text(encoding='utf-8'))
    updated = 0
    for entry in data.get('species', []):
        url = entry.get('url', '').strip()
        desc = (entry.get('description') or '').strip() or None
        if url and desc:
            c.execute(
                "UPDATE species_db SET description=? WHERE source_url=? AND (description IS NULL OR description='')",
                (desc, url)
            )
            updated += c.rowcount
    return updated


def _migrate_species_co2(c):
    """Seed fruiting temp, colonization temp, humidity, and CO2 from agent_config."""
    from agent_config import SPECIES_TIMELINES

    _like_map = [
        ('%lion%mane%',    'lions mane'),
        ('%chestnut%',     'chestnut'),
        ('enoki%',         'enoki'),
        ('%pioppino%',     'pioppino'),
        ('%elm%oyster%',   'elm oyster'),
        ('cordyceps%',     'cordyceps'),
        ('%black%oyster%', 'black oyster'),
        ('%white%oyster%', 'white oyster'),
        ('%snow%oyster%',  'snow oyster'),
    ]

    def _apply(where, params, cfg):
        ft_lo, ft_hi = cfg.get('fruiting_temp_f',      (None, None))
        ct_lo, ct_hi = cfg.get('colonization_temp_f',  (None, None))
        h_lo,  h_hi  = cfg.get('fruiting_humidity_rh', (None, None))
        c_lo,  c_hi  = cfg.get('fruiting_co2_ppm',     (None, None))
        c.execute(f"""UPDATE species_db SET
            fruiting_temp_lo_f     = COALESCE(fruiting_temp_lo_f,     ?),
            fruiting_temp_hi_f     = COALESCE(fruiting_temp_hi_f,     ?),
            colonization_temp_lo_f = COALESCE(colonization_temp_lo_f, ?),
            colonization_temp_hi_f = COALESCE(colonization_temp_hi_f, ?),
            humidity_lo_rh         = COALESCE(humidity_lo_rh,         ?),
            humidity_hi_rh         = COALESCE(humidity_hi_rh,         ?),
            co2_lo_ppm             = COALESCE(co2_lo_ppm,             ?),
            co2_hi_ppm             = COALESCE(co2_hi_ppm,             ?)
            WHERE {where}""",
            (ft_lo, ft_hi, ct_lo, ct_hi, h_lo, h_hi, c_lo, c_hi, *params))

    for name, cfg in SPECIES_TIMELINES.items():
        _apply("lower(common_name)=?", (name,), cfg)
    for pattern, cfg_key in _like_map:
        _apply("lower(common_name) LIKE ?", (pattern,), SPECIES_TIMELINES[cfg_key])


def init_db():
    conn = get_db()
    c = conn.cursor()
    c.executescript("""
        CREATE TABLE IF NOT EXISTS _meta (
            key   TEXT PRIMARY KEY,
            value TEXT
        );
        CREATE TABLE IF NOT EXISTS process_runs (
            id                  INTEGER PRIMARY KEY AUTOINCREMENT,
            process_type        TEXT NOT NULL,
            substrate_batch_id  INTEGER REFERENCES substrate_batches(id),
            label               TEXT,
            started_at          TEXT DEFAULT (datetime('now','localtime')),
            completed_at        TEXT,
            notes               TEXT
        );
        CREATE TABLE IF NOT EXISTS process_run_steps (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            run_id       INTEGER NOT NULL REFERENCES process_runs(id) ON DELETE CASCADE,
            step_key     TEXT NOT NULL,
            completed_at TEXT,
            UNIQUE(run_id, step_key)
        );
        CREATE TABLE IF NOT EXISTS chambers (
            id                 INTEGER PRIMARY KEY AUTOINCREMENT,
            name               TEXT NOT NULL,
            location           TEXT,
            chamber_type       TEXT,
            target_temp_f      REAL DEFAULT 72.0,
            target_humidity_rh REAL DEFAULT 90.0,
            notes              TEXT,
            created_at         TEXT DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS batches (
            id                      INTEGER PRIMARY KEY AUTOINCREMENT,
            chamber_id              INTEGER REFERENCES chambers(id),
            label                   TEXT NOT NULL,
            species                 TEXT NOT NULL,
            strain                  TEXT,
            dry_weight_g            REAL,
            moisture_pct            REAL,
            straw_pct               REAL DEFAULT 0,
            hardwood_pct            REAL DEFAULT 0,
            bran_pct                REAL DEFAULT 0,
            gypsum_pct              REAL DEFAULT 0,
            coco_pct                REAL DEFAULT 0,
            substrate_other         TEXT,
            steril_method           TEXT,
            steril_temp_f           REAL,
            steril_duration_min     INTEGER,
            inoculation_date        TEXT,
            spawn_type              TEXT,
            spawn_strain            TEXT,
            spawn_rate_pct          REAL,
            spawn_source            TEXT,
            spawn_lot               TEXT,
            colonization_start_date TEXT,
            colonization_end_date   TEXT,
            first_pin_date          TEXT,
            colonization_chamber_id INTEGER REFERENCES chambers(id),
            target_temp_f           REAL DEFAULT 72.0,
            target_humidity_rh      REAL DEFAULT 90.0,
            status                  TEXT DEFAULT 'colonizing',
            contamination_flag      INTEGER DEFAULT 0,
            contamination_type      TEXT,
            abort_flag              INTEGER DEFAULT 0,
            abort_date              TEXT,
            block_end_date          TEXT,
            total_flushes           INTEGER DEFAULT 0,
            total_yield_g           REAL DEFAULT 0.0,
            fruiting_start_date     TEXT,
            sourced_block           INTEGER DEFAULT 0,
            notes                   TEXT,
            created_at              TEXT DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS flushes (
            id             INTEGER PRIMARY KEY AUTOINCREMENT,
            batch_id       INTEGER REFERENCES batches(id),
            flush_number   INTEGER NOT NULL,
            pinning_date   TEXT,
            harvest_date   TEXT DEFAULT CURRENT_DATE,
            fresh_weight_g REAL NOT NULL,
            quality_rating INTEGER,
            notes          TEXT,
            created_at     TEXT DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS environment_logs (
            id                  INTEGER PRIMARY KEY AUTOINCREMENT,
            chamber_id          INTEGER REFERENCES chambers(id),
            batch_id            INTEGER REFERENCES batches(id),
            logged_at           TEXT DEFAULT CURRENT_TIMESTAMP,
            phase               TEXT DEFAULT 'fruiting',
            temp_f              REAL,
            humidity_rh         REAL,
            co2_ppm             REAL,
            fae_fan_cycles_day  INTEGER,
            light_hours         REAL,
            misting_count       INTEGER,
            notes               TEXT
        );
        CREATE TABLE IF NOT EXISTS custom_species (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            name       TEXT NOT NULL UNIQUE,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS custom_substrate_other (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            value      TEXT NOT NULL UNIQUE,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS custom_spawn_source (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            value      TEXT NOT NULL UNIQUE,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS daily_briefings (
            briefing_id     INTEGER PRIMARY KEY AUTOINCREMENT,
            briefing_date   TEXT NOT NULL UNIQUE,
            raw_json        TEXT NOT NULL,
            attention_count INTEGER DEFAULT 0,
            critical_count  INTEGER DEFAULT 0,
            generated_at    TEXT DEFAULT CURRENT_TIMESTAMP,
            triggered_by    TEXT DEFAULT 'scheduler'
        );
        CREATE TABLE IF NOT EXISTS gemini_briefings (
            briefing_date TEXT PRIMARY KEY,
            raw_json      TEXT NOT NULL,
            model         TEXT,
            triggered_by  TEXT DEFAULT 'manual',
            generated_at  TEXT DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS sales (
            id                   INTEGER PRIMARY KEY AUTOINCREMENT,
            batch_id             INTEGER REFERENCES batches(id),
            flush_id             INTEGER REFERENCES flushes(id),
            sale_date            TEXT DEFAULT CURRENT_DATE,
            destination          TEXT,
            customer             TEXT,
            fresh_weight_sold_g  REAL,
            dried_weight_sold_g  REAL,
            price_per_lb         REAL,
            notes                TEXT,
            created_at           TEXT DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS batch_notes (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            batch_id   INTEGER NOT NULL REFERENCES batches(id),
            body       TEXT NOT NULL,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS lc_lots (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            vendor      TEXT NOT NULL,
            species     TEXT NOT NULL,
            order_date  TEXT,
            lot_number  TEXT,
            media_type  TEXT,
            notes       TEXT,
            created_at  TEXT DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS substrate_batches (
            id                    INTEGER PRIMARY KEY AUTOINCREMENT,
            date_prepared         TEXT,
            substrate_type        TEXT,
            dry_weight_g          REAL,
            moisture_pct          REAL,
            straw_pct             REAL DEFAULT 0,
            hardwood_pct          REAL DEFAULT 0,
            bran_pct              REAL DEFAULT 0,
            gypsum_pct            REAL DEFAULT 0,
            coco_pct              REAL DEFAULT 0,
            substrate_other       TEXT,
            steril_method         TEXT,
            steril_temp_f         REAL,
            steril_duration_min   INTEGER,
            cooldown_duration_min INTEGER,
            notes                 TEXT,
            created_at            TEXT DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS grain_jars (
            id                         INTEGER PRIMARY KEY AUTOINCREMENT,
            lc_lot_id                  INTEGER REFERENCES lc_lots(id),
            spawn_source               TEXT,
            species                    TEXT NOT NULL,
            inoculation_date           TEXT,
            full_colonization_date     TEXT,
            outcome                    TEXT,
            used_in_substrate_batch_id INTEGER REFERENCES substrate_batches(id),
            notes                      TEXT,
            created_at                 TEXT DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS lc_jars (
            id                INTEGER PRIMARY KEY AUTOINCREMENT,
            source_type       TEXT NOT NULL,
            source_id         INTEGER,
            species           TEXT,
            media_type        TEXT,
            prepared_date     TEXT,
            colonization_date TEXT,
            outcome           TEXT,
            notes             TEXT,
            created_at        TEXT DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS agar_plates (
            id                     INTEGER PRIMARY KEY AUTOINCREMENT,
            source_batch_id        INTEGER REFERENCES batches(id),
            flush_number_source    INTEGER,
            tissue_collection_date TEXT,
            media_type             TEXT,
            transfer_date          TEXT,
            outcome                TEXT,
            notes                  TEXT,
            created_at             TEXT DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS roadmap_milestones (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            phase        INTEGER NOT NULL,
            phase_label  TEXT NOT NULL,
            title        TEXT NOT NULL,
            target_date  TEXT NOT NULL,
            gate_type    TEXT NOT NULL,
            gate_key     TEXT,
            status       TEXT DEFAULT 'pending',
            completed_at TEXT,
            notes        TEXT,
            created_at   TEXT DEFAULT CURRENT_TIMESTAMP
        );
    """)

    # Non-destructive column additions for env_logs upgrade from v1
    existing = {r[1] for r in c.execute("PRAGMA table_info(environment_logs)")}
    for col, typedef in {
        "batch_id": "INTEGER REFERENCES batches(id)",
        "phase": "TEXT DEFAULT 'fruiting'",
        "fae_fan_cycles_day": "INTEGER",
        "light_hours": "REAL",
        "misting_count": "INTEGER",
        "shelf": "INTEGER",
        "sensor_key": "TEXT",   # schema 7 (B-029): govee_devices.device_id of a polled reading
    }.items():
        if col not in existing:
            c.execute(f"ALTER TABLE environment_logs ADD COLUMN {col} {typedef}")
    # B-029: the alert window reads one sensor's recent readings
    c.execute("CREATE INDEX IF NOT EXISTS idx_env_logs_sensor "
              "ON environment_logs (sensor_key, logged_at)")

    # Non-destructive column additions for sales
    existing_s = {r[1] for r in c.execute("PRAGMA table_info(sales)")}
    if "customer" not in existing_s:
        c.execute("ALTER TABLE sales ADD COLUMN customer TEXT")
    if "species" not in existing_s:
        c.execute("ALTER TABLE sales ADD COLUMN species TEXT")

    # Non-destructive column additions for chambers
    existing_c = {r[1] for r in c.execute("PRAGMA table_info(chambers)")}
    if "chamber_type" not in existing_c:
        c.execute("ALTER TABLE chambers ADD COLUMN chamber_type TEXT")

    # Rename lc_batches table to lc_jars if old name still exists and lc_jars does not
    _tables_now = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if 'lc_batches' in _tables_now and 'lc_jars' not in _tables_now:
        c.execute("ALTER TABLE lc_batches RENAME TO lc_jars")

    # Non-destructive column addition for grain_jars: lc_jar_id alongside lc_lot_id
    _gj_cols = {r[1] for r in c.execute("PRAGMA table_info(grain_jars)")}
    if 'lc_jar_id' not in _gj_cols and 'lc_batch_id' not in _gj_cols:
        c.execute("ALTER TABLE grain_jars ADD COLUMN lc_jar_id INTEGER REFERENCES lc_jars(id)")
    _gj_cols2 = {r[1] for r in c.execute("PRAGMA table_info(grain_jars)")}
    if 'lc_batch_id' in _gj_cols2 and 'lc_jar_id' not in _gj_cols2:
        c.execute("ALTER TABLE grain_jars RENAME COLUMN lc_batch_id TO lc_jar_id")

    # Non-destructive column additions for lc_jars
    _lj_cols = {r[1] for r in c.execute("PRAGMA table_info(lc_jars)")}
    if 'flush_number_source' not in _lj_cols:
        c.execute("ALTER TABLE lc_jars ADD COLUMN flush_number_source INTEGER")
    if 'storage_location' not in _lj_cols:
        c.execute("ALTER TABLE lc_jars ADD COLUMN storage_location TEXT")
    if 'storage_date' not in _lj_cols:
        c.execute("ALTER TABLE lc_jars ADD COLUMN storage_date TEXT")

    # Non-destructive column additions for batches
    existing_b = {r[1] for r in c.execute("PRAGMA table_info(batches)")}
    for col, typedef in {
        "colonization_chamber_id": "INTEGER REFERENCES chambers(id)",
        "target_temp_f": "REAL DEFAULT 72.0",
        "target_humidity_rh": "REAL DEFAULT 90.0",
        "substrate_notes": "TEXT",
        "pinning_started_at": "TEXT",
        "fruiting_start_date": "TEXT",
        "sourced_block": "INTEGER DEFAULT 0",
        "block_end_date": "TEXT",
        "substrate_batch_id": "INTEGER REFERENCES substrate_batches(id)",
        "shelf": "INTEGER",
        "cut_type": "TEXT",
        "num_cuts": "INTEGER",
    }.items():
        if col not in existing_b:
            c.execute(f"ALTER TABLE batches ADD COLUMN {col} {typedef}")

    # Govee device → chamber mapping table
    c.execute("""CREATE TABLE IF NOT EXISTS govee_devices (
        device_id   TEXT PRIMARY KEY,
        sku         TEXT,
        device_name TEXT,
        chamber_id  INTEGER REFERENCES chambers(id),
        is_ambient  INTEGER DEFAULT 0,
        shelf       INTEGER,
        enabled     INTEGER DEFAULT 1,
        last_synced TEXT
    )""")
    existing_gd = {r[1] for r in c.execute("PRAGMA table_info(govee_devices)")}
    if "is_ambient"    not in existing_gd:
        c.execute("ALTER TABLE govee_devices ADD COLUMN is_ambient INTEGER DEFAULT 0")
    if "device_type"   not in existing_gd:
        c.execute("ALTER TABLE govee_devices ADD COLUMN device_type TEXT DEFAULT 'sensor'")
    if "role"          not in existing_gd:
        c.execute("ALTER TABLE govee_devices ADD COLUMN role TEXT")
    if "power_state"   not in existing_gd:
        c.execute("ALTER TABLE govee_devices ADD COLUMN power_state INTEGER")
    if "power_state_at" not in existing_gd:
        c.execute("ALTER TABLE govee_devices ADD COLUMN power_state_at TEXT")
    if "brightness" not in existing_gd:
        c.execute("ALTER TABLE govee_devices ADD COLUMN brightness INTEGER")

    # Light schedules
    c.execute("""CREATE TABLE IF NOT EXISTS light_schedules (
        id        INTEGER PRIMARY KEY,
        device_id TEXT REFERENCES govee_devices(device_id),
        on_time   TEXT,
        off_time  TEXT,
        enabled   INTEGER DEFAULT 1
    )""")

    # Cold shock events per batch
    c.execute("""CREATE TABLE IF NOT EXISTS cold_shocks (
        id         INTEGER PRIMARY KEY,
        batch_id   INTEGER REFERENCES batches(id),
        date_in    TEXT,
        date_out   TEXT,
        temp_f     REAL,
        notes      TEXT,
        created_at TEXT DEFAULT CURRENT_TIMESTAMP
    )""")

    # Structured contamination events (additive — keeps contamination_flag/type on batches)
    c.execute("""CREATE TABLE IF NOT EXISTS contamination_events (
        id           INTEGER PRIMARY KEY AUTOINCREMENT,
        batch_id     INTEGER NOT NULL REFERENCES batches(id),
        stage        TEXT NOT NULL,
        day_in_cycle INTEGER,
        appearance   TEXT,
        notes        TEXT,
        logged_at    TEXT DEFAULT CURRENT_TIMESTAMP
    )""")
    # One-time seed: migrate existing contaminated batches into events table
    _seeded = {r[0] for r in c.execute("SELECT DISTINCT batch_id FROM contamination_events")}
    for _row in c.execute(
        "SELECT id, contamination_type, created_at FROM batches "
        "WHERE contamination_flag=1 AND contamination_type IS NOT NULL"
    ).fetchall():
        if _row[0] not in _seeded:
            c.execute(
                "INSERT INTO contamination_events (batch_id, stage, appearance, logged_at) "
                "VALUES (?, 'block', ?, ?)",
                (_row[0], _row[1], _row[2])
            )

    # App-wide key-value settings (non-sensitive)
    c.execute("""CREATE TABLE IF NOT EXISTS app_settings (
        key   TEXT PRIMARY KEY,
        value TEXT
    )""")

    # Per-chamber per-parameter alert streaks before schema 6; kept, no longer
    # written (B-023 moved streaks to env_alert_sensor_state, keyed per sensor)
    c.execute("""CREATE TABLE IF NOT EXISTS env_alert_state (
        chamber_id  INTEGER,
        parameter   TEXT,
        streak      INTEGER DEFAULT 0,
        alerted     INTEGER DEFAULT 0,
        last_value  REAL,
        range_lo    REAL,
        range_hi    REAL,
        updated_at  TEXT,
        PRIMARY KEY (chamber_id, parameter)
    )""")

    # Non-destructive column addition for batch_notes — edit support
    existing_bn = {r[1] for r in c.execute("PRAGMA table_info(batch_notes)")}
    if "updated_at" not in existing_bn:
        c.execute("ALTER TABLE batch_notes ADD COLUMN updated_at TEXT")

    # One-time migration: seed batch_notes from existing batch.notes fields
    migrated = {r[0] for r in c.execute("SELECT DISTINCT batch_id FROM batch_notes")}
    for row in c.execute("SELECT id, notes, created_at FROM batches WHERE notes IS NOT NULL AND notes != ''").fetchall():
        if row[0] not in migrated:
            c.execute("INSERT INTO batch_notes (batch_id, body, created_at) VALUES (?, ?, ?)",
                      (row[0], row[1], row[2]))

    # Species reference database
    c.execute("""CREATE TABLE IF NOT EXISTS species_db (
        id                      INTEGER PRIMARY KEY,
        common_name             TEXT NOT NULL,
        scientific_name         TEXT,
        strain                  TEXT,
        source_url              TEXT,
        difficulty              TEXT,
        fruiting_temp_lo_f      REAL,
        fruiting_temp_hi_f      REAL,
        humidity_lo_rh          REAL,
        humidity_hi_rh          REAL,
        co2_lo_ppm              REAL,
        co2_hi_ppm              REAL,
        colonization_temp_lo_f  REAL,
        colonization_temp_hi_f  REAL,
        substrate_notes         TEXT,
        notes                   TEXT,
        created_at              TEXT DEFAULT CURRENT_TIMESTAMP,
        updated_at              TEXT
    )""")
    _sp_cols = {r[1] for r in c.execute("PRAGMA table_info(species_db)")}

    # Add description column if missing, then populate from catalog
    if 'description' not in _sp_cols:
        c.execute("ALTER TABLE species_db ADD COLUMN description TEXT")
        _migrate_species_descriptions(c)
        _sp_cols.add('description')

    # Add CO2 range columns if missing, then seed from agent_config timelines
    if 'co2_lo_ppm' not in _sp_cols:
        c.execute("ALTER TABLE species_db ADD COLUMN co2_lo_ppm REAL")
        c.execute("ALTER TABLE species_db ADD COLUMN co2_hi_ppm REAL")
        _sp_cols.update({'co2_lo_ppm', 'co2_hi_ppm'})
    elif 'co2_hi_ppm' not in _sp_cols:
        c.execute("ALTER TABLE species_db ADD COLUMN co2_hi_ppm REAL")
        _sp_cols.add('co2_hi_ppm')

    # Rename old temp columns to fruiting_temp_*
    if 'temp_lo_f' in _sp_cols:
        c.execute("ALTER TABLE species_db RENAME COLUMN temp_lo_f TO fruiting_temp_lo_f")
        c.execute("ALTER TABLE species_db RENAME COLUMN temp_hi_f TO fruiting_temp_hi_f")
        _sp_cols.discard('temp_lo_f'); _sp_cols.discard('temp_hi_f')
        _sp_cols.update({'fruiting_temp_lo_f', 'fruiting_temp_hi_f'})

    # Add colonization temp columns if missing and seed from agent_config
    if 'colonization_temp_lo_f' not in _sp_cols:
        c.execute("ALTER TABLE species_db ADD COLUMN colonization_temp_lo_f REAL")
        c.execute("ALTER TABLE species_db ADD COLUMN colonization_temp_hi_f REAL")
        _migrate_species_co2(c)  # seeds all conditions including colonization temp
    elif 'colonization_temp_hi_f' not in _sp_cols:
        c.execute("ALTER TABLE species_db ADD COLUMN colonization_temp_hi_f REAL")

    if 'grow_guide_url' not in _sp_cols:
        c.execute("ALTER TABLE species_db ADD COLUMN grow_guide_url TEXT")

    # Seed an empty species_db only after the ALTERs above: the seed writes
    # description, which a brand-new file gets from the ALTER, not the CREATE.
    if c.execute("SELECT COUNT(*) FROM species_db").fetchone()[0] == 0:
        _seed_species_db(c)

    # Vendor master list
    c.execute("""CREATE TABLE IF NOT EXISTS vendors (
        id         INTEGER PRIMARY KEY,
        name       TEXT NOT NULL,
        categories TEXT,
        website    TEXT,
        phone      TEXT,
        email      TEXT,
        notes      TEXT,
        created_at TEXT DEFAULT CURRENT_TIMESTAMP
    )""")

    # Expense logs: money out, optionally linked to a batch
    c.execute("""CREATE TABLE IF NOT EXISTS expense_logs (
        id            INTEGER PRIMARY KEY,
        expense_date  TEXT NOT NULL,
        amount        REAL NOT NULL,
        category      TEXT NOT NULL,
        batch_id      INTEGER REFERENCES batches(id),
        vendor        TEXT,
        notes         TEXT,
        created_at    TEXT DEFAULT CURRENT_TIMESTAMP
    )""")

    # Add vendor_id FK to tables that currently hold vendor as free text
    # (after the expense_logs CREATE, so a brand-new file can take the ALTER)
    for _tbl, _col in [
        ('expense_logs', 'vendor_id'),
        ('batches',      'vendor_id'),
        ('lc_lots',      'vendor_id'),
    ]:
        _existing = {r[1] for r in c.execute(f"PRAGMA table_info({_tbl})")}
        if _col not in _existing:
            c.execute(f"ALTER TABLE {_tbl} ADD COLUMN {_col} INTEGER REFERENCES vendors(id)")

    # Labor logs: time spent per session, optionally linked to a batch
    c.execute("""CREATE TABLE IF NOT EXISTS labor_logs (
        id           INTEGER PRIMARY KEY,
        batch_id     INTEGER REFERENCES batches(id),
        logged_date  TEXT NOT NULL,
        hours        REAL NOT NULL,
        activity     TEXT NOT NULL,
        notes        TEXT,
        group_id     TEXT,
        created_at   TEXT DEFAULT CURRENT_TIMESTAMP
    )""")
    _ll_cols = {r[1] for r in c.execute("PRAGMA table_info(labor_logs)")}
    if 'group_id' not in _ll_cols:
        c.execute("ALTER TABLE labor_logs ADD COLUMN group_id TEXT")

    # Fair market value per species (used for $/hr when no sales exist)
    c.execute("""CREATE TABLE IF NOT EXISTS species_prices (
        species       TEXT PRIMARY KEY,
        price_per_lb  REAL NOT NULL,
        updated_at    TEXT DEFAULT CURRENT_TIMESTAMP
    )""")

    # Seed default FMV prices if table is empty
    if c.execute("SELECT COUNT(*) FROM species_prices").fetchone()[0] == 0:
        _defaults = [
            ("Blue Oyster", 14.00), ("Pearl Oyster", 14.00), ("White Oyster", 14.00),
            ("Snow Oyster", 14.00), ("Pink Oyster", 14.00), ("Golden Oyster", 16.00),
            ("Black Oyster", 14.00), ("Elm Oyster", 12.00), ("King Oyster", 16.00),
            ("Lions Mane", 22.00), ("Shiitake", 18.00), ("Chestnut", 16.00),
            ("Maitake", 20.00), ("Nameko", 16.00), ("Pioppino", 16.00),
            ("Enoki", 14.00), ("Golden Enoki", 16.00), ("Bunashimeji", 14.00),
            ("Reishi", 24.00), ("Turkey Tail", 18.00), ("Wine Cap", 12.00),
            ("Cordyceps", 40.00),
        ]
        c.executemany(
            "INSERT OR IGNORE INTO species_prices (species, price_per_lb) VALUES (?,?)",
            _defaults,
        )

    # Slant / agar culture library
    c.execute("""CREATE TABLE IF NOT EXISTS slants (
        id               INTEGER PRIMARY KEY AUTOINCREMENT,
        label            TEXT NOT NULL,
        species          TEXT NOT NULL,
        strain           TEXT,
        source_type      TEXT,
        source_lc_id     INTEGER REFERENCES lc_lots(id),
        source_slant_id  INTEGER REFERENCES slants(id),
        source_notes     TEXT,
        generation       INTEGER DEFAULT 1,
        made_date        TEXT NOT NULL,
        tube_count       INTEGER NOT NULL DEFAULT 1,
        tubes_remaining  INTEGER NOT NULL DEFAULT 1,
        storage_location TEXT,
        viability_date   TEXT,
        status           TEXT DEFAULT 'active',
        notes            TEXT,
        created_at       TEXT DEFAULT CURRENT_TIMESTAMP
    )""")

    c.execute("""CREATE TABLE IF NOT EXISTS slant_uses (
        id                   INTEGER PRIMARY KEY AUTOINCREMENT,
        slant_id             INTEGER NOT NULL REFERENCES slants(id),
        use_date             TEXT NOT NULL,
        use_type             TEXT,
        tubes_used           INTEGER NOT NULL DEFAULT 1,
        destination_lc_id    INTEGER REFERENCES lc_lots(id),
        destination_slant_id INTEGER REFERENCES slants(id),
        notes                TEXT,
        created_at           TEXT DEFAULT CURRENT_TIMESTAMP
    )""")

    # Named recipe presets (saved from the calculator)
    c.execute("""CREATE TABLE IF NOT EXISTS saved_recipes (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        name        TEXT NOT NULL,
        type        TEXT NOT NULL,
        base_recipe TEXT NOT NULL,
        params_json TEXT NOT NULL,
        notes       TEXT,
        created_at  TEXT DEFAULT CURRENT_TIMESTAMP
    )""")

    # Lineage FK columns — add if not present
    _lc_jar_cols = {r[1] for r in c.execute("PRAGMA table_info(lc_jars)")}
    if 'recipe_id' not in _lc_jar_cols:
        c.execute("ALTER TABLE lc_jars ADD COLUMN recipe_id INTEGER REFERENCES saved_recipes(id)")

    _gj_cols = {r[1] for r in c.execute("PRAGMA table_info(grain_jars)")}
    if 'lc_jar_id' not in _gj_cols:
        c.execute("ALTER TABLE grain_jars ADD COLUMN lc_jar_id INTEGER REFERENCES lc_jars(id)")

    _batch_cols = {r[1] for r in c.execute("PRAGMA table_info(batches)")}
    if 'grain_jar_id' not in _batch_cols:
        c.execute("ALTER TABLE batches ADD COLUMN grain_jar_id INTEGER REFERENCES grain_jars(id)")

    # Performance indexes — CREATE INDEX IF NOT EXISTS is a no-op when already present
    c.execute("""CREATE INDEX IF NOT EXISTS idx_env_logs_chamber_time
                 ON environment_logs(chamber_id, logged_at)""")
    c.execute("""CREATE INDEX IF NOT EXISTS idx_env_logs_batch
                 ON environment_logs(batch_id)""")
    c.execute("""CREATE INDEX IF NOT EXISTS idx_flushes_harvest_date
                 ON flushes(harvest_date)""")

    # Schema 3 (B-005 quick entry): entry_log, one row per save, reviewed weekly;
    # form_token is UNIQUE so a double submit writes nothing. Plus wet weight.
    c.execute("""CREATE TABLE IF NOT EXISTS entry_log (
        id           INTEGER PRIMARY KEY AUTOINCREMENT,
        logged_at    TEXT NOT NULL DEFAULT (datetime('now','localtime')),
        action       TEXT NOT NULL,
        batch_label  TEXT,
        values_json  TEXT NOT NULL,
        row_ids_json TEXT NOT NULL,
        source       TEXT NOT NULL DEFAULT 'quick',
        reviewed_at  TEXT,
        form_token   TEXT
    )""")
    if "form_token" not in {r[1] for r in c.execute("PRAGMA table_info(entry_log)")}:
        c.execute("ALTER TABLE entry_log ADD COLUMN form_token TEXT")
    c.execute("CREATE INDEX IF NOT EXISTS idx_entry_log_logged_at ON entry_log(logged_at)")
    c.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_entry_log_form_token ON entry_log(form_token)")
    if "wet_weight_g" not in {r[1] for r in c.execute("PRAGMA table_info(batches)")}:
        c.execute("ALTER TABLE batches ADD COLUMN wet_weight_g REAL")

    # Schema 4 (B-008): colonizing target and where the fruiting targets came
    # from ('species', 'chamber', 'default'). Nullable; existing rows stay NULL.
    _b4_cols = {r[1] for r in c.execute("PRAGMA table_info(batches)")}
    for col, typedef in (("colonization_target_temp_f", "REAL"), ("targets_source", "TEXT")):
        if col not in _b4_cols:
            c.execute(f"ALTER TABLE batches ADD COLUMN {col} {typedef}")

    # Schema 5 (B-009): chambers.retired_at, an ISO date. NULL = active. A
    # retired chamber keeps its history but is not offered for new work.
    if "retired_at" not in {r[1] for r in c.execute("PRAGMA table_info(chambers)")}:
        c.execute("ALTER TABLE chambers ADD COLUMN retired_at TEXT")

    # Schema 6 (B-023): alert streaks per sensor. env_alert_state's primary key
    # is (chamber_id, parameter), so two sensors in one chamber shared a streak;
    # a key cannot be changed in place, so this is a new table. sensor_key is
    # govee_devices.device_id, or 'unknown' for a reading with no sensor
    # identity (one 'unknown' sensor per chamber). env_alert_state stays as it
    # was (no longer written) so reverting the code still finds its table.
    #
    # Undo (back to schema 5): stop the app; while still on this code, apply a
    # change set that upserts _meta {key: schema_version, value: "5"} and
    # updates every env_alert_state row with streak or alerted set to
    # {streak: 0, alerted: 0} (one update op per (chamber_id, parameter); the
    # tool has no update-all), so the old code starts from clean streaks and
    # cannot act on a stale alerted flag; git revert the B-023 commit; restart.
    # env_alert_sensor_state stays (old code ignores it); dropping it is a
    # manual DDL step outside apply_changeset.
    c.execute("""CREATE TABLE IF NOT EXISTS env_alert_sensor_state (
        chamber_id  INTEGER NOT NULL,
        sensor_key  TEXT    NOT NULL DEFAULT 'unknown',
        parameter   TEXT    NOT NULL,
        streak      INTEGER DEFAULT 0,
        alerted     INTEGER DEFAULT 0,
        last_value  REAL,
        range_lo    REAL,
        range_hi    REAL,
        updated_at  TEXT,
        PRIMARY KEY (chamber_id, sensor_key, parameter)
    )""")
    # Upgrading from schema <= 5: carry each open per-chamber streak over to the
    # climate sensors mapped to that chamber, keeping streak and alerted, so an
    # excursion that already alerted does not alert again. A climate sensor is an
    # enabled, non-ambient device with last_synced set: the Govee poll sets
    # last_synced only when it stored a reading with temperature and humidity,
    # so misters, lights and plugs never qualify. INSERT OR IGNORE: a row that
    # already exists is never overwritten, so a rerun changes nothing.
    _v = c.execute("SELECT value FROM _meta WHERE key='schema_version'").fetchone()
    if _v is None or (_v[0].isdigit() and int(_v[0]) < 6):
        c.execute("""INSERT OR IGNORE INTO env_alert_sensor_state
            (chamber_id, sensor_key, parameter, streak, alerted,
             last_value, range_lo, range_hi, updated_at)
            SELECT a.chamber_id, g.device_id, a.parameter, a.streak, a.alerted,
                   a.last_value, a.range_lo, a.range_hi, a.updated_at
            FROM env_alert_state a
            JOIN govee_devices g ON g.chamber_id = a.chamber_id
            WHERE g.enabled = 1 AND COALESCE(g.is_ambient, 0) = 0
              AND g.last_synced IS NOT NULL
              AND (COALESCE(a.streak, 0) > 0 OR COALESCE(a.alerted, 0) = 1)""")

    # Schema 7 (B-029): alerts look for a failed sensor or hardware, not for
    # control swings. Three checks per sensor replace the 3-readings streak:
    # out of range for a whole window, sensor quiet, sensor stuck or impossible.
    # environment_logs.sensor_key (added above) ties a polled reading to its
    # Govee device, so the window holds that sensor's readings only (manual
    # entries and CSV imports keep NULL; an impossible value is stored as NULL
    # with the raw value in notes). env_alert_sensor_state.detail holds the
    # text the alert settings page shows for each check; clear_since is when an
    # alerted check last turned clear (it re-arms after a hold). The check is in
    # the parameter column: 'temp' / 'humidity' / 'co2' (window range),
    # 'stuck:<param>', 'impossible:<param>' and 'quiet'.
    #
    # Undo (back to schema 6): stop the app; while still on this code, apply a
    # change set that upserts _meta {key: schema_version, value: "6"} and
    # deletes every env_alert_sensor_state row (one delete op, all: true,
    # expect_rows from a dry run), so the B-023 code starts from clean
    # streaks and never shows the new check rows; git revert the B-029
    # commit; restart. The sensor_key, detail and clear_since columns and
    # idx_env_logs_sensor stay (old code never reads or writes them).
    existing_as = {r[1] for r in c.execute("PRAGMA table_info(env_alert_sensor_state)")}
    if "detail" not in existing_as:
        c.execute("ALTER TABLE env_alert_sensor_state ADD COLUMN detail TEXT")
    if "clear_since" not in existing_as:
        c.execute("ALTER TABLE env_alert_sensor_state ADD COLUMN clear_since TEXT")
    # Upgrading from schema <= 6: streak and alerted meant "3 readings in a
    # row" there; under the new checks they start clean, so a real ongoing
    # failure alerts once under the new rules. Runs once (version gate).
    if _v is None or (_v[0].isdigit() and int(_v[0]) < 7):
        c.execute("UPDATE env_alert_sensor_state SET streak=0, alerted=0 "
                  "WHERE COALESCE(streak, 0) <> 0 OR COALESCE(alerted, 0) <> 0")

    # Seed roadmap milestones only on a fresh install. Once _meta has
    # 'roadmap_seeded', never re-seed, even if the table is emptied. A DB that
    # already has rows but no flag is left alone (the flag comes from a change set).
    seeded = c.execute("SELECT 1 FROM _meta WHERE key='roadmap_seeded'").fetchone()
    if not seeded and c.execute("SELECT COUNT(*) FROM roadmap_milestones").fetchone()[0] == 0:
        _seed_roadmap(c)
        c.execute("INSERT OR REPLACE INTO _meta VALUES ('roadmap_seeded','1')")

    conn.commit()

    version = c.execute("SELECT value FROM _meta WHERE key='schema_version'").fetchone()
    if not version:
        _migrate_v1(conn, c)
        c.execute("INSERT OR REPLACE INTO _meta VALUES ('schema_version',?)", (SCHEMA_VERSION,))
        conn.commit()
    elif version[0].isdigit() and int(version[0]) < int(SCHEMA_VERSION):
        # Additive migrations above have run; record the new version (never downgrade).
        c.execute("UPDATE _meta SET value=? WHERE key='schema_version'", (SCHEMA_VERSION,))
        conn.commit()

    conn.close()


def _seed_roadmap(c):
    """Seed the 20 launch-roadmap milestones. Called only when table is empty."""
    P1 = "SGFC + Boom Room #1 pilot · Purchased fruiting blocks"
    P2 = "Purchased LC → grain → substrate · Staggered scheduling"
    P3 = "Agar R&D (parallel) · Culture library · Market prep"
    P4 = "Own LC production · Boom Room #3 · Market launch"
    rows = [
        # (phase, phase_label, title, target_date, gate_type, gate_key)
        (1, P1, "Boom Room #1 arrives — 48h calibration run complete",              "2026-05-16", "manual", None),
        (1, P1, "Species selection locked to 2–3 species",                          "2026-06-15", "manual", None),
        (1, P1, "Contamination rate below 15%",                                     "2026-07-15", "auto",   "contam_rate_15"),
        (1, P1, "BE% baseline established (≥2 complete cycles per species)",        "2026-07-31", "auto",   "be_baseline"),
        (2, P2, "Transition to purchased LC syringes + own substrate begun",        "2026-08-31", "manual", None),
        (2, P2, "Substrate SOP documented",                                         "2026-08-31", "manual", None),
        (2, P2, "Staggered inoculation schedule producing weekly harvests",         "2026-09-30", "auto",   "stagger_active"),
        (2, P2, "Yield gate: 3–5 lb/week for 4 consecutive weeks",                 "2026-10-01", "auto",   "yield_3_5"),
        (2, P2, "Boom Room #2 added (gate: contam <10%, stagger working)",          "2026-11-01", "manual", None),
        (3, P3, "Agar work started — first tissue cultures on plates",              "2026-11-30", "manual", None),
        (3, P3, "Soft market testing begun (surplus distributed)",                  "2026-11-30", "manual", None),
        (3, P3, "Iowa regulatory compliance confirmed (IDALS)",                     "2026-12-31", "manual", None),
        (3, P3, "Uptown Ankeny Farmers Market application submitted",               "2026-12-31", "manual", None),
        (3, P3, "Culture library established — 2–3 clean cultures per species",     "2027-01-31", "manual", None),
        (4, P4, "Boom Room #3 added",                                               "2027-01-31", "manual", None),
        (4, P4, "Own LC production begun from agar-derived cultures",               "2027-02-28", "manual", None),
        (4, P4, "Booth rehearsal complete — branding, packaging, harvest protocol", "2027-03-31", "manual", None),
        (4, P4, "Yield gate: 10–15 lb/week for 8 consecutive weeks",               "2027-04-30", "auto",   "yield_10_15"),
        (4, P4, "Weekly yield forecast accuracy ±20% for 4 consecutive weeks",     "2027-04-30", "auto",   "forecast_accuracy"),
        (4, P4, "First Uptown Ankeny Farmers Market booth",                        "2027-05-24", "manual", None),
    ]
    c.executemany(
        "INSERT INTO roadmap_milestones "
        "(phase, phase_label, title, target_date, gate_type, gate_key) "
        "VALUES (?,?,?,?,?,?)",
        rows
    )


def _migrate_v1(conn, c):
    tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "blocks" in tables:
        for b in [dict(r) for r in c.execute("SELECT * FROM blocks")]:
            c.execute("""INSERT OR IGNORE INTO batches
                (id,chamber_id,label,species,inoculation_date,colonization_end_date,
                 first_pin_date,status,total_flushes,total_yield_g,notes,created_at)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                (b["id"],b["chamber_id"],b["label"],b["species"],
                 b.get("inoculation_date"),b.get("colonization_date"),b.get("first_pin_date"),
                 b.get("status","colonizing"),b.get("total_flushes",0),
                 b.get("total_yield_g",0.0),b.get("notes"),b.get("created_at")))
        c.execute("ALTER TABLE blocks RENAME TO blocks_v1")
    if "harvests" in tables:
        for h in [dict(r) for r in c.execute("SELECT * FROM harvests")]:
            c.execute("""INSERT OR IGNORE INTO flushes
                (id,batch_id,flush_number,harvest_date,fresh_weight_g,notes,created_at)
                VALUES(?,?,?,?,?,?,?)""",
                (h["id"],h["block_id"],h["flush_number"],
                 h.get("harvested_at","")[:10],h["weight_g"],
                 h.get("notes"),h.get("harvested_at")))
        c.execute("ALTER TABLE harvests RENAME TO harvests_v1")


# ── Helpers ───────────────────────────────────────────────────────────────────

def _days_since(date_str):
    if not date_str: return None
    try: return (date.today() - datetime.strptime(date_str[:10],"%Y-%m-%d").date()).days
    except ValueError: return None

def _time_ago(ts):
    try:
        mins = int((datetime.now() - datetime.strptime(ts[:19],"%Y-%m-%d %H:%M:%S")).total_seconds()/60)
        if mins < 60: return f"{mins}m ago"
        if mins < 1440: return f"{mins//60}h ago"
        return f"{mins//1440}d ago"
    except Exception: return ts[:16]

def bio_efficiency(total_fresh_g, dry_weight_g):
    if dry_weight_g and dry_weight_g > 0:
        return round(total_fresh_g / dry_weight_g * 100, 1)
    return None

def _ok(t):  print(f"[green]OK[/green] {t}") if RICH else print(f"[OK] {t}")
def _err(t): print(f"[red]ERR[/red] {t}") if RICH else print(f"[ERR] {t}")
def _info(t):
    if RICH: console.print(f"[cyan]>[/cyan] {t}")
    else: print(f"  {t}")
def _hdr(t):
    if RICH: console.print(Panel(f"[bold green]{t}[/bold green]", expand=False))
    else: print(f"\n{'='*50}\n  {t}\n{'='*50}")
def _ask(prompt, default=""):
    val = input(f"{prompt}{' ['+default+']' if default else ''}: ").strip()
    return val if val else default


# ── Commands ──────────────────────────────────────────────────────────────────

def cmd_setup(args):
    init_db()
    conn = get_db()
    existing = conn.execute("SELECT * FROM chambers").fetchall()
    if existing:
        for ch in existing: _info(f"  [{ch['id']}] {ch['name']} - {ch['location']}")
        if input("Add another? (y/n): ").strip().lower() != 'y':
            conn.close(); return
    _hdr("Set Up Chamber")
    name     = _ask("Chamber name","SGFC-1")
    location = _ask("Location","Basement")
    for i, ct in enumerate(CHAMBER_TYPES, 1): _info(f"  {i}. {ct}")
    ct_idx   = _ask("Chamber type # (optional)")
    ch_type  = CHAMBER_TYPES[int(ct_idx)-1] if ct_idx and ct_idx.isdigit() and 1 <= int(ct_idx) <= len(CHAMBER_TYPES) else None
    temp     = _ask("Default target temp F","72")
    humidity = _ask("Default target humidity %","90")
    notes    = _ask("Notes (optional)")
    conn.execute("INSERT INTO chambers(name,location,chamber_type,target_temp_f,target_humidity_rh,notes) VALUES(?,?,?,?,?,?)",
                 (name,location,ch_type,float(temp),float(humidity),notes or None))
    conn.commit(); conn.close()
    _ok(f"Chamber '{name}' created.")


def _has_retired_col(conn):
    return "retired_at" in {r[1] for r in conn.execute("PRAGMA table_info(chambers)")}


def active_chambers(conn, columns="*"):
    """Chambers that can take new work (retired_at IS NULL), ordered by id (B-009).

    Use this wherever a chamber is picked for new or current work. History and
    reporting views should keep listing every chamber.
    """
    where = " WHERE retired_at IS NULL" if _has_retired_col(conn) else ""
    return conn.execute(f"SELECT {columns} FROM chambers{where} ORDER BY id").fetchall()


def default_chamber(conn):
    """First active fruiting (non-incubation) chamber (B-010); else the first
    active chamber; else the first chamber of any kind; None if none."""
    chs = active_chambers(conn)
    for ch in chs:
        if not is_incubation(ch):
            return ch
    if chs:
        return chs[0]
    return conn.execute("SELECT * FROM chambers ORDER BY id LIMIT 1").fetchone()


def is_retired(chamber):
    """True if a chamber row (sqlite3.Row or dict) has a retired_at date."""
    try:
        return bool(chamber["retired_at"])
    except (KeyError, IndexError):
        return False


def is_incubation(chamber):
    """True if a chamber row's chamber_type starts with 'incubation', any case
    (B-010). Covers 'Incubation' and the 'Incubation Chamber' list entry."""
    try:
        ctype = chamber["chamber_type"]
    except (KeyError, IndexError):
        return False
    return bool(ctype) and str(ctype).strip().lower().startswith("incubation")


def incubation_chambers(conn):
    """Active incubation chambers, ordered by id (B-010)."""
    return [ch for ch in active_chambers(conn) if is_incubation(ch)]


def fruiting_chambers(conn):
    """Active chambers that are not incubation chambers, ordered by id (B-010)."""
    return [ch for ch in active_chambers(conn) if not is_incubation(ch)]


def location_chamber_sql(alias="b"):
    """SQL for the chamber a batch is physically in (B-010, Paul's rule: the
    stage reflects the location). A colonizing block is in its colonization
    chamber when one is set; every other stage (and a colonizing block with no
    colonization chamber) is in chamber_id."""
    a = f"{alias}." if alias else ""
    return (f"(CASE WHEN {a}status='colonizing' AND {a}colonization_chamber_id IS NOT NULL "
            f"THEN {a}colonization_chamber_id ELSE {a}chamber_id END)")


def _primary_chamber(conn):
    chs = active_chambers(conn) or conn.execute("SELECT * FROM chambers ORDER BY id").fetchall()
    if not chs: _err("No chambers. Run setup."); sys.exit(1)
    if len(chs) == 1: return chs[0]
    for ch in chs: _info(f"  [{ch['id']}] {ch['name']}")
    cid = input("Chamber ID: ").strip()
    ch = conn.execute("SELECT * FROM chambers WHERE id=?",(cid,)).fetchone()
    if not ch: _err("Not found."); sys.exit(1)
    return ch


def cmd_batch_add(args):
    init_db(); conn = get_db()
    all_chambers = active_chambers(conn)
    _hdr("Add Batch")
    _info("Fruiting chamber:")
    chamber = _primary_chamber(conn)
    col_chamber_id = None
    if len(all_chambers) > 1:
        _info("Colonization chamber (Enter to use same as fruiting):")
        for ch in all_chambers: _info(f"  [{ch['id']}] {ch['name']} ({ch['chamber_type'] or 'no type'})")
        col_cid = input("Colonization chamber ID (Enter to skip): ").strip()
        if col_cid and col_cid.isdigit():
            col_ch = conn.execute("SELECT * FROM chambers WHERE id=?", (col_cid,)).fetchone()
            if col_ch: col_chamber_id = col_ch["id"]
    label   = _ask("Batch label","Batch-1")
    species = _ask("Species (required)")
    if not species: _err("Species required."); conn.close(); return
    strain  = _ask("Strain (optional)")
    print("\n-- Substrate --")
    dry_wt  = _ask("Dry substrate weight (g) — required for BE calculation")
    straw   = _ask("Straw %","0"); hwd = _ask("Hardwood %","0")
    bran    = _ask("Bran %","0"); gyp = _ask("Gypsum %","0"); coco = _ask("Coco coir %","0")
    print("\n-- Sterilization --")
    s_meth  = _ask(f"Method ({'/'.join(STERIL_METHODS)})","pressure_cooker")
    s_temp  = _ask("Temp F (optional)"); s_dur = _ask("Duration min (optional)")
    print("\n-- Spawn --")
    sp_type = _ask(f"Spawn type ({'/'.join(SPAWN_TYPES)})","grain")
    sp_str  = _ask("Spawn strain (optional)"); sp_rate = _ask("Spawn rate % (optional)")
    sp_src  = _ask("Source/supplier (optional)"); sp_lot = _ask("Lot # (optional)")
    print("\n-- Status --")
    inoc_dt = _ask("Inoculation date",str(date.today()))
    status  = _ask(f"Status ({'/'.join(STATUSES)})","colonizing")
    notes   = _ask("Notes (optional)")
    conn.execute("""INSERT INTO batches
        (chamber_id,colonization_chamber_id,label,species,strain,dry_weight_g,
         straw_pct,hardwood_pct,bran_pct,gypsum_pct,coco_pct,
         steril_method,steril_temp_f,steril_duration_min,
         inoculation_date,spawn_type,spawn_strain,spawn_rate_pct,spawn_source,spawn_lot,
         status,notes)
        VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (chamber["id"],col_chamber_id,label,species,strain or None,
         float(dry_wt) if dry_wt else None,
         float(straw),float(hwd),float(bran),float(gyp),float(coco),
         s_meth or None,float(s_temp) if s_temp else None,int(s_dur) if s_dur else None,
         inoc_dt,sp_type or None,sp_str or None,
         float(sp_rate) if sp_rate else None,sp_src or None,sp_lot or None,
         status,notes or None))
    conn.execute("UPDATE batches SET targets_source='default' WHERE id=last_insert_rowid()")  # B-008: column defaults 72/90
    conn.commit()
    bid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    conn.close()
    _ok(f"Batch '{label}' added (ID: {bid}).")


def cmd_batch_list(args):
    init_db(); conn = get_db()
    batches = conn.execute("SELECT * FROM batches ORDER BY id").fetchall()
    conn.close()
    if not batches: _info("No batches yet."); return
    _hdr("Batches")
    if RICH:
        t = Table(box=box.ROUNDED, header_style="bold cyan")
        for col in ["ID","Label","Species","Status","Days","Yield (g)","BE %"]: t.add_column(col)
        sc = {"colonizing":"yellow","colonized":"cyan","pinning":"blue","fruiting":"green",
              "resting":"white","done":"dim","contaminated":"red","aborted":"red"}
        for b in batches:
            be = bio_efficiency(b["total_yield_g"],b["dry_weight_g"])
            col = sc.get(b["status"],"white")
            t.add_row(str(b["id"]),b["label"],b["species"],
                      f"[{col}]{b['status']}[/{col}]",
                      str(_days_since(b["inoculation_date"]) or "-"),
                      f"{b['total_yield_g']:.0f}",
                      f"{be:.0f}%" if be else "-")
        console.print(t)
    else:
        fmt = "{:<4} {:<12} {:<18} {:<13} {:<6} {:<10} {}"
        print(fmt.format("ID","Label","Species","Status","Days","Yield(g)","BE%"))
        print("-"*72)
        for b in batches:
            be = bio_efficiency(b["total_yield_g"],b["dry_weight_g"])
            print(fmt.format(b["id"],b["label"],b["species"],b["status"],
                             _days_since(b["inoculation_date"]) or "-",
                             f"{b['total_yield_g']:.0f}",f"{be:.0f}%" if be else "-"))


def cmd_batch_update(args):
    init_db(); conn = get_db()
    b = conn.execute("SELECT * FROM batches WHERE id=?",(args.id,)).fetchone()
    if not b: _err(f"Batch {args.id} not found."); conn.close(); return
    _hdr(f"Update: {b['label']} ({b['species']})")
    status = _ask(f"New status ({'/'.join(STATUSES)})",b["status"])
    updates = {"status":status}; today = str(date.today())
    if status == "colonized" and not b["colonization_end_date"]:
        updates["colonization_end_date"] = _ask("Colonization end date",today)
    if status == "pinning" and not b["first_pin_date"]:
        updates["first_pin_date"] = _ask("First pin date",today)
    if status == "contaminated":
        updates["contamination_flag"] = 1
        updates["contamination_type"] = _ask("Type (trich/wet_rot/bacterial/other)")
    if status == "done" and not b["block_end_date"]:
        updates["block_end_date"] = _ask("Block end date", today)
    if status == "aborted":
        updates["abort_flag"] = 1; updates["abort_date"] = _ask("Abort date",today)
    notes = _ask("Notes (optional)")
    if notes: updates["notes"] = notes
    sql = ", ".join(f"{k}=?" for k in updates)
    conn.execute(f"UPDATE batches SET {sql} WHERE id=?",(*updates.values(),args.id))
    conn.commit(); conn.close()
    _ok(f"Batch {args.id} -> '{status}'.")


def cmd_flush_log(args):
    init_db(); conn = get_db()
    b = conn.execute("SELECT * FROM batches WHERE id=?",(args.batch_id,)).fetchone()
    if not b: _err(f"Batch {args.batch_id} not found."); conn.close(); return
    _hdr(f"Log Flush - {b['label']} ({b['species']})")
    be = bio_efficiency(b["total_yield_g"],b["dry_weight_g"])
    if be: _info(f"Current BE: {be}%  Yield: {b['total_yield_g']:.0f}g")
    flush_num  = int(_ask("Flush number",str(b["total_flushes"]+1)))
    pinning_dt = _ask("Pinning date (optional)")
    harvest_dt = _ask("Harvest date",str(date.today()))
    weight     = _ask("Fresh weight (g)")
    if not weight: _err("Weight required."); conn.close(); return
    quality    = _ask("Quality 1-5 (optional)")
    notes      = _ask("Notes (optional)")
    w = float(weight)
    conn.execute("INSERT INTO flushes(batch_id,flush_number,pinning_date,harvest_date,fresh_weight_g,quality_rating,notes) VALUES(?,?,?,?,?,?,?)",
                 (args.batch_id,flush_num,pinning_dt or None,harvest_dt,w,int(quality) if quality else None,notes or None))
    conn.execute("UPDATE batches SET total_flushes=?,total_yield_g=total_yield_g+?,status='resting' WHERE id=?",
                 (flush_num,w,args.batch_id))
    conn.commit()
    new_be = bio_efficiency(b["total_yield_g"]+w,b["dry_weight_g"])
    conn.close()
    _ok(f"Flush #{flush_num}: {w:.0f}g" + (f"  New BE: {new_be}%" if new_be else ""))


def cmd_flush_list(args):
    init_db(); conn = get_db()
    bid = getattr(args,"batch_id",None)
    q = ("SELECT f.*,b.label,b.species FROM flushes f JOIN batches b ON f.batch_id=b.id WHERE f.batch_id=? ORDER BY f.flush_number"
         if bid else
         "SELECT f.*,b.label,b.species FROM flushes f JOIN batches b ON f.batch_id=b.id ORDER BY f.created_at DESC LIMIT 40")
    rows = conn.execute(q,(bid,) if bid else ()).fetchall()
    conn.close()
    if not rows: _info("No flushes yet."); return
    _hdr("Flush Log")
    if RICH:
        t = Table(box=box.SIMPLE, header_style="bold cyan")
        for col in ["Date","Batch","Species","Flush","Weight(g)","Quality","Notes"]: t.add_column(col)
        for r in rows:
            q_str = f"[green]{'*'*r['quality_rating']}[/green]" if r["quality_rating"] else "-"
            t.add_row((r["harvest_date"] or "")[:10],r["label"],r["species"],
                      f"#{r['flush_number']}",f"{r['fresh_weight_g']:.0f}",q_str,r["notes"] or "")
        console.print(t)
    else:
        fmt = "{:<12} {:<12} {:<16} {:<7} {:<10} {:<8} {}"
        print(fmt.format("Date","Batch","Species","Flush","Weight(g)","Quality","Notes"))
        print("-"*72)
        for r in rows:
            print(fmt.format((r["harvest_date"] or "")[:10],r["label"],r["species"],
                             f"#{r['flush_number']}",f"{r['fresh_weight_g']:.0f}",
                             str(r["quality_rating"]) if r["quality_rating"] else "-",r["notes"] or ""))


def cmd_env_log(args):
    init_db(); conn = get_db(); chamber = _primary_chamber(conn)
    _hdr(f"Log Environment - {chamber['name']}")
    active_batch = conn.execute(
        "SELECT * FROM batches WHERE chamber_id=? AND status NOT IN ('retired','aborted','contaminated') ORDER BY id DESC LIMIT 1",
        (chamber["id"],)).fetchone()
    # B-014: a target may be NULL (no target); show "-" and skip that check.
    def _tgt(v, unit):
        return f"{v}{unit}" if v is not None else "-"
    if active_batch:
        _info(f"Active batch: {active_batch['label']} ({active_batch['species']}) — Targets: "
              f"{_tgt(active_batch['target_temp_f'], 'F')} | {_tgt(active_batch['target_humidity_rh'], '% RH')}")
        target_temp = active_batch["target_temp_f"]
    else:
        _info(f"Chamber defaults — Targets: {_tgt(chamber['target_temp_f'], 'F')} | "
              f"{_tgt(chamber['target_humidity_rh'], '% RH')}")
        target_temp = chamber["target_temp_f"]
    phase    = _ask("Phase (colonization/fruiting/ambient)","fruiting")
    temp     = _ask("Temperature F")
    humidity = _ask("Humidity % RH")
    if not temp or not humidity: _err("Temp and humidity required."); conn.close(); return
    co2      = _ask("CO2 ppm (optional)")
    fae      = _ask("FAE fan cycles/day (optional)")
    light    = _ask("Light hours (optional)")
    misting  = _ask("Misting count (optional)")
    notes    = _ask("Notes (optional)")
    # B-019: write local time explicitly; the column default is UTC.
    conn.execute("INSERT INTO environment_logs(chamber_id,logged_at,phase,temp_f,humidity_rh,co2_ppm,fae_fan_cycles_day,light_hours,misting_count,notes) VALUES(?,?,?,?,?,?,?,?,?,?)",
                 (chamber["id"],datetime.now().strftime("%Y-%m-%d %H:%M:%S"),phase,float(temp),float(humidity),
                  float(co2) if co2 else None,int(fae) if fae else None,
                  float(light) if light else None,int(misting) if misting else None,notes or None))
    conn.commit(); conn.close()
    temp_ok = target_temp is None or abs(float(temp)-float(target_temp)) <= 3
    hum_ok  = float(humidity) >= 80
    _ok(f"Logged {float(temp):.1f}F / {float(humidity):.0f}% RH"
        +(" [CHECK TEMP]" if not temp_ok else "")+(" [HUM LOW]" if not hum_ok else ""))


def cmd_env_history(args):
    init_db(); conn = get_db(); chamber = _primary_chamber(conn)
    limit = getattr(args,"limit",20) or 20
    logs = conn.execute("SELECT * FROM environment_logs WHERE chamber_id=? ORDER BY logged_at DESC LIMIT ?",
                        (chamber["id"],limit)).fetchall()
    conn.close()
    if not logs: _info("No env logs yet."); return
    _hdr(f"Environment History - {chamber['name']} (last {limit})")
    if RICH:
        t = Table(box=box.SIMPLE, header_style="bold cyan")
        for col in ["Timestamp","Phase","Temp F","Hum %","CO2","FAE","Light h","Notes"]: t.add_column(col)
        for l in logs:
            t.add_row(l["logged_at"][:16],l["phase"] or "-",
                      str(l["temp_f"]) if l["temp_f"] else "-",
                      str(l["humidity_rh"]) if l["humidity_rh"] else "-",
                      str(l["co2_ppm"]) if l["co2_ppm"] else "-",
                      str(l["fae_fan_cycles_day"]) if l["fae_fan_cycles_day"] else "-",
                      str(l["light_hours"]) if l["light_hours"] else "-",
                      l["notes"] or "")
        console.print(t)
    else:
        fmt = "{:<18} {:<12} {:<8} {:<7} {:<6} {:<5} {:<8} {}"
        print(fmt.format("Timestamp","Phase","Temp F","Hum %","CO2","FAE","Light h","Notes"))
        print("-"*78)
        for l in logs:
            print(fmt.format(l["logged_at"][:16],l["phase"] or "-",
                             l["temp_f"] or "-",l["humidity_rh"] or "-",
                             l["co2_ppm"] or "-",l["fae_fan_cycles_day"] or "-",
                             l["light_hours"] or "-",l["notes"] or ""))


def cmd_status(args):
    init_db(); conn = get_db()
    chambers = conn.execute("SELECT * FROM chambers").fetchall()
    if not chambers: _err("No setup. Run: python mushroom_tracker.py setup"); conn.close(); return
    for ch in chambers:
        _hdr(f"Dashboard - {ch['name']} ({ch['location']})")
        latest = conn.execute("SELECT * FROM environment_logs WHERE chamber_id=? ORDER BY logged_at DESC LIMIT 1",(ch["id"],)).fetchone()
        if latest:
            _info(f"Last env ({_time_ago(latest['logged_at'])}): {latest['temp_f']}F  {latest['humidity_rh']}% RH  phase={latest['phase'] or '?'}")
        # B-010: by location, so a colonizing block with chamber_id NULL shows under its incubation chamber.
        batches = conn.execute(f"SELECT * FROM batches WHERE {location_chamber_sql('')}=? ORDER BY id",(ch["id"],)).fetchall()
        _info(f"\nBatches ({len(batches)}):")
        for b in batches:
            be = bio_efficiency(b["total_yield_g"],b["dry_weight_g"])
            days = _days_since(b["inoculation_date"])
            _info(f"  [{b['id']}] {b['label']} - {b['species']} | {b['status']}"
                  +(f" | Day {days}" if days else "")
                  +f" | {b['total_flushes']} flush(es) {b['total_yield_g']:.0f}g"
                  +(f" | BE: {be}%" if be else ""))
    conn.close()


def cmd_report(args):
    init_db(); conn = get_db()
    batches = conn.execute("SELECT * FROM batches").fetchall()
    if not batches: _info("No batches yet."); conn.close(); return
    _hdr("Performance Report")
    total_yield = sum(b["total_yield_g"] for b in batches)
    active = sum(1 for b in batches if b["status"] not in ("done","contaminated","aborted"))
    _info(f"Batches: {len(batches)} total | {active} active | Yield: {total_yield:.0f}g")
    sorted_b = sorted(batches, key=lambda b: (bio_efficiency(b["total_yield_g"],b["dry_weight_g"]) or -1), reverse=True)
    if RICH:
        t = Table(title="BE Ranking", box=box.ROUNDED, header_style="bold cyan")
        for col in ["Label","Species","Dry Wt(g)","Yield(g)","BE %","Status"]: t.add_column(col)
        for b in sorted_b:
            be = bio_efficiency(b["total_yield_g"],b["dry_weight_g"])
            col = "green" if (be or 0)>=60 else ("yellow" if (be or 0)>=30 else "red")
            t.add_row(b["label"],b["species"],
                      f"{b['dry_weight_g']:.0f}" if b["dry_weight_g"] else "-",
                      f"{b['total_yield_g']:.0f}",
                      f"[{col}]{be:.0f}%[/{col}]" if be else "-",
                      b["status"])
        console.print(t)
    else:
        fmt = "{:<12} {:<18} {:<10} {:<10} {:<8} {}"
        print(fmt.format("Label","Species","DryWt(g)","Yield(g)","BE%","Status"))
        print("-"*68)
        for b in sorted_b:
            be = bio_efficiency(b["total_yield_g"],b["dry_weight_g"])
            print(fmt.format(b["label"],b["species"],
                             f"{b['dry_weight_g']:.0f}" if b["dry_weight_g"] else "-",
                             f"{b['total_yield_g']:.0f}",
                             f"{be:.0f}%" if be else "-",b["status"]))
    conn.close()


# ── Entry ─────────────────────────────────────────────────────────────────────

def main():
    p = argparse.ArgumentParser(description="Mushroom Tracker CLI v2")
    sub = p.add_subparsers(dest="command")
    sub.add_parser("setup"); sub.add_parser("status"); sub.add_parser("report")
    bp = sub.add_parser("batch"); bs = bp.add_subparsers(dest="subcommand")
    bs.add_parser("add"); bs.add_parser("list")
    u = bs.add_parser("update"); u.add_argument("id",type=int)
    fp = sub.add_parser("flush"); fs = fp.add_subparsers(dest="subcommand")
    fl = fs.add_parser("log"); fl.add_argument("batch_id",type=int)
    fls = fs.add_parser("list"); fls.add_argument("batch_id",type=int,nargs="?")
    ep = sub.add_parser("env"); es = ep.add_subparsers(dest="subcommand")
    es.add_parser("log")
    eh = es.add_parser("history"); eh.add_argument("--limit",type=int,default=20)
    # Legacy aliases
    blk = sub.add_parser("block"); blks = blk.add_subparsers(dest="subcommand")
    blks.add_parser("add"); blks.add_parser("list")
    bu = blks.add_parser("update"); bu.add_argument("id",type=int)
    hp = sub.add_parser("harvest"); hs = hp.add_subparsers(dest="subcommand")
    hl = hs.add_parser("log"); hl.add_argument("block_id",type=int)

    args = p.parse_args()
    cmd = args.command; sub_ = getattr(args,"subcommand",None)
    if cmd == "block": cmd = "batch"
    if cmd == "harvest":
        cmd = "flush"; sub_ = "log"
        if hasattr(args,"block_id"): args.batch_id = args.block_id

    dispatch = {
        ("setup",None):cmd_setup, ("status",None):cmd_status, ("report",None):cmd_report,
        ("batch","add"):cmd_batch_add, ("batch","list"):cmd_batch_list, ("batch","update"):cmd_batch_update,
        ("flush","log"):cmd_flush_log, ("flush","list"):cmd_flush_list,
        ("env","log"):cmd_env_log, ("env","history"):cmd_env_history,
    }
    fn = dispatch.get((cmd,sub_))
    if fn: fn(args)
    else: p.print_help()


if __name__ == "__main__":
    main()
