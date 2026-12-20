"""Apply a reviewed YAML change set to the tracker database.

Usage:
    python tools/apply_changeset.py <changeset.yaml> [--db PATH] [--dry-run] [--backup-dir PATH]

The change set holds structured ops only (insert, update, delete, upsert,
dedupe); there is no raw SQL op. Table and column names must exist in the target DB and
every value is bound as a parameter. A real run first backs the DB up with the
sqlite3 backup API, then applies all ops in one transaction and rolls back if
any op touches a different number of rows than its expect_rows.

dedupe removes exact copies: `- op: dedupe`, `table: t`, `key: id`,
`expect_rows: n`, optional `where:`. Two rows are copies when every column of
the table except `key` is equal under IS (so NULL matches NULL); the columns
are read from the schema at run time and cannot be chosen by the change set.
In each set of copies the row with the lowest key is kept. `key` must be the
table's single-column primary key.

The backup dir defaults to $MUSHROOM_OPS_DIR/backups; with neither
--backup-dir nor MUSHROOM_OPS_DIR set, a real run refuses to start.
"""
import argparse
import datetime as dt
import os
import re
import sqlite3
import sys
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB = REPO_ROOT / "mushroom_data.db"
OPS = ("insert", "update", "delete", "upsert", "dedupe")
REQUIRED = ("id", "approval", "author", "created", "description", "ops")


class ChangesetError(Exception):
    pass


def code_schema_version():
    sys.path.insert(0, str(REPO_ROOT))
    import mushroom_tracker
    return str(mushroom_tracker.SCHEMA_VERSION)


def _scalar(v, where):
    if isinstance(v, bool):
        return int(v)
    if isinstance(v, (dt.date, dt.datetime)):
        return v.isoformat()
    if v is None or isinstance(v, (str, int, float)):
        return v
    raise ChangesetError(f"{where}: value must be a scalar, got {type(v).__name__}")


def load(path):
    try:
        with open(path, encoding="utf-8") as f:
            cs = yaml.safe_load(f)
    except (OSError, yaml.YAMLError) as e:
        raise ChangesetError(f"cannot read change set: {e}")
    if not isinstance(cs, dict):
        raise ChangesetError("change set must be a mapping")
    missing = [k for k in REQUIRED if cs.get(k) in (None, "", [])]
    if missing:
        raise ChangesetError(f"missing required field(s): {', '.join(missing)}")
    if not re.fullmatch(r"[A-Za-z0-9._-]+", str(cs["id"])):
        raise ChangesetError("id may only contain letters, digits, '.', '_' and '-'")
    if not re.fullmatch(r"A-\d+", str(cs["approval"])):
        raise ChangesetError("approval must be an approvals.md id like A-0021")
    if not isinstance(cs["ops"], list):
        raise ChangesetError("ops must be a list")
    return cs


def schema(conn):
    tables = {}
    for (name,) in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"):
        cols = conn.execute(f'PRAGMA table_info("{name}")').fetchall()
        tables[name] = {"cols": [c[1] for c in cols],
                        "pk": [c[1] for c in sorted(cols, key=lambda c: c[5]) if c[5]]}
    return tables


def build(op, i, tables):
    """Validate one op against the schema; return (sql, params, count_sql, count_params)."""
    w = f"op {i + 1}"
    if not isinstance(op, dict):
        raise ChangesetError(f"{w}: must be a mapping")
    kind, table = op.get("op"), op.get("table")
    if kind not in OPS:
        raise ChangesetError(f"{w}: unknown op {kind!r} (allowed: {', '.join(OPS)})")
    if table not in tables:
        raise ChangesetError(f"{w}: unknown table {table!r}")
    exp = op.get("expect_rows")
    if not isinstance(exp, int) or isinstance(exp, bool) or exp < 0:
        raise ChangesetError(f"{w}: expect_rows must be a non-negative integer")
    extra = set(op) - {"op", "table", "where", "values", "expect_rows", "all", "key"}
    if "key" in op and kind != "dedupe":
        extra.add("key")
    if extra:
        raise ChangesetError(f"{w}: unknown key(s) {sorted(extra)}")
    cols = tables[table]["cols"]

    def checked(name):
        d = op.get(name)
        if not isinstance(d, dict) or not d:
            raise ChangesetError(f"{w}: {name} must be a non-empty mapping")
        for c in d:
            if c not in cols:
                raise ChangesetError(f"{w}: unknown column {table}.{c}")
        return {c: _scalar(v, f"{w} {name}.{c}") for c, v in d.items()}

    q = lambda c: f'"{c}"'
    if kind == "dedupe":
        return _dedupe(op, w, table, tables[table], checked, q)
    if kind in ("insert", "upsert"):
        if "where" in op or "all" in op:
            raise ChangesetError(f"{w}: {kind} takes values, not where/all")
        vals = checked("values")
        sql = (f'INSERT INTO "{table}" ({", ".join(map(q, vals))}) '
               f'VALUES ({", ".join("?" * len(vals))})')
        if kind == "upsert":
            pk = tables[table]["pk"]
            rest = [c for c in vals if c not in pk]
            if not pk or any(c not in vals for c in pk) or not rest:
                raise ChangesetError(f"{w}: upsert needs every primary key column {pk} and one other column")
            sql += (f' ON CONFLICT ({", ".join(map(q, pk))}) DO UPDATE SET '
                    + ", ".join(f"{q(c)}=excluded.{q(c)}" for c in rest))
        return sql, list(vals.values()), None, None

    if kind == "update" and "all" in op:
        raise ChangesetError(f"{w}: all is only allowed on delete")
    if op.get("all") is True and kind == "delete":
        if "where" in op:
            raise ChangesetError(f"{w}: use either where or all: true, not both")
        cond, wp = "1=1", []
    elif "all" in op:
        raise ChangesetError(f"{w}: all must be true when given")
    else:
        where = checked("where")
        cond = " AND ".join(f"{q(c)} IS ?" for c in where)
        wp = list(where.values())
    count = (f'SELECT COUNT(*) FROM "{table}" WHERE {cond}', wp)
    if kind == "delete":
        return f'DELETE FROM "{table}" WHERE {cond}', wp, *count
    vals = checked("values")
    sets = ", ".join(f"{q(c)}=?" for c in vals)
    return f'UPDATE "{table}" SET {sets} WHERE {cond}', list(vals.values()) + wp, *count


def _dedupe(op, w, table, info, checked, q):
    """Delete rows that equal a lower-key row in every column but the key.

    GROUP BY puts NULLs in one group, which matches IS; COLLATE BINARY keeps
    text comparison exact even on a NOCASE column. The count and the delete
    share one condition, so the dry run and expect_rows see the same rows.
    """
    if "values" in op or "all" in op:
        raise ChangesetError(f"{w}: dedupe takes key and optional where, not values/all")
    key = op.get("key")
    if not isinstance(key, str) or key not in info["cols"]:
        raise ChangesetError(f"{w}: key must be an existing column of {table}, got {key!r}")
    if info["pk"] != [key]:
        raise ChangesetError(f"{w}: key must be the single-column primary key of {table} "
                             f"(primary key is {info['pk'] or 'none'})")
    compare = [c for c in info["cols"] if c != key]
    if not compare:
        raise ChangesetError(f"{w}: {table} has no columns to compare besides {key}")
    if "where" in op:
        where = checked("where")
        scope = " AND ".join(f"{q(c)} IS ?" for c in where)
        wp = list(where.values())
    else:
        scope, wp = "1=1", []
    group = ", ".join(f"{q(c)} COLLATE BINARY" for c in compare)
    cond = (f"({scope}) AND {q(key)} IS NOT NULL AND {q(key)} NOT IN "
            f'(SELECT MIN({q(key)}) FROM "{table}" WHERE ({scope}) AND {q(key)} IS NOT NULL '
            f"GROUP BY {group})")
    params = wp + wp
    return (f'DELETE FROM "{table}" WHERE {cond}', params,
            f'SELECT COUNT(*) FROM "{table}" WHERE {cond}', params)


def backup(conn, backup_dir, cs_id):
    backup_dir = Path(backup_dir)
    backup_dir.mkdir(parents=True, exist_ok=True)
    stem = f"mushroom_data-{dt.datetime.now():%Y-%m-%d-%H%M}-pre-{cs_id}"
    path, n = backup_dir / f"{stem}.db", 1
    while path.exists():
        n += 1
        path = backup_dir / f"{stem}-{n}.db"
    dst = sqlite3.connect(path)
    try:
        conn.backup(dst)
        dst.execute("PRAGMA journal_mode=DELETE")
        result = dst.execute("PRAGMA integrity_check").fetchone()[0]
    finally:
        dst.close()
    if result != "ok":
        raise ChangesetError(f"backup failed integrity_check ({result}): {path}")
    return path


def run(changeset, db=DEFAULT_DB, dry_run=False, backup_dir=None, out=print):
    """Return 0 on success, 1 on a row-count mismatch or error during apply."""
    cs = load(changeset)
    db = Path(db)
    if not db.exists():
        raise ChangesetError(f"database not found: {db}")
    ro = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
    try:
        tables = schema(ro)
        row = ro.execute("SELECT value FROM _meta WHERE key='schema_version'").fetchone() \
            if "_meta" in tables else None
        db_ver, code_ver = (row[0] if row else None), code_schema_version()
        if db_ver != code_ver or str(cs.get("schema_version", db_ver)) != str(db_ver):
            raise ChangesetError(f"schema mismatch: db={db_ver} code={code_ver} "
                                 f"changeset={cs.get('schema_version', '-')}")
        built = [build(op, i, tables) for i, op in enumerate(cs["ops"])]
        if dry_run:
            bad = 0
            for i, (op, b) in enumerate(zip(cs["ops"], built)):
                n = ro.execute(b[2], b[3]).fetchone()[0] if b[2] else 1
                ok = n == op["expect_rows"]
                bad += not ok
                out(f"op {i + 1} {op['op']} {op['table']}: would touch {n}, "
                    f"expect {op['expect_rows']} {'ok' if ok else 'MISMATCH'}")
            out(f"dry run {cs['id']}: {len(built)} ops, {bad} mismatches, nothing written")
            return 1 if bad else 0
    finally:
        ro.close()

    if backup_dir is None:
        ops_dir = os.environ.get("MUSHROOM_OPS_DIR")
        if not ops_dir:
            raise ChangesetError("set MUSHROOM_OPS_DIR or pass --backup-dir")
        backup_dir = Path(ops_dir) / "backups"
    conn = sqlite3.connect(db, timeout=10, isolation_level=None)
    try:
        conn.execute("PRAGMA busy_timeout=5000")
        version = conn.execute("PRAGMA data_version").fetchone()[0]
        bpath = backup(conn, backup_dir, cs["id"])
        out(f"backup: {bpath}")
        conn.execute("BEGIN IMMEDIATE")
        if conn.execute("PRAGMA data_version").fetchone()[0] != version:
            conn.execute("ROLLBACK")
            raise ChangesetError("database changed while backing up; run again")
        total = 0
        for i, (op, (sql, params, _, _)) in enumerate(zip(cs["ops"], built)):
            n = conn.execute(sql, params).rowcount
            if n != op["expect_rows"]:
                conn.execute("ROLLBACK")
                out(f"op {i + 1} {op['op']} {op['table']}: touched {n}, expected "
                    f"{op['expect_rows']}; rolled back, nothing applied")
                _log(backup_dir, cs, f"ROLLBACK at op {i + 1}", bpath)
                return 1
            total += n
            out(f"op {i + 1} {op['op']} {op['table']}: {n} rows")
        conn.execute("COMMIT")
    except sqlite3.Error as e:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        out(f"error: {e}; rolled back, nothing applied")
        return 1
    finally:
        conn.close()
    _log(backup_dir, cs, f"applied {len(built)} ops, {total} rows", bpath)
    out(f"applied {cs['id']} ({cs['approval']}): {len(built)} ops, {total} rows")
    return 0


def _log(backup_dir, cs, outcome, bpath):
    line = (f"{dt.datetime.now().isoformat(timespec='seconds')}\t{cs['id']}\t"
            f"{cs['approval']}\t{outcome}\t{Path(bpath).name}\n")
    with open(Path(backup_dir) / "changeset.log", "a", encoding="utf-8") as f:
        f.write(line)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("changeset")
    p.add_argument("--db", default=str(DEFAULT_DB))
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--backup-dir")
    a = p.parse_args(argv)
    try:
        return run(a.changeset, a.db, a.dry_run, a.backup_dir)
    except ChangesetError as e:
        print(f"refused: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
