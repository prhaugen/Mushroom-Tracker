"""
Mushroom Tracker Web App v2
Run: python mushroom_app.py  →  http://localhost:5000
"""
from flask import Flask, render_template, request, redirect, url_for, flash, jsonify, session
import sqlite3, json, os, csv, io, re, uuid, threading
import anthropic as _anthropic
from pathlib import Path
from datetime import datetime, date, timedelta
import sys

# B-018: "python mushroom_app.py" loads this file as __main__. Register it under
# its own name too, so a later "import mushroom_app" (scheduler jobs in
# mushroom_agent) reuses this module instead of running it a second time.
if __name__ == '__main__':
    sys.modules.setdefault('mushroom_app', sys.modules[__name__])

try:
    sys.path.insert(0, r"C:\Projects\AI API Usage Tracker")
    from api_usage_tracker import log_from_anthropic_response as _log_anthropic
    _TRACKER_AVAILABLE = True
except Exception:
    _TRACKER_AVAILABLE = False

sys.path.insert(0, str(Path(__file__).parent))
import mushroom_tracker as _mt
from roadmap_gates import evaluate_gates
from agent_config import SPECIES_TIMELINES, DEFAULT_TIMELINE
from mushroom_tracker import (init_db, bio_efficiency,
                               STATUSES, LIFECYCLE, SPAWN_TYPES,
                               STERIL_METHODS, DESTINATIONS, CHAMBER_TYPES, CUT_TYPES,
                               SPECIES, next_batch_label, get_all_species,
                               get_substrate_other_options, get_spawn_source_options,
                               active_chambers, default_chamber, is_retired,
                               fruiting_chambers, location_chamber_sql, is_incubation)

app = Flask(__name__)
app.secret_key = 'sgfc-mushroom-v2-2026'
from quick_entry import bp as _quick_bp  # B-005 quick entry
from species_targets import SPECIES_DB_COLUMNS, resolve_targets  # B-014
from species_targets import match_name, normalized_keys  # B-012: one species matcher
from species_targets import (timeline_index, timeline_for,  # B-017: species_db fallback
                             species_db_rows, clear_species_db_cache)
app.register_blueprint(_quick_bp)
from labels import bp as _labels_bp  # B-026 printable labels
import labels as _labels             # B-033 reprint prompt
from reminders import reminders_due as _reminders_due   # B-034 dated reminders
app.register_blueprint(_labels_bp)
import kiosk_api as _kiosk_api  # B-032 grow-room kiosk API
app.register_blueprint(_kiosk_api.bp)

# B-012: keyed by species_targets.normalize(name), so the batch form's JS (which
# normalises the same way) and the server agree on "Lion's Mane" -> 'lions mane'.
# Includes agent_config.SPECIES_ALIASES ("Lion's Pride" -> the lions mane entry).
_SPECIES_TIMELINES_N = timeline_index()


def _species_defaults(v):
    """Batch-page / form defaults (midpoints and ranges) from a timeline-shaped dict."""
    return {
        'temp':        round((v['fruiting_temp_f'][0]      + v['fruiting_temp_f'][1])      / 2, 1),
        'humidity':    round((v['fruiting_humidity_rh'][0] + v['fruiting_humidity_rh'][1]) / 2, 1),
        'temp_lo':     v['fruiting_temp_f'][0],
        'temp_hi':     v['fruiting_temp_f'][1],
        'humidity_lo': v['fruiting_humidity_rh'][0],
        'humidity_hi': v['fruiting_humidity_rh'][1],
        'co2_lo':      v['fruiting_co2_ppm'][0],
        'co2_hi':      v['fruiting_co2_ppm'][1],
    }


_SPECIES_DEFAULTS = {sp: _species_defaults(v) for sp, v in _SPECIES_TIMELINES_N.items()}


def _lookup_species_defaults(species_name: str | None, conn=None):
    """Species defaults by name via species_targets.match_name (B-012): normalised
    (case, apostrophes, spaces), exact then word-match, e.g. 'Velvet Pioppino' ->
    'pioppino', "Lion's Mane" -> 'lions mane'. B-017: with conn, a species not in
    SPECIES_TIMELINES uses its species_db ranges (missing ones from DEFAULT_TIMELINE).
    None when nothing matches."""
    tl, source, key = timeline_for(species_name, species_db_rows(conn) if conn is not None else ())
    if source == 'agent_config':
        return _SPECIES_DEFAULTS[key]
    if source == 'species_db':
        return _species_defaults(tl)
    return None


def _lookup_timeline(species_name: str | None, conn=None):
    """Same matcher as _lookup_species_defaults but returns a timeline dict, falling
    back to DEFAULT_TIMELINE rather than None. B-017: with conn, a species not in
    SPECIES_TIMELINES uses its species_db temp / RH ranges first (per field)."""
    return timeline_for(species_name, species_db_rows(conn) if conn is not None else ())[0]

DB_PATH_PROD    = Path(__file__).parent / "mushroom_data.db"
DB_PATH_SANDBOX = Path(__file__).parent / "mushroom_data_sandbox.db"

# B-032: the kiosk API always uses production; lambdas so tests can patch the path.
_kiosk_api.configure(prod_db=lambda: DB_PATH_PROD,
                     harvest_forecast=lambda conn: _build_harvest_forecast(conn),
                     timeline=lambda species, conn: _lookup_timeline(species, conn))


def active_db_path():
    """Return the DB path for the current session (prod or sandbox)."""
    try:
        return DB_PATH_SANDBOX if session.get('db_mode') == 'sandbox' else DB_PATH_PROD
    except RuntimeError:
        return DB_PATH_PROD


def get_db():
    conn = sqlite3.connect(str(active_db_path()), timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


@app.before_request
def _sync_db_path():
    """Keep mushroom_tracker.DB_PATH in sync so init_db() hits the right file."""
    _mt.DB_PATH = active_db_path()


@app.context_processor
def _inject_db_mode():
    try:
        return {'db_mode': session.get('db_mode', 'prod')}
    except RuntimeError:
        return {'db_mode': 'prod'}


@app.route('/switch-db/<mode>')
def switch_db(mode):
    if mode == 'sandbox':
        session['db_mode'] = 'sandbox'
        _mt.DB_PATH = DB_PATH_SANDBOX
        _mt.init_db()
        flash('Switched to SANDBOX database. Changes here won\'t affect production.', 'warning')
    elif mode == 'prod':
        session['db_mode'] = 'prod'
        flash('Switched to PRODUCTION database.', 'success')
    return redirect(request.referrer or url_for('dashboard'))


def days_since(date_str):
    if not date_str: return None
    try: return (date.today() - datetime.strptime(date_str[:10], "%Y-%m-%d").date()).days
    except Exception: return None


def time_ago(ts_str):
    if not ts_str: return "never"
    try:
        delta = datetime.now() - datetime.strptime(ts_str[:19], "%Y-%m-%d %H:%M:%S")
        m = int(delta.total_seconds() / 60)
        if m < 1: return "just now"
        if m < 60: return f"{m}m ago"
        if m < 1440: return f"{m//60}h ago"
        return f"{delta.days}d ago"
    except Exception: return str(ts_str)[:16]


def get_primary_chamber():
    """First active chamber, else any chamber (B-009), else None."""
    conn = get_db()
    ch = default_chamber(conn)
    conn.close()
    return ch


@app.context_processor
def ctx():
    conn = get_db()
    all_species = get_all_species(conn)
    substrate_other_opts = get_substrate_other_options(conn)
    spawn_source_opts = get_spawn_source_options(conn)
    conn.close()
    return dict(days_since=days_since, time_ago=time_ago, today=str(date.today()),
                now=datetime.now, bio_efficiency=bio_efficiency,
                STATUSES=STATUSES, LIFECYCLE=LIFECYCLE,
                SPAWN_TYPES=SPAWN_TYPES, STERIL_METHODS=STERIL_METHODS,
                DESTINATIONS=DESTINATIONS, SPECIES=all_species,
                SUBSTRATE_OTHER_OPTIONS=substrate_other_opts,
                SPAWN_SOURCE_OPTIONS=spawn_source_opts)


# ── Legacy redirects ──────────────────────────────────────────────────────────
@app.route('/blocks')
def _redir_blocks(): return redirect(url_for('batches'))
@app.route('/block/add')
def _redir_block_add(): return redirect(url_for('batch_add'))
@app.route('/block/<int:bid>')
def _redir_block(bid): return redirect(url_for('batch_detail', batch_id=bid))
@app.route('/harvest/log/<int:bid>')
def _redir_harvest(bid): return redirect(url_for('flush_add', batch_id=bid))


# ── Dashboard ─────────────────────────────────────────────────────────────────
@app.route('/')
def dashboard():
    init_db()
    conn = get_db()
    # B-009: pills list active chambers only. An explicit ?chamber_id= of a
    # retired chamber still renders (history), it just isn't offered as a pill.
    all_chambers = [dict(c) for c in active_chambers(conn)]
    requested_id = request.args.get('chamber_id', type=int)
    chamber = None
    if requested_id is not None:
        row = conn.execute("SELECT * FROM chambers WHERE id=?", (requested_id,)).fetchone()
        chamber = dict(row) if row else None
    if chamber is None:
        row = default_chamber(conn)
        if row is None:
            conn.close(); return redirect(url_for('setup'))
        chamber = dict(row)

    latest_env = conn.execute(
        "SELECT * FROM environment_logs WHERE chamber_id=? ORDER BY logged_at DESC LIMIT 1",
        (chamber['id'],)).fetchone()
    # B-010: open batches by location, so a colonizing block (chamber_id NULL,
    # colonization_chamber_id = the incubator) shows under its incubation chamber.
    batches = conn.execute(f"""
        SELECT * FROM batches
        WHERE {location_chamber_sql('')}=? AND status NOT IN ('done','contaminated','aborted')
        ORDER BY id
    """, (chamber['id'],)).fetchall()
    recent_flushes = conn.execute("""
        SELECT f.*, b.label, b.species FROM flushes f
        JOIN batches b ON f.batch_id=b.id
        WHERE b.chamber_id=?
        ORDER BY f.created_at DESC LIMIT 6
    """, (chamber['id'],)).fetchall()

    total_yield  = conn.execute(
        "SELECT COALESCE(SUM(total_yield_g),0) FROM batches WHERE chamber_id=?",
        (chamber['id'],)).fetchone()[0]
    active_count = sum(1 for b in batches if b['status'] not in ('done','contaminated','aborted'))
    env_count    = conn.execute(
        "SELECT COUNT(*) FROM environment_logs WHERE chamber_id=?", (chamber['id'],)).fetchone()[0]
    first_inoc   = min((b['inoculation_date'] for b in batches if b['inoculation_date']), default=None)
    days_running = days_since(first_inoc)

    be_list = [bio_efficiency(b['total_yield_g'], b['dry_weight_g'])
               for b in batches if b['dry_weight_g']]
    avg_be = round(sum(be_list)/len(be_list), 1) if be_list else None

    harvest_forecast = _build_harvest_forecast(conn, chamber_id=chamber['id'])

    chamber_lights = conn.execute("""
        SELECT d.*, s.on_time, s.off_time, s.enabled AS sched_enabled
        FROM govee_devices d
        LEFT JOIN light_schedules s ON s.device_id = d.device_id
        WHERE d.chamber_id = ? AND d.device_type IN ('light','switch') AND d.enabled = 1
        ORDER BY d.device_name
    """, (chamber['id'],)).fetchall()

    conn.close()
    return render_template('dashboard.html',
        chamber=chamber, all_chambers=all_chambers,
        latest_env=latest_env, batches=batches,
        recent_flushes=recent_flushes, total_yield=total_yield,
        active_count=active_count, env_count=env_count,
        days_running=days_running, avg_be=avg_be,
        harvest_forecast=harvest_forecast,
        chamber_lights=chamber_lights,
        reminders=_reminders_due())   # B-034


# ── Setup ─────────────────────────────────────────────────────────────────────
@app.route('/setup', methods=['GET','POST'])
def setup():
    init_db()
    if request.method == 'POST':
        conn = get_db()
        conn.execute(
            "INSERT INTO chambers(name,location,chamber_type,target_temp_f,target_humidity_rh,notes) VALUES(?,?,?,?,?,?)",
            (request.form.get('name') or 'SGFC-1',
             request.form.get('location') or 'Basement',
             request.form.get('chamber_type') or None,
             _form_float(request.form, 'target_temp'),       # B-014: blank = no target
             _form_float(request.form, 'target_humidity'),
             request.form.get('notes') or None))
        conn.commit(); conn.close()
        flash('Chamber created — add your first batch to get started.', 'success')
        return redirect(url_for('dashboard'))
    return render_template('setup.html', chamber_types=CHAMBER_TYPES)


# ── Label API ─────────────────────────────────────────────────────────────────
@app.route('/api/next-label')
def api_next_label():
    species = request.args.get('species', '').strip()
    if not species:
        return jsonify({'label': ''})
    conn = get_db()
    label = next_batch_label(conn, species)
    conn.close()
    return jsonify({'label': label})


# ── Chamber Suggestion API ────────────────────────────────────────────────────
def _chamber_env_24h(conn, chamber_id, now=None):
    """Average temp/RH, count and last reading for one chamber over the last 24 h.

    B-020: logged_at is local time, so the cutoff is local too (SQLite's
    datetime('now') is UTC and shifted the window by the UTC offset).
    """
    now = now or datetime.now()
    cutoff = (now - timedelta(hours=24)).strftime('%Y-%m-%d %H:%M:%S')
    return conn.execute("""
        SELECT ROUND(AVG(temp_f),1) avg_temp, ROUND(AVG(humidity_rh),1) avg_hum,
               COUNT(*) cnt, MAX(logged_at) last_at
        FROM environment_logs
        WHERE chamber_id=? AND logged_at >= ?
    """, (chamber_id, cutoff)).fetchone()


@app.route('/api/chamber-suggest', methods=['POST'])
def chamber_suggest():
    """Claude AI chamber recommendation: species requirements vs actual chamber readings."""
    try:
        import anthropic as _anthropic
    except ImportError:
        return jsonify({'error': 'anthropic package not installed. Run: pip install anthropic'}), 500

    api_key = os.environ.get('ANTHROPIC_API_KEY')
    if not api_key:
        return jsonify({'error': 'ANTHROPIC_API_KEY environment variable not set'}), 500

    data = request.get_json() or {}
    species = data.get('species', '').strip()
    if not species:
        return jsonify({'error': 'species required'}), 400

    conn = get_db()
    sp_prefs = _lookup_timeline(species, conn)   # B-017: species_db fallback
    temp_lo, temp_hi = sp_prefs['fruiting_temp_f']
    hum_lo,  hum_hi  = sp_prefs['fruiting_humidity_rh']

    # B-009: only chambers that can take new work; B-010: and not incubation chambers
    chambers = fruiting_chambers(conn)

    chamber_info = []
    for ch in chambers:
        env = _chamber_env_24h(conn, ch['id'])

        active = conn.execute("""
            SELECT COUNT(*) cnt,
                   GROUP_CONCAT(label || ' (' || species || ')', ', ') batches
            FROM batches
            WHERE chamber_id=? AND status NOT IN ('done','contaminated','aborted')
        """, (ch['id'],)).fetchone()

        chamber_info.append({
            'id':           ch['id'],
            'name':         ch['name'],
            'type':         ch['chamber_type'] or 'chamber',
            'location':     ch['location'] or '',
            'avg_temp':     env['avg_temp'],
            'avg_hum':      env['avg_hum'],
            'readings_24h': env['cnt'],
            'active_count': active['cnt'],
            'active_list':  active['batches'] or 'none',
        })
    conn.close()

    # Build chamber descriptions for the prompt
    ch_lines = []
    for ch in chamber_info:
        desc = f"Chamber: {ch['name']} ({ch['type']}"
        if ch['location']:
            desc += f", {ch['location']}"
        desc += f")  [id={ch['id']}]"
        if ch['avg_temp'] is not None:
            desc += f"\n  24h avg: {ch['avg_temp']}°F, {ch['avg_hum']}% RH ({ch['readings_24h']} readings)"
        else:
            desc += "\n  24h avg: no recent readings"
        desc += f"\n  Active batches: {ch['active_count']} — {ch['active_list']}"
        ch_lines.append(desc)

    prompt = (
        f"I am starting a new batch of {species.title()}.\n\n"
        f"Species fruiting requirements:\n"
        f"  Temperature: {temp_lo}–{temp_hi}°F\n"
        f"  Humidity: {hum_lo}–{hum_hi}% RH\n\n"
        f"Available chambers:\n" + "\n\n".join(ch_lines) +
        "\n\nRecommend the best chamber for this new batch. "
        "Base your recommendation on how well current actual conditions match species needs "
        "and whether a chamber is already crowded. "
        "If a chamber has no recent readings, note that as uncertainty.\n\n"
        "Return ONLY valid JSON (no markdown fences, no text outside the JSON):\n"
        "{\n"
        '  "recommended_chamber_id": <integer>,\n'
        '  "recommended_chamber_name": "<string>",\n'
        '  "fit_badge": "<Ideal|Good|Marginal|Poor>",\n'
        '  "reasoning": "<2-3 sentences: conditions match, any caveats, crowding>",\n'
        '  "chamber_scores": [\n'
        '    {"chamber_id": <int>, "chamber_name": "<str>", "fit": "<Ideal|Good|Marginal|Poor>", "note": "<one sentence>"}\n'
        '  ]\n'
        "}"
    )

    client = _anthropic.Anthropic(api_key=api_key)
    msg = client.messages.create(
        model='claude-haiku-4-5-20251001',
        max_tokens=600,
        system=(
            "You are a mushroom cultivation advisor. "
            "Analyze chamber environmental conditions against species fruiting requirements "
            "and return a structured JSON recommendation. "
            "Return only valid JSON with no surrounding text."
        ),
        messages=[{'role': 'user', 'content': prompt}],
    )
    if _TRACKER_AVAILABLE:
        _log_anthropic(msg, label="mushroom_chamber_fit")

    raw = msg.content[0].text.strip()
    try:
        result = json.loads(raw)
    except json.JSONDecodeError:
        m = re.search(r'\{.*\}', raw, re.DOTALL)
        if m:
            try:
                result = json.loads(m.group())
            except Exception:
                return jsonify({'error': 'Could not parse AI response'}), 500
        else:
            return jsonify({'error': 'Could not parse AI response'}), 500

    result['chambers'] = chamber_info
    result['species_range'] = {'temp_lo': temp_lo, 'temp_hi': temp_hi,
                               'hum_lo': hum_lo, 'hum_hi': hum_hi}
    return jsonify(result)


# ── Batches ───────────────────────────────────────────────────────────────────
@app.route('/batches')
def batches():
    init_db()
    conn = get_db()
    # B-010: name the chamber the block is in (its incubator while colonizing).
    all_rows = conn.execute(f"""
        SELECT b.*, c.name chamber_name FROM batches b
        LEFT JOIN chambers c ON c.id = COALESCE({location_chamber_sql('b')}, b.colonization_chamber_id)
        ORDER BY b.id
    """).fetchall()
    conn.close()
    active  = [b for b in all_rows if b['status'] not in ('done','contaminated','aborted')]
    retired = [b for b in all_rows if b['status'] in ('done','contaminated','aborted')]
    return render_template('batches.html', batches=active, retired=retired)


def _form_float(form, key):
    """A number from the form, or None when the field is blank (B-014)."""
    raw = (form.get(key) or '').strip()
    return float(raw) if raw else None


def _same(a, b):
    return a is not None and b is not None and abs(float(a) - float(b)) < 0.05


def _batch_add_targets(conn, form, species, fruiting_chamber_id):
    """Fruiting targets and targets_source for /batch/add (B-014).

    Blank temperature and humidity: species midpoints, else the chosen fruiting
    chamber's targets, else NULL (targets_source NULL) -- never a silent 72/90.
    A colonizing block posted with no fruiting chamber follows B-010: species
    targets only, else NULL until the move. Either value typed: what Paul typed,
    a blank partner stays NULL, targets_source 'manual' -- unless both equal what
    the species lookup gives (the form pre-fills them by JS), which is 'species'.
    colonization_target_temp_f always comes from the species (or NULL).
    """
    no_tent = not (form.get('chamber_id') or '').strip() and form.get('status', 'colonizing') == 'colonizing'
    tent = None if no_tent else conn.execute(
        "SELECT * FROM chambers WHERE id=?", (fruiting_chamber_id,)).fetchone()
    rows = conn.execute(f"SELECT {', '.join(SPECIES_DB_COLUMNS)} FROM species_db ORDER BY id").fetchall()
    t = resolve_targets(species, tent, rows)
    typed_t, typed_h = _form_float(form, 'target_temp'), _form_float(form, 'target_humidity')
    out = {'colonization_target_temp_f': t['colonization_target_temp_f']}
    if typed_t is None and typed_h is None:
        if t['targets_source'] in ('species', 'chamber'):
            out.update(target_temp_f=t['target_temp_f'], target_humidity_rh=t['target_humidity_rh'],
                       targets_source=t['targets_source'])
        else:   # 'default' (no species, no chamber with both targets): no silent 72/90
            out.update(target_temp_f=None, target_humidity_rh=None, targets_source=None)
    elif (t['targets_source'] == 'species' and _same(typed_t, t['target_temp_f'])
          and _same(typed_h, t['target_humidity_rh'])):
        out.update(target_temp_f=t['target_temp_f'], target_humidity_rh=t['target_humidity_rh'],
                   targets_source='species')
    else:
        out.update(target_temp_f=typed_t, target_humidity_rh=typed_h, targets_source='manual')
    return out


@app.route('/batch/add', methods=['GET','POST'])
def batch_add():
    init_db()
    conn = get_db()
    chamber = get_primary_chamber()
    if not chamber: conn.close(); return redirect(url_for('setup'))
    all_chambers = active_chambers(conn) or [chamber]  # B-009: no retired chambers for new work
    all_substrate_batches = _substrate_batches_with_count(conn)
    all_vendors = _get_vendors(conn)
    all_grain_jars = conn.execute(
        "SELECT g.id, g.species, g.inoculation_date, g.outcome, l.vendor "
        "FROM grain_jars g LEFT JOIN lc_lots l ON g.lc_lot_id=l.id "
        "WHERE g.outcome NOT IN ('contaminated') OR g.outcome IS NULL "
        "ORDER BY g.inoculation_date DESC"
    ).fetchall()
    conn.close()

    if request.method == 'POST':
        f = request.form
        species = f.get('species_custom','').strip() if f.get('species') == '__other__' else f.get('species','')
        conn = get_db()
        if f.get('species') == '__other__' and species:
            conn.execute("INSERT OR IGNORE INTO custom_species(name) VALUES(?)", (species,))
        substrate_other = f.get('substrate_other', '').strip() or None
        if substrate_other:
            conn.execute("INSERT OR IGNORE INTO custom_substrate_other(value) VALUES(?)", (substrate_other,))
        spawn_source = f.get('spawn_source', '').strip() or None
        if spawn_source:
            conn.execute("INSERT OR IGNORE INTO custom_spawn_source(value) VALUES(?)", (spawn_source,))
        fruiting_chamber_id = int(f['chamber_id']) if f.get('chamber_id') else chamber['id']
        colon_id = int(f['colonization_chamber_id']) if f.get('colonization_chamber_id') else None
        allowed = {ch['id'] for ch in all_chambers}
        if fruiting_chamber_id not in allowed or (colon_id is not None and colon_id not in allowed):
            conn.close()
            flash('That chamber is retired or missing; pick an active one.', 'error')
            return redirect(url_for('batch_add'))
        targets = _batch_add_targets(conn, f, species, fruiting_chamber_id)  # B-014
        conn.execute("""INSERT INTO batches
            (chamber_id,colonization_chamber_id,label,species,strain,
             target_temp_f,target_humidity_rh,colonization_target_temp_f,targets_source,
             dry_weight_g,moisture_pct,straw_pct,hardwood_pct,bran_pct,gypsum_pct,coco_pct,
             substrate_other,substrate_notes,
             steril_method,steril_temp_f,steril_duration_min,
             inoculation_date,spawn_type,spawn_strain,spawn_rate_pct,spawn_source,spawn_lot,
             colonization_start_date,fruiting_start_date,sourced_block,status,notes,
             substrate_batch_id,shelf,cut_type,num_cuts,grain_jar_id)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (fruiting_chamber_id,
             int(f['colonization_chamber_id']) if f.get('colonization_chamber_id') else None,
             f['label'], species, f.get('strain') or None,
             targets['target_temp_f'], targets['target_humidity_rh'],
             targets['colonization_target_temp_f'], targets['targets_source'],
             float(f['dry_weight_g']) if f.get('dry_weight_g') else None,
             float(f['moisture_pct']) if f.get('moisture_pct') else None,
             float(f.get('straw_pct') or 0), float(f.get('hardwood_pct') or 0),
             float(f.get('bran_pct') or 0), float(f.get('gypsum_pct') or 0),
             float(f.get('coco_pct') or 0), substrate_other,
             f.get('substrate_notes') or None,
             f.get('steril_method') or None,
             float(f['steril_temp_f']) if f.get('steril_temp_f') else None,
             int(f['steril_duration_min']) if f.get('steril_duration_min') else None,
             f.get('inoculation_date') or str(date.today()),
             f.get('spawn_type') or None, f.get('spawn_strain') or None,
             float(f['spawn_rate_pct']) if f.get('spawn_rate_pct') else None,
             spawn_source, f.get('spawn_lot') or None,
             f.get('inoculation_date') or str(date.today()),
             f.get('fruiting_start_date') or None,
             1 if f.get('sourced_block') else 0,
             f.get('status','colonizing'), f.get('notes') or None,
             int(f['substrate_batch_id']) if f.get('substrate_batch_id') else None,
             int(f['shelf']) if f.get('shelf') else None,
             f.get('cut_type') or None,
             int(f['num_cuts']) if f.get('num_cuts') else None,
             int(f['grain_jar_id']) if f.get('grain_jar_id') else None))
        conn.commit(); conn.close()
        flash(f"Batch '{f['label']}' added.", 'success')
        return redirect(url_for('batches'))

    return render_template('batch_form.html', chamber=chamber, batch=None, all_chambers=all_chambers,
                           all_substrate_batches=all_substrate_batches, all_vendors=all_vendors,
                           all_grain_jars=all_grain_jars,
                           species_defaults=json.dumps(_SPECIES_DEFAULTS),
                           CUT_TYPES=CUT_TYPES, today=str(date.today()))


@app.route('/batch/<int:batch_id>')
def batch_detail(batch_id):
    init_db()
    conn = get_db()
    batch = conn.execute("SELECT * FROM batches WHERE id=?", (batch_id,)).fetchone()
    if not batch:
        flash('Batch not found.', 'error'); conn.close()
        return redirect(url_for('batches'))
    _flush_rows = conn.execute(
        "SELECT * FROM flushes WHERE batch_id=? ORDER BY flush_number", (batch_id,)).fetchall()
    flushes = []
    for _f in _flush_rows:
        _row = dict(_f)
        if _row.get('pinning_date') and _row.get('harvest_date'):
            try:
                _d1 = date.fromisoformat(_row['pinning_date'][:10])
                _d2 = date.fromisoformat(_row['harvest_date'][:10])
                _row['days_pin_to_harvest'] = (_d2 - _d1).days
            except Exception:
                _row['days_pin_to_harvest'] = None
        else:
            _row['days_pin_to_harvest'] = None
        flushes.append(_row)
    sales = conn.execute("""
        SELECT s.*, f.flush_number FROM sales s
        LEFT JOIN flushes f ON s.flush_id=f.id
        WHERE s.batch_id=? ORDER BY s.sale_date DESC
    """, (batch_id,)).fetchall()
    batch_notes = conn.execute(
        "SELECT * FROM batch_notes WHERE batch_id=? ORDER BY created_at ASC", (batch_id,)
    ).fetchall()
    cold_shocks = conn.execute(
        "SELECT * FROM cold_shocks WHERE batch_id=? ORDER BY date_in ASC, created_at ASC",
        (batch_id,)).fetchall()
    contam_events = conn.execute(
        "SELECT * FROM contamination_events WHERE batch_id=? ORDER BY logged_at ASC",
        (batch_id,)).fetchall()
    yield_chart = [{'flush': f['flush_number'], 'weight': f['fresh_weight_g'],
                    'quality': f['quality_rating']} for f in flushes]
    cycle_days = None
    if batch['block_end_date'] and batch['inoculation_date']:
        try:
            d1 = date.fromisoformat(batch['inoculation_date'][:10])
            d2 = date.fromisoformat(batch['block_end_date'][:10])
            cycle_days = (d2 - d1).days
        except Exception:
            pass
    sp_defaults = _lookup_species_defaults(batch['species'], conn)   # B-017: species_db fallback
    targets_customized = None
    if sp_defaults and batch['target_temp_f'] is not None and batch['target_humidity_rh'] is not None:
        targets_customized = (
            abs(batch['target_temp_f'] - sp_defaults['temp']) > 0.1 or
            abs(batch['target_humidity_rh'] - sp_defaults['humidity']) > 0.1
        )

    # Environment chart scoped to this batch's active period
    try:
        env_res = int(request.args.get('res', 0))
        if env_res not in _ENV_RESOLUTIONS:
            env_res = 0
    except (ValueError, TypeError):
        env_res = 0

    chart_start = batch['inoculation_date'] or batch['colonization_start_date']
    chart_end   = batch['block_end_date'] or str(date.today())
    try:
        cs_dt = datetime.strptime(chart_start[:10], '%Y-%m-%d')
        ce_dt = datetime.strptime(chart_end[:10],   '%Y-%m-%d') + timedelta(days=1)
    except Exception:
        cs_dt = datetime.now() - timedelta(days=7)
        ce_dt = datetime.now()

    span_days = max((ce_dt - cs_dt).days, 1)
    if env_res == 0:
        if   span_days <= 2:  env_res = 5
        elif span_days <= 7:  env_res = 10
        elif span_days <= 21: env_res = 30
        else:                 env_res = 60

    ts0 = cs_dt.strftime('%Y-%m-%d %H:%M:%S')
    ts1 = ce_dt.strftime('%Y-%m-%d %H:%M:%S')
    # Temp + humidity: fetch all chamber rows with shelf info, then split by shelf
    ch_series = []
    # B-010: a block still in incubation has chamber_id NULL; chart its incubator.
    env_chamber_id = batch['chamber_id'] or batch['colonization_chamber_id']
    if env_chamber_id:
        all_ch = conn.execute("""
            SELECT logged_at, temp_f, humidity_rh, shelf
            FROM environment_logs
            WHERE chamber_id = ? AND logged_at >= ? AND logged_at <= ?
            ORDER BY logged_at ASC
        """, (env_chamber_id, ts0, ts1)).fetchall()

        # Group by shelf — shelves with data get their own series
        shelf_groups = {}
        for r in all_ch:
            key = r['shelf'] if r['shelf'] is not None else '__none__'
            shelf_groups.setdefault(key, []).append(dict(r))

        tagged_shelves = sorted(k for k in shelf_groups if k != '__none__')

        if len(tagged_shelves) > 1:
            # Multiple sensors — one series per shelf
            for s in tagged_shelves:
                agg = _aggregate_env_logs(shelf_groups[s], env_res)
                ch_series.append({'shelf': s, 'agg': agg})
        else:
            # Single shelf or no shelf tags — aggregate everything together
            agg = _aggregate_env_logs([dict(r) for r in all_ch], env_res)
            ch_series.append({'shelf': None, 'agg': agg})

    if not any(s['agg'] for s in ch_series):
        # Fall back to ambient if no chamber data
        amb = conn.execute("""
            SELECT logged_at, temp_f, humidity_rh
            FROM environment_logs
            WHERE chamber_id IS NULL AND batch_id IS NULL
              AND logged_at >= ? AND logged_at <= ?
            ORDER BY logged_at ASC
        """, (ts0, ts1)).fetchall()
        agg = _aggregate_env_logs([dict(r) for r in amb], env_res)
        ch_series = [{'shelf': None, 'agg': agg}]

    # CO2: ambient sensor only
    co2_rows = conn.execute("""
        SELECT logged_at, co2_ppm
        FROM environment_logs
        WHERE chamber_id IS NULL AND batch_id IS NULL
          AND co2_ppm IS NOT NULL
          AND logged_at >= ? AND logged_at <= ?
        ORDER BY logged_at ASC
    """, (ts0, ts1)).fetchall()
    co2_agg = _aggregate_env_logs([dict(r) for r in co2_rows], env_res)

    multi_shelf = len(ch_series) > 1
    # Build a unified sorted label set so all series share the same x-axis.
    # Shelves with no reading at a given timestamp get None (Chart.js skips it).
    all_labels = sorted({r['logged_at'][:16] for s in ch_series for r in s['agg']})
    temp_series = []
    hum_series  = []
    for s in ch_series:
        t_map = {r['logged_at'][:16]: r['temp_f']      for r in s['agg']}
        h_map = {r['logged_at'][:16]: r['humidity_rh'] for r in s['agg']}
        temp_series.append({'shelf': s['shelf'], 'labels': all_labels,
                            'data': [t_map.get(lbl) for lbl in all_labels]})
        hum_series.append( {'shelf': s['shelf'], 'labels': all_labels,
                            'data': [h_map.get(lbl) for lbl in all_labels]})

    batch_chart_data = {
        'multi_shelf': multi_shelf,
        'temp_series': temp_series,
        'hum_series':  hum_series,
        # Single-series convenience keys (first shelf, for backward compat)
        'labels':      temp_series[0]['labels'] if temp_series else [],
        'temp':        temp_series[0]['data']   if temp_series else [],
        'humidity':    hum_series[0]['data']    if hum_series  else [],
        'co2_labels':  [r['logged_at'][:16] for r in co2_agg],
        'co2':         [r['co2_ppm']         for r in co2_agg],
        'temp_lo':     sp_defaults['temp_lo']     if sp_defaults else None,
        'temp_hi':     sp_defaults['temp_hi']     if sp_defaults else None,
        'humidity_lo': sp_defaults['humidity_lo'] if sp_defaults else None,
        'humidity_hi': sp_defaults['humidity_hi'] if sp_defaults else None,
        'co2_lo':      sp_defaults['co2_lo']      if sp_defaults else None,
        'co2_hi':      sp_defaults['co2_hi']      if sp_defaults else None,
        'fruiting_at': batch['fruiting_start_date'][:10] if batch['fruiting_start_date'] else None,
        'pinning_at':  batch['pinning_started_at'][:10]  if batch['pinning_started_at']  else None,
    }

    prev_batch = conn.execute(
        "SELECT id, label FROM batches WHERE id < ? ORDER BY id DESC LIMIT 1", (batch_id,)
    ).fetchone()
    next_batch = conn.execute(
        "SELECT id, label FROM batches WHERE id > ? ORDER BY id ASC  LIMIT 1", (batch_id,)
    ).fetchone()

    conn.close()
    return render_template('batch_detail.html',
        batch=batch, flushes=flushes, sales=sales, yield_chart=yield_chart,
        cycle_days=cycle_days, sp_defaults=sp_defaults, targets_customized=targets_customized,
        batch_chart_data=batch_chart_data, env_res=env_res, resolutions=_ENV_RESOLUTIONS,
        batch_notes=batch_notes, cold_shocks=cold_shocks,
        contam_events=contam_events,
        prev_batch=prev_batch, next_batch=next_batch)


@app.route('/batch/<int:batch_id>/update', methods=['POST'])
def batch_update(batch_id):
    conn = get_db()
    batch = conn.execute("SELECT * FROM batches WHERE id=?", (batch_id,)).fetchone()
    if not batch:
        conn.close(); flash('Batch not found.','error')
        return redirect(url_for('batches'))
    f = request.form
    new_status = f.get('status', batch['status'])
    # B-010: the stage reflects the location. A block with no fruiting chamber
    # (still in incubation) reaches colonized and later only through the move.
    if batch['chamber_id'] is None and new_status in ('colonized', 'pinning', 'fruiting', 'resting'):
        conn.close()
        flash(f"{batch['label']} has no fruiting chamber yet (it is in incubation). "
              "Use Quick entry > Move to fruiting to move it into a tent.", 'error')
        return redirect(url_for('batch_detail', batch_id=batch_id))
    updates = {'status': new_status}
    today = str(date.today())
    if new_status == 'colonized' and not batch['colonization_end_date']:
        updates['colonization_end_date'] = today
    if new_status == 'pinning':
        updates['pinning_started_at'] = today
    if new_status == 'fruiting' and not batch['fruiting_start_date']:
        updates['fruiting_start_date'] = today
    if new_status == 'done' and not batch['block_end_date']:
        updates['block_end_date'] = today
    if new_status == 'contaminated':
        updates['contamination_flag'] = 1
        if f.get('contamination_type'):
            updates['contamination_type'] = f['contamination_type']
    if new_status == 'aborted':
        updates['abort_flag'] = 1; updates['abort_date'] = today
    if f.get('notes'): updates['notes'] = f['notes']
    sql = ', '.join(f"{k}=?" for k in updates)
    conn.execute(f"UPDATE batches SET {sql} WHERE id=?", (*updates.values(), batch_id))
    conn.commit(); conn.close()
    flash(f"Status updated to '{new_status}'.", 'success')
    if 'colonization_end_date' in updates:     # B-033: the label gains its Coloniz date
        _labels.offer_reprint('batch', batch_id, batch['label'])
    return redirect(url_for('batch_detail', batch_id=batch_id))


@app.route('/batch/<int:batch_id>/note', methods=['POST'])
def batch_note_add(batch_id):
    body = request.form.get('body', '').strip()
    if body:
        conn = get_db()
        conn.execute("INSERT INTO batch_notes (batch_id, body) VALUES (?, ?)", (batch_id, body))
        conn.commit()
        conn.close()
    return redirect(url_for('batch_detail', batch_id=batch_id) + '#discussion')


@app.route('/batch/<int:batch_id>/note/<int:note_id>/delete', methods=['POST'])
def batch_note_delete(batch_id, note_id):
    conn = get_db()
    conn.execute("DELETE FROM batch_notes WHERE id=? AND batch_id=?", (note_id, batch_id))
    conn.commit()
    conn.close()
    return redirect(url_for('batch_detail', batch_id=batch_id) + '#discussion')


@app.route('/batch/<int:batch_id>/note/<int:note_id>/edit', methods=['POST'])
def batch_note_edit(batch_id, note_id):
    body = request.form.get('body', '').strip()
    if body:
        conn = get_db()
        conn.execute(
            "UPDATE batch_notes SET body=?, updated_at=datetime('now') WHERE id=? AND batch_id=?",
            (body, note_id, batch_id)
        )
        conn.commit()
        conn.close()
    return redirect(url_for('batch_detail', batch_id=batch_id) + '#discussion')


# ── Substrate Batches ─────────────────────────────────────────────────────────

def _substrate_batches_with_count(conn):
    return conn.execute("""
        SELECT sb.*,
               (SELECT COUNT(*) FROM batches WHERE substrate_batch_id=sb.id) AS batch_count
        FROM substrate_batches sb
        ORDER BY sb.date_prepared DESC, sb.id DESC
    """).fetchall()


@app.route('/substrate-batches')
def substrate_batches_list():
    init_db()
    conn = get_db()
    batches = _substrate_batches_with_count(conn)
    unlinked_count = conn.execute(
        "SELECT COUNT(*) FROM batches WHERE substrate_batch_id IS NULL"
    ).fetchone()[0]
    conn.close()
    return render_template('substrate_batches.html', batches=batches, unlinked_count=unlinked_count)


@app.route('/substrate-batches/add', methods=['GET', 'POST'])
def substrate_batch_add():
    init_db()
    if request.method == 'POST':
        f = request.form
        conn = get_db()
        conn.execute("""
            INSERT INTO substrate_batches
                (date_prepared, substrate_type, dry_weight_g, moisture_pct,
                 straw_pct, hardwood_pct, bran_pct, gypsum_pct, coco_pct,
                 substrate_other, steril_method, steril_temp_f, steril_duration_min,
                 cooldown_duration_min, notes)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (f.get('date_prepared') or None,
             f.get('substrate_type', '').strip() or None,
             float(f['dry_weight_g']) if f.get('dry_weight_g') else None,
             float(f['moisture_pct']) if f.get('moisture_pct') else None,
             float(f.get('straw_pct') or 0), float(f.get('hardwood_pct') or 0),
             float(f.get('bran_pct') or 0), float(f.get('gypsum_pct') or 0),
             float(f.get('coco_pct') or 0),
             f.get('substrate_other', '').strip() or None,
             f.get('steril_method') or None,
             float(f['steril_temp_f']) if f.get('steril_temp_f') else None,
             int(f['steril_duration_min']) if f.get('steril_duration_min') else None,
             int(f['cooldown_duration_min']) if f.get('cooldown_duration_min') else None,
             f.get('notes', '').strip() or None))
        conn.commit()
        conn.close()
        flash('Substrate batch saved.', 'success')
        return redirect(url_for('substrate_batches_list'))
    return render_template('substrate_batch_form.html', sb=None)


@app.route('/substrate-batches/<int:sb_id>/edit', methods=['GET', 'POST'])
def substrate_batch_edit(sb_id):
    conn = get_db()
    sb = conn.execute("SELECT * FROM substrate_batches WHERE id=?", (sb_id,)).fetchone()
    if not sb:
        conn.close(); flash('Substrate batch not found.', 'error')
        return redirect(url_for('substrate_batches_list'))
    if request.method == 'POST':
        f = request.form
        conn.execute("""
            UPDATE substrate_batches SET
                date_prepared=?, substrate_type=?, dry_weight_g=?, moisture_pct=?,
                straw_pct=?, hardwood_pct=?, bran_pct=?, gypsum_pct=?, coco_pct=?,
                substrate_other=?, steril_method=?, steril_temp_f=?, steril_duration_min=?,
                cooldown_duration_min=?, notes=?
            WHERE id=?""",
            (f.get('date_prepared') or None,
             f.get('substrate_type', '').strip() or None,
             float(f['dry_weight_g']) if f.get('dry_weight_g') else None,
             float(f['moisture_pct']) if f.get('moisture_pct') else None,
             float(f.get('straw_pct') or 0), float(f.get('hardwood_pct') or 0),
             float(f.get('bran_pct') or 0), float(f.get('gypsum_pct') or 0),
             float(f.get('coco_pct') or 0),
             f.get('substrate_other', '').strip() or None,
             f.get('steril_method') or None,
             float(f['steril_temp_f']) if f.get('steril_temp_f') else None,
             int(f['steril_duration_min']) if f.get('steril_duration_min') else None,
             int(f['cooldown_duration_min']) if f.get('cooldown_duration_min') else None,
             f.get('notes', '').strip() or None,
             sb_id))
        conn.commit()
        conn.close()
        flash('Substrate batch updated.', 'success')
        return redirect(url_for('substrate_batches_list'))
    conn.close()
    return render_template('substrate_batch_form.html', sb=sb)


@app.route('/substrate-batches/<int:sb_id>/delete', methods=['POST'])
def substrate_batch_delete(sb_id):
    conn = get_db()
    conn.execute("UPDATE batches SET substrate_batch_id=NULL WHERE substrate_batch_id=?", (sb_id,))
    conn.execute("DELETE FROM substrate_batches WHERE id=?", (sb_id,))
    conn.commit()
    conn.close()
    flash('Substrate batch deleted.', 'success')
    return redirect(url_for('substrate_batches_list'))


@app.route('/api/substrate-batch/<int:sb_id>')
def api_substrate_batch(sb_id):
    conn = get_db()
    sb = conn.execute("SELECT * FROM substrate_batches WHERE id=?", (sb_id,)).fetchone()
    conn.close()
    if not sb:
        return jsonify({'error': 'not found'}), 404
    return jsonify({
        'dry_weight_g':        sb['dry_weight_g'],
        'moisture_pct':        sb['moisture_pct'],
        'hardwood_pct':        sb['hardwood_pct'],
        'straw_pct':           sb['straw_pct'],
        'bran_pct':            sb['bran_pct'],
        'gypsum_pct':          sb['gypsum_pct'],
        'coco_pct':            sb['coco_pct'],
        'substrate_other':     sb['substrate_other'],
        'steril_method':       sb['steril_method'],
        'steril_temp_f':       sb['steril_temp_f'],
        'steril_duration_min': sb['steril_duration_min'],
    })


# ── Process Checklists ────────────────────────────────────────────────────────

PROCESS_DEFINITIONS = {
    'substrate_block_prep': {
        'name': 'Substrate Block Prep',
        'description': 'Mix, bag, and sterilize substrate blocks ready for inoculation.',
        'steps': [
            {'key': 'gather_materials',
             'title': 'Gather materials',
             'detail': 'Substrate ingredients (hardwood sawdust, bran, gypsum, etc.), '
                       'spawn bags or containers, scale, mixing tub, pressure cooker or autoclave.'},
            {'key': 'weigh_components',
             'title': 'Weigh dry components',
             'detail': 'Measure each dry ingredient to recipe spec. Note actual weights — '
                       'deviations from recipe affect moisture target.'},
            {'key': 'mix_dry',
             'title': 'Mix dry components',
             'detail': 'Combine all dry ingredients thoroughly before adding water. '
                       'Uneven distribution leads to hot spots during sterilization.'},
            {'key': 'hydrate',
             'title': 'Hydrate to field capacity',
             'detail': 'Add water gradually and mix. Field capacity test: squeeze a handful firmly — '
                       'a few drops should drip, not a stream. Target 60–65% moisture content.'},
            {'key': 'fill_bags',
             'title': 'Fill bags / containers',
             'detail': 'Pack substrate into spawn bags or jars. Target weight per block per your batch plan. '
                       'Leave enough headspace to seal. Wipe bag necks clean.'},
            {'key': 'seal_bags',
             'title': 'Seal bags',
             'detail': 'Fold and tape, apply filter patch, or insert polyfill collar. '
                       'Ensure no gaps that could allow contamination post-sterilization.'},
            {'key': 'load_sterilizer',
             'title': 'Load sterilizer',
             'detail': 'Arrange bags to allow steam or heat penetration between blocks. '
                       'Do not over-pack. Taller bags should stand upright.'},
            {'key': 'sterilize',
             'title': 'Sterilize',
             'detail': 'Pressure cooker: 15 psi / 250 °F for 2.5–3 hrs. '
                       'Autoclave: follow manufacturer cycle. '
                       'Steam pasteurization (straw/oysters): 160–180 °F for 1–2 hrs. '
                       'Start timer once target temp/pressure is reached.'},
            {'key': 'cool_blocks',
             'title': 'Cool to room temperature',
             'detail': 'Move blocks to a clean area and allow to cool fully before inoculating — '
                       'typically 4–12 hours. Do NOT inoculate while blocks are still warm (kills spawn).'},
            {'key': 'inspect',
             'title': 'Inspect bags',
             'detail': 'Check each bag for tears, standing water at the bottom, discoloration, '
                       'or off smells. Flag suspect bags and set aside.'},
            {'key': 'confirm_ready',
             'title': 'Confirm ready for inoculation',
             'detail': 'All blocks are at room temperature, sealed, and visually clear. '
                       'Inoculation area is prepared. Proceed to spawn run.'},
        ],
    },
    'agar_slants': {
        'name': 'Agar Slants (50 mL Centrifuge Tubes)',
        'description': 'No-condensation MEA slants in 50 mL PP5 centrifuge tubes. '
                       'Recipe per 1 L: malt extract 20 g, nutritional yeast 2 g (optional), '
                       'agar-agar 22-25 g (2.2-2.5%), water 1000 mL. Yield: ~80-100 slants.',
        'steps': [
            {'key': 'simmer_dissolve',
             'title': 'Simmer until fully dissolved',
             'detail': 'Combine all ingredients. Bring to boil then simmer with constant stirring '
                       'until media is completely clear — no cloudiness, specks, or grit. '
                       'Do NOT rely on the pressure cooker to dissolve the agar; it must be clear on the stove first.'},
            {'key': 'pour_tubes',
             'title': 'Pour 10-12 mL per tube',
             'detail': 'Dispense 10-12 mL of hot media into each 50 mL centrifuge tube. '
                       'Cap loosely — tubes must vent steam during pressure cooking or caps will blow off.'},
            {'key': 'pressure_cook',
             'title': 'Pressure cook 15-20 min at 15 PSI',
             'detail': 'Sterilize at 15 PSI / 121 C for 15-20 minutes only. '
                       'Keep the run short to protect malt sugars — over-autoclaving darkens media and harms growth. '
                       'Start timer once full pressure is reached.'},
            {'key': 're_slant',
             'title': 'Re-slant immediately while molten',
             'detail': 'The moment the PC depressurizes, transfer tubes to a slant rack at the target angle. '
                       'Leave completely still until stone cold. Any movement while the agar is setting creates '
                       'an uneven surface and air pockets.'},
            {'key': 'crack_caps',
             'title': 'Crack caps immediately after PC',
             'detail': 'This is the highest condensation-risk moment. Unseal each tube slightly as soon as '
                       'you re-slant — never leave a hot sealed tube sitting. Trapped steam equals pooled water '
                       'on the agar surface.'},
            {'key': 'cure_drydown',
             'title': 'Cure loosely capped 48-72 hours',
             'detail': 'Leave tubes loosely capped in a clean, dry environment for 48-72 hours to drive off '
                       'residual moisture (syneresis). Never bag, parafilm, or fully seal a warm tube — '
                       'condensation will pool on the agar surface.'},
            {'key': 'flash_dry',
             'title': '(Optional) Flash-dry in laminar flow',
             'detail': 'If a surface moisture film remains after curing, stand tubes open in front of a '
                       'laminar flow hood or FFU for 10-15 minutes. Re-cap loosely after.'},
            {'key': 'storage',
             'title': 'Store at shallow angle, cap end up',
             'detail': 'Store in a large ventilated container at a 5-10 degree angle, cap end elevated. '
                       'Insulate the container from cold surfaces (e.g. refrigerator shelf) to prevent '
                       'temperature-driven condensation. Keep the container breathable — not airtight.'},
            {'key': 'parafilm',
             'title': 'Parafilm only after colonization and dry-down',
             'detail': 'Do not parafilm slants during storage or immediately after inoculation. '
                       'Apply parafilm only after the slant is fully colonized AND fully dried down. '
                       'Sealing a still-metabolically-active or damp slant traps moisture.'},
        ],
    },
}


@app.route('/checklist/start', methods=['POST'])
def checklist_start():
    init_db()
    process_type = request.form.get('process_type', 'substrate_block_prep')
    sb_id = request.form.get('substrate_batch_id') or None
    if process_type not in PROCESS_DEFINITIONS:
        flash('Unknown process type.', 'error')
        return redirect(url_for('substrate_batches_list'))
    conn = get_db()
    label = request.form.get('label', '').strip() or None
    if not label and sb_id:
        sb = conn.execute("SELECT date_prepared, substrate_type FROM substrate_batches WHERE id=?",
                          (sb_id,)).fetchone()
        if sb:
            label = f"{sb['substrate_type'] or 'Substrate'} — {sb['date_prepared'] or 'unknown date'}"
    cur = conn.execute(
        "INSERT INTO process_runs (process_type, substrate_batch_id, label) VALUES (?,?,?)",
        (process_type, sb_id, label))
    run_id = cur.lastrowid
    conn.commit(); conn.close()
    return redirect(url_for('checklist_view', run_id=run_id))


@app.route('/checklist/<int:run_id>')
def checklist_view(run_id):
    init_db()
    conn = get_db()
    run = conn.execute("SELECT * FROM process_runs WHERE id=?", (run_id,)).fetchone()
    if not run:
        conn.close(); flash('Checklist not found.', 'error')
        return redirect(url_for('substrate_batches_list'))
    sb = None
    if run['substrate_batch_id']:
        sb = conn.execute("SELECT * FROM substrate_batches WHERE id=?",
                          (run['substrate_batch_id'],)).fetchone()
    done_keys = {r['step_key'] for r in
                 conn.execute("SELECT step_key FROM process_run_steps WHERE run_id=?",
                              (run_id,)).fetchall()}
    conn.close()
    defn = PROCESS_DEFINITIONS.get(run['process_type'], {})
    steps = defn.get('steps', [])
    total = len(steps)
    completed = sum(1 for s in steps if s['key'] in done_keys)
    return render_template('checklist.html',
                           run=run, sb=sb, defn=defn, steps=steps,
                           done_keys=done_keys, total=total, completed=completed)


@app.route('/checklist/<int:run_id>/step/<step_key>/toggle', methods=['POST'])
def checklist_step_toggle(run_id, step_key):
    conn = get_db()
    existing = conn.execute(
        "SELECT id FROM process_run_steps WHERE run_id=? AND step_key=?",
        (run_id, step_key)).fetchone()
    if existing:
        conn.execute("DELETE FROM process_run_steps WHERE run_id=? AND step_key=?",
                     (run_id, step_key))
    else:
        conn.execute(
            "INSERT OR IGNORE INTO process_run_steps (run_id, step_key, completed_at) "
            "VALUES (?, ?, datetime('now','localtime'))",
            (run_id, step_key))
    conn.commit(); conn.close()
    return redirect(url_for('checklist_view', run_id=run_id))


@app.route('/checklist/<int:run_id>/finish', methods=['POST'])
def checklist_finish(run_id):
    conn = get_db()
    notes = request.form.get('notes', '').strip() or None
    conn.execute(
        "UPDATE process_runs SET completed_at=datetime('now','localtime'), notes=? WHERE id=?",
        (notes, run_id))
    conn.commit(); conn.close()
    flash('Checklist completed and saved.', 'success')
    return redirect(url_for('checklist_view', run_id=run_id))


@app.route('/checklists')
def checklists_list():
    init_db()
    conn = get_db()
    runs = conn.execute("""
        SELECT pr.*, sb.date_prepared, sb.substrate_type,
               COUNT(prs.id) AS steps_done
        FROM process_runs pr
        LEFT JOIN substrate_batches sb ON sb.id = pr.substrate_batch_id
        LEFT JOIN process_run_steps prs ON prs.run_id = pr.id
        GROUP BY pr.id
        ORDER BY pr.started_at DESC
    """).fetchall()
    conn.close()
    return render_template('checklists.html', runs=runs,
                           process_defs=PROCESS_DEFINITIONS)


# ── Grain Jars ────────────────────────────────────────────────────────────────

def _grain_jars_with_refs(conn):
    return conn.execute("""
        SELECT gj.*,
               ll.vendor      AS lot_vendor,
               ll.species     AS lot_species,
               ll.lot_number  AS lot_lot_number,
               sb.date_prepared AS sb_date,
               sb.substrate_type AS sb_type
        FROM grain_jars gj
        LEFT JOIN lc_lots ll ON gj.lc_lot_id = ll.id
        LEFT JOIN substrate_batches sb ON gj.used_in_substrate_batch_id = sb.id
        ORDER BY gj.inoculation_date DESC, gj.id DESC
    """).fetchall()


@app.route('/grain-jars')
def grain_jars_list():
    init_db()
    conn = get_db()
    jars = _grain_jars_with_refs(conn)
    lc_lots = conn.execute("SELECT * FROM lc_lots ORDER BY order_date DESC").fetchall()
    substrate_batches = conn.execute(
        "SELECT * FROM substrate_batches ORDER BY date_prepared DESC"
    ).fetchall()
    conn.close()
    return render_template('grain_jars.html', jars=jars,
                           lc_lots=lc_lots, substrate_batches=substrate_batches)


@app.route('/grain-jars/add', methods=['GET', 'POST'])
def grain_jar_add():
    init_db()
    conn = get_db()
    lc_lots = conn.execute("SELECT * FROM lc_lots ORDER BY order_date DESC").fetchall()
    lc_jars = conn.execute(
        "SELECT j.id, j.species, j.prepared_date, j.outcome, l.vendor, l.lot_number "
        "FROM lc_jars j LEFT JOIN lc_lots l ON j.source_type='purchased_syringe' AND j.source_id=l.id "
        "WHERE j.outcome NOT IN ('contaminated','no_growth') OR j.outcome IS NULL "
        "ORDER BY j.prepared_date DESC"
    ).fetchall()
    substrate_batches = conn.execute(
        "SELECT * FROM substrate_batches ORDER BY date_prepared DESC"
    ).fetchall()
    if request.method == 'POST':
        f = request.form
        conn.execute("""
            INSERT INTO grain_jars
                (lc_lot_id, lc_jar_id, spawn_source, species, inoculation_date,
                 full_colonization_date, outcome, used_in_substrate_batch_id, notes)
            VALUES (?,?,?,?,?,?,?,?,?)""",
            (int(f['lc_lot_id']) if f.get('lc_lot_id') else None,
             int(f['lc_jar_id']) if f.get('lc_jar_id') else None,
             f.get('spawn_source', '').strip() or None,
             f['species'].strip(),
             f.get('inoculation_date') or None,
             f.get('full_colonization_date') or None,
             f.get('outcome') or None,
             int(f['used_in_substrate_batch_id']) if f.get('used_in_substrate_batch_id') else None,
             f.get('notes', '').strip() or None))
        conn.commit()
        conn.close()
        flash('Grain jar logged.', 'success')
        return redirect(url_for('grain_jars_list'))
    conn.close()
    return render_template('grain_jar_form.html', jar=None,
                           lc_lots=lc_lots, lc_jars=lc_jars,
                           substrate_batches=substrate_batches)


@app.route('/grain-jars/<int:jar_id>/edit', methods=['GET', 'POST'])
def grain_jar_edit(jar_id):
    conn = get_db()
    jar = conn.execute("SELECT * FROM grain_jars WHERE id=?", (jar_id,)).fetchone()
    if not jar:
        conn.close(); flash('Grain jar not found.', 'error')
        return redirect(url_for('grain_jars_list'))
    lc_lots = conn.execute("SELECT * FROM lc_lots ORDER BY order_date DESC").fetchall()
    lc_jars = conn.execute(
        "SELECT j.id, j.species, j.prepared_date, j.outcome, l.vendor, l.lot_number "
        "FROM lc_jars j LEFT JOIN lc_lots l ON j.source_type='purchased_syringe' AND j.source_id=l.id "
        "ORDER BY j.prepared_date DESC"
    ).fetchall()
    substrate_batches = conn.execute(
        "SELECT * FROM substrate_batches ORDER BY date_prepared DESC"
    ).fetchall()
    if request.method == 'POST':
        f = request.form
        conn.execute("""
            UPDATE grain_jars SET
                lc_lot_id=?, lc_jar_id=?, spawn_source=?, species=?, inoculation_date=?,
                full_colonization_date=?, outcome=?, used_in_substrate_batch_id=?, notes=?
            WHERE id=?""",
            (int(f['lc_lot_id']) if f.get('lc_lot_id') else None,
             int(f['lc_jar_id']) if f.get('lc_jar_id') else None,
             f.get('spawn_source', '').strip() or None,
             f['species'].strip(),
             f.get('inoculation_date') or None,
             f.get('full_colonization_date') or None,
             f.get('outcome') or None,
             int(f['used_in_substrate_batch_id']) if f.get('used_in_substrate_batch_id') else None,
             f.get('notes', '').strip() or None,
             jar_id))
        conn.commit()
        conn.close()
        flash('Grain jar updated.', 'success')
        # B-033: colonized date just set (empty before): the label gains its Coloniz line.
        if f.get('full_colonization_date') and not jar['full_colonization_date']:
            _labels.offer_reprint('grain-jar', jar_id, _labels.KINDS['grain-jar']['code'](jar))
        return redirect(url_for('grain_jars_list'))
    conn.close()
    return render_template('grain_jar_form.html', jar=jar,
                           lc_lots=lc_lots, lc_jars=lc_jars,
                           substrate_batches=substrate_batches)


@app.route('/grain-jars/<int:jar_id>/delete', methods=['POST'])
def grain_jar_delete(jar_id):
    conn = get_db()
    conn.execute("DELETE FROM grain_jars WHERE id=?", (jar_id,))
    conn.commit()
    conn.close()
    flash('Grain jar deleted.', 'success')
    return redirect(url_for('grain_jars_list'))


# ── Agar Plates ──────────────────────────────────────────────────────────────

@app.route('/agar-plates')
def agar_plates_list():
    init_db()
    conn = get_db()
    plates = conn.execute("""
        SELECT p.*, b.label AS batch_label, b.species AS batch_species,
               b.total_yield_g, b.dry_weight_g
        FROM agar_plates p
        LEFT JOIN batches b ON p.source_batch_id = b.id
        ORDER BY p.tissue_collection_date DESC, p.id DESC
    """).fetchall()
    conn.close()
    return render_template('agar_plates.html', plates=plates)


@app.route('/agar-plates/add', methods=['GET', 'POST'])
def agar_plate_add():
    init_db()
    conn = get_db()
    if request.method == 'POST':
        f = request.form
        conn.execute("""
            INSERT INTO agar_plates
            (source_batch_id, flush_number_source, tissue_collection_date,
             media_type, transfer_date, outcome, notes)
            VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (int(f['source_batch_id']) if f.get('source_batch_id') else None,
             int(f['flush_number_source']) if f.get('flush_number_source') else None,
             f.get('tissue_collection_date') or None,
             f.get('media_type') or None,
             f.get('transfer_date') or None,
             f.get('outcome') or None,
             f.get('notes') or None))
        conn.commit(); conn.close()
        flash('Agar plate logged.', 'success')
        return redirect(url_for('agar_plates_list'))
    batches = conn.execute(
        "SELECT id, label, species, total_yield_g, dry_weight_g FROM batches ORDER BY label"
    ).fetchall()
    conn.close()
    return render_template('agar_plate_form.html', plate=None, batches=batches,
                           today=str(date.today()))


@app.route('/agar-plates/<int:plate_id>/edit', methods=['GET', 'POST'])
def agar_plate_edit(plate_id):
    conn = get_db()
    plate = conn.execute("SELECT * FROM agar_plates WHERE id=?", (plate_id,)).fetchone()
    if not plate:
        conn.close(); flash('Plate not found.', 'error')
        return redirect(url_for('agar_plates_list'))
    if request.method == 'POST':
        f = request.form
        conn.execute("""
            UPDATE agar_plates SET
            source_batch_id=?, flush_number_source=?, tissue_collection_date=?,
            media_type=?, transfer_date=?, outcome=?, notes=?
            WHERE id=?""",
            (int(f['source_batch_id']) if f.get('source_batch_id') else None,
             int(f['flush_number_source']) if f.get('flush_number_source') else None,
             f.get('tissue_collection_date') or None,
             f.get('media_type') or None,
             f.get('transfer_date') or None,
             f.get('outcome') or None,
             f.get('notes') or None,
             plate_id))
        conn.commit(); conn.close()
        flash('Agar plate updated.', 'success')
        return redirect(url_for('agar_plates_list'))
    batches = conn.execute(
        "SELECT id, label, species, total_yield_g, dry_weight_g FROM batches ORDER BY label"
    ).fetchall()
    conn.close()
    return render_template('agar_plate_form.html', plate=plate, batches=batches,
                           today=str(date.today()))


@app.route('/agar-plates/<int:plate_id>/delete', methods=['POST'])
def agar_plate_delete(plate_id):
    conn = get_db()
    conn.execute("DELETE FROM agar_plates WHERE id=?", (plate_id,))
    conn.commit(); conn.close()
    flash('Agar plate deleted.', 'success')
    return redirect(url_for('agar_plates_list'))


# ── LC Jars (own-culture) ─────────────────────────────────────────────────────

@app.route('/lc-jars')
def lc_jars_list():
    init_db()
    conn = get_db()
    lc_jars = conn.execute("""
        SELECT lb.*,
               ap.tissue_collection_date AS agar_tissue_date,
               ll.vendor AS lot_vendor, ll.species AS lot_species, ll.lot_number,
               tc.label AS tissue_batch_label, tc.species AS tissue_batch_species
        FROM lc_jars lb
        LEFT JOIN agar_plates ap ON lb.source_type = 'agar_plate' AND lb.source_id = ap.id
        LEFT JOIN lc_lots ll ON lb.source_type = 'purchased_syringe' AND lb.source_id = ll.id
        LEFT JOIN batches tc ON lb.source_type = 'tissue_clone' AND lb.source_id = tc.id
        ORDER BY lb.prepared_date DESC, lb.id DESC
    """).fetchall()
    conn.close()
    return render_template('lc_jars.html', lc_jars=lc_jars)


@app.route('/lc-jars/add', methods=['GET', 'POST'])
def lc_jar_add():
    init_db()
    conn = get_db()
    if request.method == 'POST':
        f = request.form
        conn.execute("""
            INSERT INTO lc_jars
            (source_type, source_id, flush_number_source, species, media_type,
             prepared_date, colonization_date, outcome, storage_location, storage_date,
             recipe_id, notes)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (f.get('source_type') or 'purchased_syringe',
             int(f['source_id']) if f.get('source_id') else None,
             int(f['flush_number_source']) if f.get('flush_number_source') else None,
             f.get('species') or None,
             f.get('media_type') or None,
             f.get('prepared_date') or None,
             f.get('colonization_date') or None,
             f.get('outcome') or None,
             f.get('storage_location') or None,
             f.get('storage_date') or None,
             int(f['recipe_id']) if f.get('recipe_id') else None,
             f.get('notes') or None))
        conn.commit(); conn.close()
        flash('LC jar logged.', 'success')
        return redirect(url_for('lc_jars_list'))
    agar_plates_src = conn.execute(
        "SELECT p.id, p.tissue_collection_date, b.label, b.species "
        "FROM agar_plates p LEFT JOIN batches b ON p.source_batch_id = b.id "
        "ORDER BY p.tissue_collection_date DESC"
    ).fetchall()
    lc_lots_src = conn.execute(
        "SELECT id, vendor, species, lot_number FROM lc_lots ORDER BY order_date DESC"
    ).fetchall()
    batches_src = conn.execute(
        "SELECT id, label, species, total_yield_g, dry_weight_g FROM batches ORDER BY label"
    ).fetchall()
    saved_recipes = conn.execute(
        "SELECT id, name, base_recipe FROM saved_recipes WHERE type='lc' ORDER BY name"
    ).fetchall()
    conn.close()
    return render_template('lc_jar_form.html', lc_jar=None,
                           agar_plates_src=agar_plates_src, lc_lots_src=lc_lots_src,
                           batches_src=batches_src, saved_recipes=saved_recipes,
                           today=str(date.today()))


@app.route('/lc-jars/<int:jar_id>/edit', methods=['GET', 'POST'])
def lc_jar_edit(jar_id):
    conn = get_db()
    lc_jar = conn.execute("SELECT * FROM lc_jars WHERE id=?", (jar_id,)).fetchone()
    if not lc_jar:
        conn.close(); flash('LC jar not found.', 'error')
        return redirect(url_for('lc_jars_list'))
    if request.method == 'POST':
        f = request.form
        conn.execute("""
            UPDATE lc_jars SET
            source_type=?, source_id=?, flush_number_source=?, species=?, media_type=?,
            prepared_date=?, colonization_date=?, outcome=?, storage_location=?,
            storage_date=?, recipe_id=?, notes=?
            WHERE id=?""",
            (f.get('source_type') or 'purchased_syringe',
             int(f['source_id']) if f.get('source_id') else None,
             int(f['flush_number_source']) if f.get('flush_number_source') else None,
             f.get('species') or None,
             f.get('media_type') or None,
             f.get('prepared_date') or None,
             f.get('colonization_date') or None,
             f.get('outcome') or None,
             f.get('storage_location') or None,
             f.get('storage_date') or None,
             int(f['recipe_id']) if f.get('recipe_id') else None,
             f.get('notes') or None,
             jar_id))
        conn.commit(); conn.close()
        flash('LC jar updated.', 'success')
        return redirect(url_for('lc_jars_list'))
    agar_plates_src = conn.execute(
        "SELECT p.id, p.tissue_collection_date, b.label, b.species "
        "FROM agar_plates p LEFT JOIN batches b ON p.source_batch_id = b.id "
        "ORDER BY p.tissue_collection_date DESC"
    ).fetchall()
    lc_lots_src = conn.execute(
        "SELECT id, vendor, species, lot_number FROM lc_lots ORDER BY order_date DESC"
    ).fetchall()
    batches_src = conn.execute(
        "SELECT id, label, species, total_yield_g, dry_weight_g FROM batches ORDER BY label"
    ).fetchall()
    saved_recipes = conn.execute(
        "SELECT id, name, base_recipe FROM saved_recipes WHERE type='lc' ORDER BY name"
    ).fetchall()
    conn.close()
    return render_template('lc_jar_form.html', lc_jar=lc_jar,
                           agar_plates_src=agar_plates_src, lc_lots_src=lc_lots_src,
                           batches_src=batches_src, saved_recipes=saved_recipes,
                           today=str(date.today()))


@app.route('/lc-jars/<int:jar_id>/delete', methods=['POST'])
def lc_jar_delete(jar_id):
    conn = get_db()
    conn.execute("DELETE FROM lc_jars WHERE id=?", (jar_id,))
    conn.commit(); conn.close()
    flash('LC jar deleted.', 'success')
    return redirect(url_for('lc_jars_list'))


# ── LC Lots ───────────────────────────────────────────────────────────────────

@app.route('/lc-lots')
def lc_lots_list():
    init_db()
    conn = get_db()
    lots = conn.execute("SELECT * FROM lc_lots ORDER BY order_date DESC, id DESC").fetchall()
    conn.close()
    return render_template('lc_lots.html', lots=lots)


@app.route('/lc-lots/add', methods=['GET', 'POST'])
def lc_lot_add():
    init_db()
    conn = get_db()
    if request.method == 'POST':
        f = request.form
        conn.execute(
            "INSERT INTO lc_lots (vendor, species, order_date, lot_number, media_type, notes) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (f['vendor'].strip(),
             f['species'].strip(),
             f.get('order_date') or None,
             f.get('lot_number', '').strip() or None,
             f.get('media_type', '').strip() or None,
             f.get('notes', '').strip() or None))
        conn.commit()
        conn.close()
        flash(f"LC lot from '{f['vendor'].strip()}' added.", 'success')
        return redirect(url_for('lc_lots_list'))
    all_vendors = _get_vendors(conn)
    conn.close()
    return render_template('lc_lot_form.html', lot=None, all_vendors=all_vendors)


@app.route('/lc-lots/<int:lot_id>/edit', methods=['GET', 'POST'])
def lc_lot_edit(lot_id):
    conn = get_db()
    lot = conn.execute("SELECT * FROM lc_lots WHERE id=?", (lot_id,)).fetchone()
    if not lot:
        conn.close(); flash('LC lot not found.', 'error')
        return redirect(url_for('lc_lots_list'))
    if request.method == 'POST':
        f = request.form
        conn.execute(
            "UPDATE lc_lots SET vendor=?, species=?, order_date=?, lot_number=?, media_type=?, notes=? WHERE id=?",
            (f['vendor'].strip(),
             f['species'].strip(),
             f.get('order_date') or None,
             f.get('lot_number', '').strip() or None,
             f.get('media_type', '').strip() or None,
             f.get('notes', '').strip() or None,
             lot_id))
        conn.commit()
        conn.close()
        flash('LC lot updated.', 'success')
        return redirect(url_for('lc_lots_list'))
    all_vendors = _get_vendors(conn)
    conn.close()
    return render_template('lc_lot_form.html', lot=lot, all_vendors=all_vendors)


@app.route('/lc-lots/<int:lot_id>/delete', methods=['POST'])
def lc_lot_delete(lot_id):
    conn = get_db()
    lot = conn.execute("SELECT vendor, species FROM lc_lots WHERE id=?", (lot_id,)).fetchone()
    if lot:
        conn.execute("DELETE FROM lc_lots WHERE id=?", (lot_id,))
        conn.commit()
        flash(f"LC lot deleted.", 'success')
    conn.close()
    return redirect(url_for('lc_lots_list'))


# ── Slants ────────────────────────────────────────────────────────────────────
SLANT_SOURCE_TYPES = ['lc_lot', 'slant', 'fruiting_body', 'purchased', 'other']
SLANT_STATUSES     = ['active', 'depleted', 'contaminated', 'retired']

def _slant_lineage(conn, slant_id):
    """Return (ancestors, descendants) lists for a slant."""
    ancestors = []
    node_id = slant_id
    seen = set()
    while True:
        row = conn.execute(
            "SELECT id, label, species, source_slant_id FROM slants WHERE id=?", (node_id,)
        ).fetchone()
        if not row or row['source_slant_id'] is None or row['source_slant_id'] in seen:
            break
        seen.add(node_id)
        node_id = row['source_slant_id']
        ancestors.insert(0, dict(row))

    # direct children (slants made from this one)
    children_s = conn.execute(
        "SELECT id, label, species, strain, status, made_date FROM slants WHERE source_slant_id=?",
        (slant_id,)
    ).fetchall()
    # LC lots made from this slant (stored in slant_uses destination_lc_id)
    children_lc = conn.execute("""
        SELECT su.id as use_id, su.use_date, lc.id as lc_id, lc.species, lc.vendor, lc.lot_number
        FROM slant_uses su
        JOIN lc_lots lc ON lc.id = su.destination_lc_id
        WHERE su.slant_id=? AND su.destination_lc_id IS NOT NULL
    """, (slant_id,)).fetchall()
    return ancestors, [dict(r) for r in children_s], [dict(r) for r in children_lc]


@app.route('/slants')
def slants_list():
    init_db()
    conn = get_db()
    q      = request.args.get('q', '').strip()
    status = request.args.get('status', '')
    sql = "SELECT * FROM slants WHERE 1=1"
    params = []
    if q:
        sql += " AND (species LIKE ? OR label LIKE ? OR strain LIKE ?)"
        params += [f'%{q}%', f'%{q}%', f'%{q}%']
    if status:
        sql += " AND status=?"
        params.append(status)
    sql += " ORDER BY made_date DESC, id DESC"
    slants = conn.execute(sql, params).fetchall()
    conn.close()
    today = str(date.today())
    return render_template('slants_list.html', slants=slants, q=q,
                           status=status, statuses=SLANT_STATUSES, today=today)


@app.route('/slants/add', methods=['GET', 'POST'])
def slant_add():
    init_db()
    conn = get_db()
    if request.method == 'POST':
        f = request.form
        label   = f.get('label', '').strip()
        species = f.get('species', '').strip()
        if not label or not species:
            flash('Label and species are required.', 'error')
        else:
            tc = int(f.get('tube_count') or 1)
            src_type = f.get('source_type') or None
            src_lc   = int(f['source_lc_id'])   if f.get('source_lc_id')   else None
            src_sl   = int(f['source_slant_id']) if f.get('source_slant_id') else None
            gen = 1
            if src_sl:
                parent = conn.execute("SELECT generation FROM slants WHERE id=?", (src_sl,)).fetchone()
                if parent:
                    gen = (parent['generation'] or 1) + 1
            conn.execute("""INSERT INTO slants
                (label, species, strain, source_type, source_lc_id, source_slant_id,
                 source_notes, generation, made_date, tube_count, tubes_remaining,
                 storage_location, viability_date, status, notes)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (label, species,
                 f.get('strain') or None, src_type, src_lc, src_sl,
                 f.get('source_notes') or None, gen,
                 f['made_date'], tc, tc,
                 f.get('storage_location') or None,
                 f.get('viability_date') or None,
                 f.get('status', 'active'),
                 f.get('notes') or None))
            conn.commit()
            flash(f'Slant "{label}" added.', 'success')
            conn.close()
            return redirect(url_for('slants_list'))
    lc_lots  = conn.execute("SELECT id, species, vendor, lot_number FROM lc_lots ORDER BY species").fetchall()
    all_slants = conn.execute("SELECT id, label, species FROM slants WHERE status='active' ORDER BY species").fetchall()
    conn.close()
    return render_template('slant_form.html', slant=None,
                           lc_lots=lc_lots, all_slants=all_slants,
                           source_types=SLANT_SOURCE_TYPES, statuses=SLANT_STATUSES)


@app.route('/slants/<int:slant_id>')
def slant_detail(slant_id):
    init_db()
    conn = get_db()
    slant = conn.execute("SELECT * FROM slants WHERE id=?", (slant_id,)).fetchone()
    if not slant:
        conn.close(); flash('Slant not found.', 'error')
        return redirect(url_for('slants_list'))
    uses = conn.execute("""
        SELECT su.*, lc.species as lc_species, lc.vendor as lc_vendor,
               s2.label as child_slant_label, s2.species as child_slant_species
        FROM slant_uses su
        LEFT JOIN lc_lots lc ON lc.id = su.destination_lc_id
        LEFT JOIN slants  s2 ON s2.id = su.destination_slant_id
        WHERE su.slant_id=?
        ORDER BY su.use_date DESC
    """, (slant_id,)).fetchall()
    src_lc    = conn.execute("SELECT * FROM lc_lots WHERE id=?", (slant['source_lc_id'],)).fetchone() if slant['source_lc_id'] else None
    src_slant = conn.execute("SELECT * FROM slants WHERE id=?",  (slant['source_slant_id'],)).fetchone() if slant['source_slant_id'] else None
    ancestors, children_s, children_lc = _slant_lineage(conn, slant_id)
    lc_lots    = conn.execute("SELECT id, species, vendor, lot_number FROM lc_lots ORDER BY species").fetchall()
    all_slants = conn.execute(
        "SELECT id, label, species FROM slants WHERE status='active' AND id!=? ORDER BY species",
        (slant_id,)
    ).fetchall()
    conn.close()
    return render_template('slant_detail.html', slant=slant, uses=uses,
                           src_lc=src_lc, src_slant=src_slant,
                           ancestors=ancestors, children_s=children_s,
                           children_lc=children_lc,
                           lc_lots=lc_lots, all_slants=all_slants,
                           today=str(date.today()))


@app.route('/slants/<int:slant_id>/edit', methods=['GET', 'POST'])
def slant_edit(slant_id):
    init_db()
    conn = get_db()
    slant = conn.execute("SELECT * FROM slants WHERE id=?", (slant_id,)).fetchone()
    if not slant:
        conn.close(); flash('Slant not found.', 'error')
        return redirect(url_for('slants_list'))
    if request.method == 'POST':
        f = request.form
        label   = f.get('label', '').strip() or slant['label']
        species = f.get('species', '').strip() or slant['species']
        src_lc  = int(f['source_lc_id'])   if f.get('source_lc_id')   else None
        src_sl  = int(f['source_slant_id']) if f.get('source_slant_id') else None
        conn.execute("""UPDATE slants SET
            label=?, species=?, strain=?, source_type=?, source_lc_id=?,
            source_slant_id=?, source_notes=?, generation=?,
            made_date=?, tube_count=?, tubes_remaining=?,
            storage_location=?, viability_date=?, status=?, notes=?
            WHERE id=?""",
            (label, species,
             f.get('strain') or None,
             f.get('source_type') or None,
             src_lc, src_sl,
             f.get('source_notes') or None,
             int(f.get('generation') or slant['generation'] or 1),
             f.get('made_date') or slant['made_date'],
             int(f.get('tube_count') or slant['tube_count']),
             int(f.get('tubes_remaining') or slant['tubes_remaining']),
             f.get('storage_location') or None,
             f.get('viability_date') or None,
             f.get('status', 'active'),
             f.get('notes') or None,
             slant_id))
        conn.commit()
        conn.close()
        flash('Slant updated.', 'success')
        return redirect(url_for('slant_detail', slant_id=slant_id))
    lc_lots    = conn.execute("SELECT id, species, vendor, lot_number FROM lc_lots ORDER BY species").fetchall()
    all_slants = conn.execute(
        "SELECT id, label, species FROM slants WHERE status='active' AND id!=? ORDER BY species",
        (slant_id,)
    ).fetchall()
    conn.close()
    return render_template('slant_form.html', slant=slant,
                           lc_lots=lc_lots, all_slants=all_slants,
                           source_types=SLANT_SOURCE_TYPES, statuses=SLANT_STATUSES)


@app.route('/slants/<int:slant_id>/use', methods=['POST'])
def slant_use(slant_id):
    init_db()
    conn = get_db()
    slant = conn.execute("SELECT * FROM slants WHERE id=?", (slant_id,)).fetchone()
    if not slant:
        conn.close(); flash('Slant not found.', 'error')
        return redirect(url_for('slants_list'))
    f = request.form
    tubes_used = max(1, int(f.get('tubes_used') or 1))
    use_type   = f.get('use_type') or 'other'
    dest_lc    = int(f['destination_lc_id'])    if f.get('destination_lc_id')    else None
    dest_sl    = int(f['destination_slant_id'])  if f.get('destination_slant_id') else None
    new_remaining = max(0, (slant['tubes_remaining'] or 0) - tubes_used)
    new_status    = 'depleted' if new_remaining == 0 else slant['status']
    conn.execute("""INSERT INTO slant_uses
        (slant_id, use_date, use_type, tubes_used, destination_lc_id, destination_slant_id, notes)
        VALUES (?,?,?,?,?,?,?)""",
        (slant_id, f.get('use_date') or str(date.today()),
         use_type, tubes_used, dest_lc, dest_sl,
         f.get('notes') or None))
    conn.execute("UPDATE slants SET tubes_remaining=?, status=? WHERE id=?",
                 (new_remaining, new_status, slant_id))
    conn.commit()
    conn.close()
    flash(f'{tubes_used} tube(s) logged as used.', 'success')
    return redirect(url_for('slant_detail', slant_id=slant_id))


@app.route('/slants/<int:slant_id>/delete', methods=['POST'])
def slant_delete(slant_id):
    init_db()
    conn = get_db()
    conn.execute("DELETE FROM slant_uses WHERE slant_id=?", (slant_id,))
    conn.execute("DELETE FROM slants WHERE id=?", (slant_id,))
    conn.commit()
    conn.close()
    flash('Slant deleted.', 'success')
    return redirect(url_for('slants_list'))


# ── Flushes ───────────────────────────────────────────────────────────────────
@app.route('/batch/<int:batch_id>/flush/add', methods=['GET','POST'])
def flush_add(batch_id):
    init_db()
    conn = get_db()
    batch = conn.execute("SELECT * FROM batches WHERE id=?", (batch_id,)).fetchone()
    if not batch:
        conn.close(); flash('Batch not found.','error')
        return redirect(url_for('batches'))
    if request.method == 'POST':
        f = request.form
        flush_num = int(f['flush_number'])
        weight_g  = float(f['weight_g'])
        conn.execute("""INSERT INTO flushes
            (batch_id,flush_number,pinning_date,harvest_date,fresh_weight_g,quality_rating,notes)
            VALUES(?,?,?,?,?,?,?)""",
            (batch_id, flush_num,
             f.get('pinning_date') or None,
             f.get('harvest_date') or str(date.today()),
             weight_g,
             int(f['quality_rating']) if f.get('quality_rating') else None,
             f.get('notes') or None))
        conn.execute(
            "UPDATE batches SET total_flushes=?, total_yield_g=total_yield_g+?, status='resting' WHERE id=?",
            (flush_num, weight_g, batch_id))
        conn.commit(); conn.close()
        flash(f"Flush #{flush_num} logged: {weight_g:.0f}g.", 'success')
        return redirect(url_for('batch_detail', batch_id=batch_id))
    next_flush = batch['total_flushes'] + 1
    default_pinning_date = batch['pinning_started_at'] or ''
    conn.close()
    return render_template('flush_form.html', batch=batch, next_flush=next_flush,
                           default_pinning_date=default_pinning_date, flush=None)


# ── Sales ─────────────────────────────────────────────────────────────────────
@app.route('/sales')
def sales_list():
    init_db()
    conn = get_db()
    rows = conn.execute("""
        SELECT s.*, b.label, f.flush_number,
               COALESCE(s.species, b.species) AS display_species
        FROM sales s
        LEFT JOIN batches b ON s.batch_id=b.id
        LEFT JOIN flushes f ON s.flush_id=f.id
        ORDER BY s.sale_date DESC
    """).fetchall()
    total_revenue = sum((r['price_per_lb'] or 0) * (r['fresh_weight_sold_g'] or 0) / 453.592
                        for r in rows)

    # Per-species summary: last 30 days harvested vs sold
    cutoff = str(date.today() - timedelta(days=30))
    harvested = conn.execute("""
        SELECT b.species, SUM(f.fresh_weight_g) AS total_g
        FROM flushes f JOIN batches b ON f.batch_id=b.id
        WHERE f.harvest_date >= ?
        GROUP BY b.species
    """, (cutoff,)).fetchall()
    sold = conn.execute("""
        SELECT COALESCE(s.species, b.species) AS species,
               SUM(s.fresh_weight_sold_g) AS total_g
        FROM sales s LEFT JOIN batches b ON s.batch_id=b.id
        WHERE s.sale_date >= ?
          AND COALESCE(s.species, b.species) IS NOT NULL
        GROUP BY COALESCE(s.species, b.species)
    """, (cutoff,)).fetchall()

    sold_map = {r['species']: r['total_g'] or 0 for r in sold}
    species_summary = []
    for r in harvested:
        sp = r['species']
        harv = r['total_g'] or 0
        sol = sold_map.get(sp, 0)
        species_summary.append({
            'species': sp,
            'harvested_g': harv,
            'sold_g': sol,
            'on_hand_g': max(harv - sol, 0),
        })
    species_summary.sort(key=lambda x: x['on_hand_g'], reverse=True)

    conn.close()
    return render_template('sales_list.html', sales=rows, total_revenue=total_revenue,
                           species_summary=species_summary)


@app.route('/sales/add', methods=['GET','POST'])
@app.route('/sales/add/<int:batch_id>', methods=['GET','POST'])
def sales_add(batch_id=None):
    init_db()
    conn = get_db()
    all_batches = conn.execute("SELECT id,label,species FROM batches ORDER BY id").fetchall()
    selected_batch = conn.execute("SELECT * FROM batches WHERE id=?", (batch_id,)).fetchone() if batch_id else None
    flushes_for_batch = []
    if batch_id:
        flushes_for_batch = conn.execute(
            "SELECT * FROM flushes WHERE batch_id=? ORDER BY flush_number", (batch_id,)).fetchall()
    batch_species_map = {str(b['id']): b['species'] for b in all_batches}

    if request.method == 'POST':
        f = request.form
        bid = int(f['batch_id']) if f.get('batch_id') else None
        species = f.get('species') or None
        fresh_g = float(f['fresh_weight_sold_g']) if f.get('fresh_weight_sold_g') else None
        dried_g = float(f['dried_weight_sold_g']) if f.get('dried_weight_sold_g') else None
        conn.execute("""INSERT INTO sales
            (batch_id,flush_id,sale_date,destination,customer,
             fresh_weight_sold_g,dried_weight_sold_g,price_per_lb,notes,species)
            VALUES(?,?,?,?,?,?,?,?,?,?)""",
            (bid,
             int(f['flush_id']) if f.get('flush_id') else None,
             f.get('sale_date') or str(date.today()),
             f.get('destination') or None,
             f.get('customer') or None,
             fresh_g, dried_g,
             float(f['price_per_lb']) if f.get('price_per_lb') else None,
             f.get('notes') or None,
             species))
        conn.commit(); conn.close()
        flash('Sale recorded.', 'success')
        return redirect(url_for('sales_list'))

    conn.close()
    return render_template('sales_form.html',
        all_batches=all_batches, selected_batch=selected_batch,
        flushes_for_batch=flushes_for_batch, sale=None,
        today=str(date.today()),
        batch_species_map=json.dumps(batch_species_map))


# ── Environment ───────────────────────────────────────────────────────────────
@app.route('/env/log', methods=['GET','POST'])
def env_log():
    init_db()
    chamber = get_primary_chamber()
    if not chamber: return redirect(url_for('setup'))
    conn = get_db()
    active_batches = conn.execute(
        "SELECT id,label,species FROM batches WHERE status NOT IN ('done','contaminated','aborted') ORDER BY id"
    ).fetchall()

    if request.method == 'POST':
        f = request.form
        # B-019: logged_at is local time (like the Govee poll); never let it
        # fall to the column's CURRENT_TIMESTAMP default, which is UTC.
        conn.execute("""INSERT INTO environment_logs
            (chamber_id,logged_at,batch_id,phase,temp_f,humidity_rh,co2_ppm,
             fae_fan_cycles_day,light_hours,misting_count,notes,shelf)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
            (chamber['id'],
             datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
             int(f['batch_id']) if f.get('batch_id') else None,
             f.get('phase','fruiting'),
             float(f['temp_f']), float(f['humidity_rh']),
             float(f['co2_ppm']) if f.get('co2_ppm') else None,
             int(f['fae_fan_cycles_day']) if f.get('fae_fan_cycles_day') else None,
             float(f['light_hours']) if f.get('light_hours') else None,
             int(f['misting_count']) if f.get('misting_count') else None,
             f.get('notes') or None,
             int(f['shelf']) if f.get('shelf') else None))
        conn.commit(); conn.close()
        flash('Environment reading saved.', 'success')
        return redirect(url_for('dashboard'))

    conn.close()
    return render_template('env_log.html', chamber=chamber, active_batches=active_batches, log=None)


_ENV_RESOLUTIONS = (1, 5, 10, 30, 60)

def _aggregate_env_logs(rows, bucket_min):
    """Average readings into fixed-size time buckets. Returns list of dicts."""
    if bucket_min <= 1:
        return [dict(r) for r in rows]
    from math import floor
    buckets = {}
    for row in rows:
        try:
            dt  = datetime.strptime(str(row['logged_at'])[:19], '%Y-%m-%d %H:%M:%S')
            # Floor to bucket boundary using minutes-since-epoch (local, no tz needed)
            epoch_min   = int(dt.timestamp()) // 60
            bucket_min_ = (epoch_min // bucket_min) * bucket_min
            bucket_dt   = datetime.fromtimestamp(bucket_min_ * 60)
            key         = bucket_dt.strftime('%Y-%m-%d %H:%M')
        except Exception:
            continue
        if key not in buckets:
            buckets[key] = {'temp': [], 'hum': [], 'co2': []}
        if row.get('temp_f')      is not None: buckets[key]['temp'].append(row['temp_f'])
        if row.get('humidity_rh') is not None: buckets[key]['hum'].append(row['humidity_rh'])
        if row.get('co2_ppm')     is not None: buckets[key]['co2'].append(row['co2_ppm'])
    result = []
    for key in sorted(buckets):
        b = buckets[key]
        result.append({
            'logged_at':   key,
            'temp_f':      round(sum(b['temp']) / len(b['temp']), 1) if b['temp'] else None,
            'humidity_rh': round(sum(b['hum'])  / len(b['hum']),  1) if b['hum']  else None,
            'co2_ppm':     round(sum(b['co2'])  / len(b['co2']),  0) if b['co2']  else None,
        })
    return result


def _build_harvest_forecast(conn, chamber_id=None):
    """
    Project harvest windows for active batches using SPECIES_TIMELINES midpoints.
    Returns list of dicts sorted by projected_mid date.
    """


    if chamber_id is not None:
        batches = conn.execute(f"""
            SELECT b.*,
                   (SELECT MAX(harvest_date) FROM flushes WHERE batch_id = b.id) AS last_harvest_date
            FROM batches b
            WHERE b.status IN ('colonizing','colonized','pinning','fruiting','resting')
              AND {location_chamber_sql('b')} = ?
            ORDER BY b.id
        """, (chamber_id,)).fetchall()
    else:
        batches = conn.execute("""
            SELECT b.*,
                   (SELECT MAX(harvest_date) FROM flushes WHERE batch_id = b.id) AS last_harvest_date
            FROM batches b
            WHERE b.status IN ('colonizing','colonized','pinning','fruiting','resting')
            ORDER BY b.id
        """).fetchall()

    today = date.today()
    forecast = []

    for b in batches:
        tl = _lookup_timeline(b['species'], conn)   # B-017: species_db fallback

        col_lo, col_hi = tl['colonization_days']
        pin_lo, pin_hi = tl['days_to_pin']
        har_lo, har_hi = tl['days_to_harvest']
        col_mid = (col_lo + col_hi) / 2
        pin_mid = (pin_lo + pin_hi) / 2
        har_mid = (har_lo + har_hi) / 2

        status = b['status']
        proj_mid = proj_lo = proj_hi = None
        confidence = 'Low'
        note = None

        try:
            if status == 'colonizing' and b['inoculation_date']:
                base = date.fromisoformat(b['inoculation_date'][:10])
                proj_mid = base + timedelta(days=round(col_mid + pin_mid + har_mid))
                proj_lo  = base + timedelta(days=col_lo + pin_lo + har_lo)
                proj_hi  = base + timedelta(days=col_hi + pin_hi + har_hi)
                confidence = 'Low'
                note = 'Est. colonization + pin + harvest'

            elif status == 'colonized':
                col_end = b['colonization_end_date'] or b['inoculation_date']
                if not col_end:
                    continue
                base = date.fromisoformat(col_end[:10])
                if b['colonization_end_date']:
                    base = date.fromisoformat(b['colonization_end_date'][:10])
                else:
                    base = date.fromisoformat(b['inoculation_date'][:10]) + timedelta(days=round(col_mid))
                proj_mid = base + timedelta(days=round(pin_mid + har_mid))
                proj_lo  = base + timedelta(days=pin_lo + har_lo)
                proj_hi  = base + timedelta(days=pin_hi + har_hi)
                confidence = 'Medium'
                note = 'Colonized — waiting on pins'

            elif status == 'pinning':
                pin_start = b['pinning_started_at'] or str(today)
                base = date.fromisoformat(pin_start[:10])
                proj_mid = base + timedelta(days=round(har_mid))
                proj_lo  = base + timedelta(days=har_lo)
                proj_hi  = base + timedelta(days=har_hi)
                confidence = 'High'
                note = 'Pinning — harvest window close'

            elif status == 'fruiting':
                if b['pinning_started_at']:
                    pin_date = date.fromisoformat(b['pinning_started_at'][:10])
                    elapsed  = (today - pin_date).days
                    rem_lo   = max(0, har_lo - elapsed)
                    rem_hi   = max(0, har_hi - elapsed)
                    proj_lo  = today + timedelta(days=rem_lo)
                    proj_hi  = today + timedelta(days=rem_hi)
                    proj_mid = today + timedelta(days=round((rem_lo + rem_hi) / 2))
                    note = 'Fruiting — est. remaining days to harvest'
                else:
                    # No pin date recorded — batch is actively fruiting, use half window
                    proj_mid = today + timedelta(days=round(har_mid / 2))
                    proj_lo  = today
                    proj_hi  = today + timedelta(days=har_hi)
                    note = 'Fruiting — harvest window approaching'
                confidence = 'High'

            elif status == 'resting' and b['last_harvest_date']:
                base = date.fromisoformat(b['last_harvest_date'][:10]) + timedelta(days=7)
                proj_mid = base + timedelta(days=round(pin_mid + har_mid))
                proj_lo  = base + timedelta(days=pin_lo + har_lo)
                proj_hi  = base + timedelta(days=pin_hi + har_hi)
                confidence = 'Medium'
                note = 'Next flush after rest'

            else:
                continue

        except (ValueError, TypeError):
            continue

        days_out = (proj_mid - today).days

        def _fmt(d):
            return d.strftime('%b ') + str(d.day)

        if proj_lo.month == proj_hi.month:
            display_range = f"{_fmt(proj_lo)}–{proj_hi.day}"
        else:
            display_range = f"{_fmt(proj_lo)} – {_fmt(proj_hi)}"

        forecast.append({
            'batch_id':      b['id'],
            'label':         b['label'],
            'species':       b['species'],
            'status':        status,
            'proj_mid':      proj_mid,
            'display_mid':   _fmt(proj_mid),
            'display_range': display_range,
            'confidence':    confidence,
            'days_out':      days_out,
            'note':          note,
        })

    forecast.sort(key=lambda x: x['proj_mid'])
    return forecast


@app.route('/env/history')
def env_history():
    init_db()
    conn = get_db()
    all_chambers = conn.execute("SELECT * FROM chambers ORDER BY id").fetchall()
    if not all_chambers:
        conn.close(); return redirect(url_for('setup'))

    # B-009: every chamber stays selectable (history); the default skips retired ones.
    requested_id = request.args.get('chamber_id', type=int)
    chamber = next((c for c in all_chambers if c['id'] == requested_id), None) or default_chamber(conn)

    now = datetime.now()
    default_start = (now - timedelta(hours=24)).strftime('%Y-%m-%dT%H:%M')
    default_end   = now.strftime('%Y-%m-%dT%H:%M')

    start_str = request.args.get('start', default_start)
    end_str   = request.args.get('end',   default_end)
    try:
        res = int(request.args.get('res', 5))
        if res not in _ENV_RESOLUTIONS:
            res = 5
    except (ValueError, TypeError):
        res = 5

    try:
        start_dt = datetime.strptime(start_str[:16], '%Y-%m-%dT%H:%M')
        end_dt   = datetime.strptime(end_str[:16],   '%Y-%m-%dT%H:%M')
    except ValueError:
        start_dt  = now - timedelta(hours=24)
        end_dt    = now
        start_str = start_dt.strftime('%Y-%m-%dT%H:%M')
        end_str   = end_dt.strftime('%Y-%m-%dT%H:%M')

    start_db = start_dt.strftime('%Y-%m-%d %H:%M:%S')
    end_db   = end_dt.strftime('%Y-%m-%d %H:%M:%S')

    logs = conn.execute("""
        SELECT e.*, b.label batch_label FROM environment_logs e
        LEFT JOIN batches b ON e.batch_id=b.id
        WHERE e.chamber_id=? ORDER BY e.logged_at DESC
    """, (chamber['id'],)).fetchall()

    chart_rows = conn.execute("""
        SELECT logged_at, temp_f, humidity_rh, co2_ppm
        FROM environment_logs
        WHERE chamber_id = ? AND logged_at >= ? AND logged_at <= ?
        ORDER BY logged_at ASC
    """, (chamber['id'], start_db, end_db)).fetchall()
    chart_rows = _aggregate_env_logs([dict(r) for r in chart_rows], res)

    recent_batch = conn.execute("""
        SELECT b.target_temp_f, b.target_humidity_rh, b.label, b.species
        FROM environment_logs e
        JOIN batches b ON e.batch_id = b.id
        WHERE e.chamber_id = ?
        ORDER BY e.logged_at DESC LIMIT 1
    """, (chamber['id'],)).fetchone()
    chart_data = {
        'labels':          [r['logged_at'][:16] for r in chart_rows],
        'temp':            [r['temp_f']      for r in chart_rows],
        'humidity':        [r['humidity_rh'] for r in chart_rows],
        'target_temp':     recent_batch['target_temp_f']      if recent_batch else chamber['target_temp_f'],
        'target_humidity': recent_batch['target_humidity_rh'] if recent_batch else chamber['target_humidity_rh'],
        'target_batch':    f"{recent_batch['label']} ({recent_batch['species']})" if recent_batch else None,
    }
    conn.close()
    return render_template('env_history.html', chamber=chamber, all_chambers=all_chambers,
                           logs=logs, chart_data=chart_data,
                           start_str=start_str, end_str=end_str,
                           res=res, resolutions=_ENV_RESOLUTIONS)


# ── Report ────────────────────────────────────────────────────────────────────
@app.route('/report')
def report():
    init_db()
    conn = get_db()
    batches = conn.execute("SELECT * FROM batches ORDER BY id").fetchall()
    all_flushes = conn.execute("""
        SELECT f.*, b.label, b.species, b.dry_weight_g FROM flushes f
        JOIN batches b ON f.batch_id=b.id ORDER BY b.id, f.flush_number
    """).fetchall()

    # Contamination breakdown: rate by stage × appearance
    all_contam_events = conn.execute("SELECT * FROM contamination_events").fetchall()
    _contam_breakdown = {}
    for ev in all_contam_events:
        key = (ev['stage'], ev['appearance'] or 'unknown')
        _contam_breakdown[key] = _contam_breakdown.get(key, 0) + 1
    contam_breakdown = sorted(_contam_breakdown.items(), key=lambda x: -x[1])
    total_batches_cnt = len(batches)
    contam_batch_ids = {ev['batch_id'] for ev in all_contam_events}
    contam_rate_pct = round(len(contam_batch_ids) / total_batches_cnt * 100, 1) if total_batches_cnt else 0

    # Build flush degradation chart: one dataset per batch
    batch_map = {b['id']: b for b in batches}
    max_flush = max((f['flush_number'] for f in all_flushes), default=0)
    COLORS = ['#3fb950','#58a6ff','#bc8cff','#ff7b72','#d29922','#39d353','#f0883e']
    degradation_datasets = []
    for i, b in enumerate(batches):
        b_flushes = [f for f in all_flushes if f['batch_id'] == b['id']]
        if not b_flushes: continue
        flush_map = {f['flush_number']: f['fresh_weight_g'] for f in b_flushes}
        data = [flush_map.get(n) for n in range(1, max_flush + 1)]
        col = COLORS[i % len(COLORS)]
        degradation_datasets.append({
            'label': b['label'],
            'data': data,
            'borderColor': col,
            'backgroundColor': col + '22',
            'tension': 0.3, 'pointRadius': 5,
            'spanGaps': True,
        })

    # Yield bar chart: stacked by flush
    bar_datasets = []
    for fi in range(1, max_flush + 1):
        weights = []
        for b in batches:
            fdata = next((f for f in all_flushes if f['batch_id']==b['id'] and f['flush_number']==fi), None)
            weights.append(fdata['fresh_weight_g'] if fdata else 0)
        col = COLORS[(fi-1) % len(COLORS)]
        bar_datasets.append({'label': f'Flush {fi}', 'data': weights,
                              'backgroundColor': col+'99', 'borderColor': col, 'borderWidth':1})

    # Harvest timing scatter: days pin→harvest vs quality, grouped by species
    _timing_by_species = {}
    for _f in all_flushes:
        if _f['pinning_date'] and _f['harvest_date'] and _f['quality_rating']:
            try:
                _d1 = date.fromisoformat(_f['pinning_date'][:10])
                _d2 = date.fromisoformat(_f['harvest_date'][:10])
                _days = (_d2 - _d1).days
                if _days >= 0:
                    _sp = _f['species'] or 'Unknown'
                    _timing_by_species.setdefault(_sp, []).append({
                        'x': _days, 'y': _f['quality_rating'],
                        'label': _f['label'], 'flush': _f['flush_number'],
                    })
            except Exception:
                pass
    _SCATTER_COLORS = ['#3fb950','#58a6ff','#bc8cff','#ff7b72','#d29922','#f0883e','#39d353']
    harvest_timing_datasets = [
        {
            'label': _sp,
            'data': _pts,
            'backgroundColor': _SCATTER_COLORS[_i % len(_SCATTER_COLORS)] + 'cc',
            'borderColor':     _SCATTER_COLORS[_i % len(_SCATTER_COLORS)],
            'pointRadius': 7, 'pointHoverRadius': 9,
        }
        for _i, (_sp, _pts) in enumerate(sorted(_timing_by_species.items()))
    ]

    # Expenses: per-batch direct costs and operation-wide breakdown
    _exp_batch_rows = conn.execute(
        "SELECT batch_id, SUM(amount) AS total FROM expense_logs "
        "WHERE batch_id IS NOT NULL GROUP BY batch_id"
    ).fetchall()
    _expenses_by_batch = {r['batch_id']: r['total'] for r in _exp_batch_rows}

    _exp_cat_rows = conn.execute(
        "SELECT category, SUM(amount) AS total FROM expense_logs GROUP BY category"
    ).fetchall()
    _exp_by_cat  = {r['category']: r['total'] for r in _exp_cat_rows}
    _total_expenses = sum(_exp_by_cat.values())

    # Labor hours per batch
    _labor_rows = conn.execute(
        "SELECT batch_id, SUM(hours) AS total FROM labor_logs WHERE batch_id IS NOT NULL GROUP BY batch_id"
    ).fetchall()
    _labor_by_batch = {r['batch_id']: r['total'] for r in _labor_rows}

    # Sales revenue per batch (actual)
    _sales_rows = conn.execute(
        "SELECT s.batch_id, SUM(s.fresh_weight_sold_g) AS sold_g, "
        "       SUM((s.price_per_lb / 453.592) * s.fresh_weight_sold_g) AS revenue "
        "FROM sales s WHERE s.price_per_lb IS NOT NULL GROUP BY s.batch_id"
    ).fetchall()
    _sales_by_batch = {r['batch_id']: {'sold_g': r['sold_g'] or 0, 'revenue': r['revenue'] or 0}
                       for r in _sales_rows}

    # FMV price per species
    _price_rows = conn.execute("SELECT species, price_per_lb FROM species_prices").fetchall()
    _fmv = {r['species']: r['price_per_lb'] for r in _price_rows}

    def _batch_revenue(b):
        sp        = _sales_by_batch.get(b['id'], {})
        actual    = sp.get('revenue', 0)
        sold_g    = sp.get('sold_g', 0)
        unsold_g  = max((b['total_yield_g'] or 0) - sold_g, 0)
        imputed   = (unsold_g / 453.592) * _fmv.get(b['species'], 0)
        return actual + imputed

    def _dollars_per_hr(b):
        labor = _labor_by_batch.get(b['id'], 0)
        if not labor:
            return None
        return round(_batch_revenue(b) / labor, 2)

    # Operation-wide P&L totals — real (actual sales) and theoretical (FMV × all yield)
    _real_revenue          = sum(sp.get('revenue', 0) for sp in _sales_by_batch.values())
    _theoretical_revenue   = sum(
        ((b['total_yield_g'] or 0) / 453.592) * _fmv.get(b['species'], 0)
        for b in batches
    )
    _total_labor_hr = conn.execute("SELECT COALESCE(SUM(hours),0) FROM labor_logs").fetchone()[0]
    _net_real        = _real_revenue        - _total_expenses
    _net_theoretical = _theoretical_revenue - _total_expenses
    _dph_real        = round(_net_real        / _total_labor_hr, 2) if _total_labor_hr else None
    _dph_theoretical = round(_net_theoretical / _total_labor_hr, 2) if _total_labor_hr else None

    # BE ranking
    be_ranking = sorted(
        [(b, bio_efficiency(b['total_yield_g'], b['dry_weight_g']), _dollars_per_hr(b)) for b in batches],
        key=lambda x: (x[1] or -1), reverse=True)

    def _avg_be(rows):
        vals = [be for _, be, _ in rows if be is not None]
        return round(sum(vals) / len(vals), 1) if vals else None

    sourced_be_avg = _avg_be([(b, be, d) for b, be, d in be_ranking if b['sourced_block']])
    self_be_avg    = _avg_be([(b, be, d) for b, be, d in be_ranking if not b['sourced_block']])

    # Sales summary
    sales = conn.execute("""
        SELECT s.*, b.label, b.species FROM sales s
        JOIN batches b ON s.batch_id=b.id ORDER BY s.sale_date DESC
    """).fetchall()
    total_revenue = sum((s['price_per_lb'] or 0) * (s['fresh_weight_sold_g'] or 0) / 453.592
                        for s in sales)
    total_sold_fresh = sum(s['fresh_weight_sold_g'] or 0 for s in sales)
    total_sold_dried  = sum(s['dried_weight_sold_g'] or 0 for s in sales)

    env_stats = conn.execute("""
        SELECT AVG(temp_f) at, MIN(temp_f) nt, MAX(temp_f) xt,
               AVG(humidity_rh) ah, MIN(humidity_rh) nh, MAX(humidity_rh) xh,
               COUNT(*) cnt FROM environment_logs
    """).fetchone()

    total_yield = sum(b['total_yield_g'] for b in batches)
    conn.close()
    return render_template('report.html',
        batches=batches, all_flushes=all_flushes,
        be_ranking=be_ranking,
        sourced_be_avg=sourced_be_avg, self_be_avg=self_be_avg,
        bar_chart={'labels': [b['label'] for b in batches], 'datasets': bar_datasets},
        degradation_chart={'datasets': degradation_datasets,
                           'labels': [f'Flush {i}' for i in range(1, max_flush+1)]},
        harvest_timing_chart={'datasets': harvest_timing_datasets},
        env_stats=env_stats, total_yield=total_yield,
        contam_breakdown=contam_breakdown, contam_rate_pct=contam_rate_pct,
        sales=sales, total_revenue=total_revenue,
        total_sold_fresh=total_sold_fresh, total_sold_dried=total_sold_dried,
        pnl={'real_revenue': _real_revenue, 'theoretical_revenue': _theoretical_revenue,
             'total_expenses': _total_expenses, 'exp_by_cat': _exp_by_cat,
             'net_real': _net_real, 'net_theoretical': _net_theoretical,
             'total_labor_hr': _total_labor_hr,
             'dph_real': _dph_real, 'dph_theoretical': _dph_theoretical})


# ── Species Database ──────────────────────────────────────────────────────────

DIFFICULTY_LEVELS = ['beginner', 'intermediate', 'advanced']

@app.route('/species')
def species_list():
    init_db()
    conn = get_db()
    q      = request.args.get('q', '').strip()
    letter = request.args.get('letter', '').upper()
    sql    = "SELECT * FROM species_db"
    params = []
    conditions = []
    if q:
        conditions.append("(common_name LIKE ? OR scientific_name LIKE ? OR strain LIKE ?)")
        params += [f'%{q}%', f'%{q}%', f'%{q}%']
    if letter:
        conditions.append("UPPER(common_name) LIKE ?")
        params.append(f'{letter}%')
    if conditions:
        sql += ' WHERE ' + ' AND '.join(conditions)
    sql += ' ORDER BY common_name COLLATE NOCASE'
    species = conn.execute(sql, params).fetchall()
    total   = conn.execute("SELECT COUNT(*) FROM species_db").fetchone()[0]
    conn.close()
    return render_template('species_list.html', species=species, total=total,
                           q=q, letter=letter,
                           letters='ABCDEFGHIJKLMNOPQRSTUVWXYZ')


@app.route('/species/<int:sp_id>')
def species_detail(sp_id):
    conn = get_db()
    sp   = conn.execute("SELECT * FROM species_db WHERE id=?", (sp_id,)).fetchone()
    conn.close()
    if not sp:
        flash('Species not found.', 'error')
        return redirect(url_for('species_list'))
    return render_template('species_detail.html', sp=sp)


@app.route('/species/<int:sp_id>/edit', methods=['GET', 'POST'])
def species_edit(sp_id):
    conn = get_db()
    sp   = conn.execute("SELECT * FROM species_db WHERE id=?", (sp_id,)).fetchone()
    if not sp:
        conn.close(); flash('Species not found.', 'error')
        return redirect(url_for('species_list'))
    if request.method == 'POST':
        f = request.form
        conn.execute("""UPDATE species_db SET
            common_name=?, scientific_name=?, strain=?,
            difficulty=?,
            fruiting_temp_lo_f=?, fruiting_temp_hi_f=?,
            colonization_temp_lo_f=?, colonization_temp_hi_f=?,
            humidity_lo_rh=?, humidity_hi_rh=?,
            co2_lo_ppm=?, co2_hi_ppm=?,
            substrate_notes=?, description=?, notes=?, updated_at=?
            WHERE id=?""",
            (f.get('common_name', '').strip() or sp['common_name'],
             f.get('scientific_name') or None,
             f.get('strain') or None,
             f.get('difficulty') or None,
             float(f['fruiting_temp_lo_f'])      if f.get('fruiting_temp_lo_f')      else None,
             float(f['fruiting_temp_hi_f'])      if f.get('fruiting_temp_hi_f')      else None,
             float(f['colonization_temp_lo_f'])  if f.get('colonization_temp_lo_f')  else None,
             float(f['colonization_temp_hi_f'])  if f.get('colonization_temp_hi_f')  else None,
             float(f['humidity_lo_rh'])          if f.get('humidity_lo_rh')          else None,
             float(f['humidity_hi_rh'])          if f.get('humidity_hi_rh')          else None,
             float(f['co2_lo_ppm'])              if f.get('co2_lo_ppm')              else None,
             float(f['co2_hi_ppm'])              if f.get('co2_hi_ppm')              else None,
             f.get('substrate_notes') or None,
             f.get('description') or None,
             f.get('notes') or None,
             str(date.today()),
             sp_id))
        conn.commit(); conn.close()
        clear_species_db_cache()   # B-017: alerts / briefing see the edit now
        flash('Species updated.', 'success')
        return redirect(url_for('species_detail', sp_id=sp_id))
    conn.close()
    return render_template('species_edit.html', sp=sp, difficulties=DIFFICULTY_LEVELS)


@app.route('/species/add', methods=['GET', 'POST'])
def species_add():
    init_db()
    conn = get_db()
    if request.method == 'POST':
        f = request.form
        conn.execute("""INSERT INTO species_db
            (common_name, scientific_name, strain, difficulty,
             fruiting_temp_lo_f, fruiting_temp_hi_f,
             colonization_temp_lo_f, colonization_temp_hi_f,
             humidity_lo_rh, humidity_hi_rh,
             co2_lo_ppm, co2_hi_ppm,
             substrate_notes, description, notes)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (f.get('common_name', '').strip(),
             f.get('scientific_name') or None,
             f.get('strain') or None,
             f.get('difficulty') or None,
             float(f['fruiting_temp_lo_f'])      if f.get('fruiting_temp_lo_f')      else None,
             float(f['fruiting_temp_hi_f'])      if f.get('fruiting_temp_hi_f')      else None,
             float(f['colonization_temp_lo_f'])  if f.get('colonization_temp_lo_f')  else None,
             float(f['colonization_temp_hi_f'])  if f.get('colonization_temp_hi_f')  else None,
             float(f['humidity_lo_rh'])          if f.get('humidity_lo_rh')          else None,
             float(f['humidity_hi_rh'])          if f.get('humidity_hi_rh')          else None,
             float(f['co2_lo_ppm'])              if f.get('co2_lo_ppm')              else None,
             float(f['co2_hi_ppm'])              if f.get('co2_hi_ppm')              else None,
             f.get('substrate_notes') or None,
             f.get('description') or None,
             f.get('notes') or None))
        conn.commit(); conn.close()
        clear_species_db_cache()   # B-017
        flash('Species added.', 'success')
        return redirect(url_for('species_list'))
    conn.close()
    return render_template('species_edit.html', sp=None, difficulties=DIFFICULTY_LEVELS)


@app.route('/species/<int:sp_id>/delete', methods=['POST'])
def species_delete(sp_id):
    conn = get_db()
    conn.execute("DELETE FROM species_db WHERE id=?", (sp_id,))
    conn.commit(); conn.close()
    clear_species_db_cache()   # B-017
    flash('Species deleted.', 'success')
    return redirect(url_for('species_list'))


# ── Vendors ───────────────────────────────────────────────────────────────────

VENDOR_CATEGORIES = ['spawn', 'substrate', 'liquid culture', 'blocks', 'equipment', 'consumables', 'packaging', 'other']

def _get_vendors(conn):
    return conn.execute("SELECT * FROM vendors ORDER BY name COLLATE NOCASE").fetchall()

@app.route('/vendors')
def vendors_list():
    init_db()
    conn = get_db()
    vendors = conn.execute("""
        SELECT v.*,
          (SELECT COUNT(*) FROM expense_logs e WHERE e.vendor_id = v.id) AS expense_count,
          (SELECT COUNT(*) FROM batches b     WHERE b.vendor_id  = v.id) AS batch_count,
          (SELECT COUNT(*) FROM lc_lots l     WHERE l.vendor_id  = v.id) AS lc_count
        FROM vendors v ORDER BY v.name COLLATE NOCASE
    """).fetchall()
    conn.close()
    return render_template('vendors.html', vendors=vendors,
                           categories=VENDOR_CATEGORIES)

@app.route('/vendors/add', methods=['GET', 'POST'])
def vendor_add():
    init_db()
    conn = get_db()
    if request.method == 'POST':
        f = request.form
        cats = ','.join(request.form.getlist('categories'))
        conn.execute(
            "INSERT INTO vendors (name, categories, website, phone, email, notes) "
            "VALUES (?,?,?,?,?,?)",
            (f.get('name', '').strip(),
             cats or None,
             f.get('website') or None,
             f.get('phone')   or None,
             f.get('email')   or None,
             f.get('notes')   or None)
        )
        conn.commit(); conn.close()
        flash('Vendor added.', 'success')
        return redirect(url_for('vendors_list'))
    conn.close()
    return render_template('vendor_form.html', vendor=None,
                           categories=VENDOR_CATEGORIES, selected=[])

@app.route('/vendors/<int:vendor_id>/edit', methods=['GET', 'POST'])
def vendor_edit(vendor_id):
    conn = get_db()
    vendor = conn.execute("SELECT * FROM vendors WHERE id=?", (vendor_id,)).fetchone()
    if not vendor:
        conn.close(); flash('Vendor not found.', 'error')
        return redirect(url_for('vendors_list'))
    if request.method == 'POST':
        f = request.form
        cats = ','.join(request.form.getlist('categories'))
        conn.execute(
            "UPDATE vendors SET name=?, categories=?, website=?, phone=?, email=?, notes=? WHERE id=?",
            (f.get('name', '').strip(),
             cats or None,
             f.get('website') or None,
             f.get('phone')   or None,
             f.get('email')   or None,
             f.get('notes')   or None,
             vendor_id)
        )
        conn.commit(); conn.close()
        flash('Vendor updated.', 'success')
        return redirect(url_for('vendors_list'))
    selected = [c.strip() for c in (vendor['categories'] or '').split(',') if c.strip()]
    conn.close()
    return render_template('vendor_form.html', vendor=vendor,
                           categories=VENDOR_CATEGORIES, selected=selected)

@app.route('/vendors/<int:vendor_id>/delete', methods=['POST'])
def vendor_delete(vendor_id):
    conn = get_db()
    conn.execute("UPDATE expense_logs SET vendor_id=NULL WHERE vendor_id=?", (vendor_id,))
    conn.execute("UPDATE batches      SET vendor_id=NULL WHERE vendor_id=?", (vendor_id,))
    conn.execute("UPDATE lc_lots      SET vendor_id=NULL WHERE vendor_id=?", (vendor_id,))
    conn.execute("DELETE FROM vendors WHERE id=?", (vendor_id,))
    conn.commit(); conn.close()
    flash('Vendor deleted.', 'success')
    return redirect(url_for('vendors_list'))


# ── Expenses ──────────────────────────────────────────────────────────────────

EXPENSE_CATEGORIES = ['substrate', 'spawn', 'fruiting blocks', 'consumables', 'equipment', 'packaging', 'overhead']

@app.route('/expenses')
def expenses_list():
    init_db()
    conn = get_db()
    logs = conn.execute("""
        SELECT e.*, b.label AS batch_label, v.name AS vendor_name
        FROM expense_logs e
        LEFT JOIN batches b ON e.batch_id = b.id
        LEFT JOIN vendors v ON e.vendor_id = v.id
        ORDER BY e.expense_date DESC, e.created_at DESC
    """).fetchall()
    batches = conn.execute(
        "SELECT id, label, species FROM batches ORDER BY label"
    ).fetchall()
    total_spent = sum(r['amount'] for r in logs)
    month_start = str(date.today().replace(day=1))
    month_spent = sum(r['amount'] for r in logs if r['expense_date'] >= month_start)
    by_category = {}
    for r in logs:
        by_category[r['category']] = by_category.get(r['category'], 0) + r['amount']
    vendors = _get_vendors(conn)
    conn.close()
    return render_template('expenses.html', logs=logs, batches=batches,
                           total_spent=total_spent, month_spent=month_spent,
                           by_category=by_category, vendors=vendors,
                           categories=EXPENSE_CATEGORIES, today=str(date.today()))


@app.route('/expenses/add', methods=['POST'])
def expense_add():
    init_db()
    conn = get_db()
    f = request.form
    batch_ids = [int(x) for x in request.form.getlist('batch_id') if x]
    total     = float(f['amount'])
    exp_date  = f.get('expense_date') or str(date.today())
    category  = f.get('category') or 'overhead'
    vendor    = f.get('vendor') or None
    notes     = f.get('notes') or None

    vendor_id = int(request.form['vendor_id']) if request.form.get('vendor_id') else None
    if not batch_ids:
        conn.execute(
            "INSERT INTO expense_logs (expense_date, amount, category, batch_id, vendor_id, vendor, notes) "
            "VALUES (?,?,?,?,?,?,?)",
            (exp_date, total, category, None, vendor_id, vendor, notes)
        )
        flash('Expense logged.', 'success')
    else:
        split = round(total / len(batch_ids), 2)
        for bid in batch_ids:
            conn.execute(
                "INSERT INTO expense_logs (expense_date, amount, category, batch_id, vendor_id, vendor, notes) "
                "VALUES (?,?,?,?,?,?,?)",
                (exp_date, split, category, bid, vendor_id, vendor, notes)
            )
        if len(batch_ids) > 1:
            flash(f'${total:.2f} split evenly — ${split:.2f} logged to each of {len(batch_ids)} batches.', 'success')
        else:
            flash('Expense logged.', 'success')

    conn.commit(); conn.close()
    return redirect(url_for('expenses_list'))


@app.route('/expenses/<int:exp_id>/edit', methods=['POST'])
def expense_edit(exp_id):
    conn = get_db()
    f = request.form
    vendor_id = int(f['vendor_id']) if f.get('vendor_id') else None
    conn.execute(
        "UPDATE expense_logs SET expense_date=?, amount=?, category=?, batch_id=?, vendor_id=?, vendor=?, notes=? "
        "WHERE id=?",
        (f.get('expense_date') or str(date.today()),
         float(f['amount']),
         f.get('category') or 'overhead',
         f.get('batch_id') or None,
         vendor_id,
         f.get('vendor') or None,
         f.get('notes') or None,
         exp_id)
    )
    conn.commit(); conn.close()
    flash('Expense updated.', 'success')
    return redirect(url_for('expenses_list'))


@app.route('/expenses/<int:exp_id>/delete', methods=['POST'])
def expense_delete(exp_id):
    conn = get_db()
    conn.execute("DELETE FROM expense_logs WHERE id=?", (exp_id,))
    conn.commit(); conn.close()
    flash('Expense deleted.', 'success')
    return redirect(url_for('expenses_list'))


# ── Labor & Species Prices ────────────────────────────────────────────────────

LABOR_ACTIVITIES = ['harvesting', 'inoculation', 'setup', 'overhead', 'other']

@app.route('/labor')
def labor_list():
    init_db()
    conn = get_db()
    logs = conn.execute("""
        SELECT l.*, b.label AS batch_label
        FROM labor_logs l
        LEFT JOIN batches b ON l.batch_id = b.id
        ORDER BY l.logged_date DESC, l.created_at DESC
    """).fetchall()
    batches = conn.execute(
        "SELECT id, label, species FROM batches ORDER BY label"
    ).fetchall()
    total_hours = sum(r['hours'] for r in logs)
    month_start = str(date.today().replace(day=1))
    month_hours = sum(r['hours'] for r in logs if r['logged_date'] >= month_start)
    conn.close()

    # Build display items: group rows sharing a group_id into one collapsible item
    display_items = []
    seen_groups = set()
    grouped = {}
    for log in logs:
        gid = log['group_id']
        if gid:
            grouped.setdefault(gid, []).append(log)
    for log in logs:
        gid = log['group_id']
        if gid is None:
            display_items.append({'type': 'single', 'log': log})
        elif gid not in seen_groups:
            seen_groups.add(gid)
            rows = grouped[gid]
            display_items.append({
                'type': 'group',
                'group_id': gid,
                'logged_date': log['logged_date'],
                'activity': log['activity'],
                'total_hours': sum(r['hours'] for r in rows),
                'per_batch_hours': log['hours'],
                'count': len(rows),
                'notes': log['notes'],
                'rows': rows,
            })

    return render_template('labor.html', logs=logs, batches=batches,
                           display_items=display_items,
                           total_hours=total_hours, month_hours=month_hours,
                           activities=LABOR_ACTIVITIES, today=str(date.today()))


@app.route('/labor/add', methods=['POST'])
def labor_add():
    init_db()
    conn = get_db()
    f = request.form
    total     = float(f['hours'])
    log_date  = f.get('logged_date') or str(date.today())
    activity  = f.get('activity') or 'other'
    notes     = f.get('notes') or None
    batch_val = f.get('batch_id') or None

    if batch_val == '__all_active__':
        active_ids = [r['id'] for r in conn.execute(
            "SELECT id FROM batches WHERE status NOT IN ('done','contaminated','aborted') ORDER BY id"
        ).fetchall()]
        if active_ids:
            split = total / len(active_ids)
            gid = str(uuid.uuid4())
            for bid in active_ids:
                conn.execute(
                    "INSERT INTO labor_logs (batch_id, logged_date, hours, activity, notes, group_id) VALUES (?,?,?,?,?,?)",
                    (bid, log_date, split, activity, notes, gid)
                )
            flash(f'{total:.2g}h split evenly across {len(active_ids)} active batches.', 'success')
        else:
            flash('No active batches found — entry not logged.', 'error')
    else:
        conn.execute(
            "INSERT INTO labor_logs (batch_id, logged_date, hours, activity, notes) VALUES (?,?,?,?,?)",
            (batch_val, log_date, total, activity, notes)
        )
        flash('Labor entry logged.', 'success')
    conn.commit(); conn.close()
    return redirect(url_for('labor_list'))


@app.route('/labor/<int:log_id>/edit', methods=['POST'])
def labor_edit(log_id):
    conn = get_db()
    f = request.form
    conn.execute(
        "UPDATE labor_logs SET batch_id=?, logged_date=?, hours=?, activity=?, notes=? WHERE id=?",
        (f.get('batch_id') or None,
         f.get('logged_date') or str(date.today()),
         float(f['hours']),
         f.get('activity') or 'other',
         f.get('notes') or None,
         log_id)
    )
    conn.commit(); conn.close()
    flash('Labor entry updated.', 'success')
    return redirect(url_for('labor_list'))


@app.route('/labor/<int:log_id>/delete', methods=['POST'])
def labor_delete(log_id):
    conn = get_db()
    conn.execute("DELETE FROM labor_logs WHERE id=?", (log_id,))
    conn.commit(); conn.close()
    flash('Labor entry deleted.', 'success')
    return redirect(url_for('labor_list'))


@app.route('/labor/group/<group_id>/delete', methods=['POST'])
def labor_group_delete(group_id):
    conn = get_db()
    n = conn.execute("SELECT COUNT(*) FROM labor_logs WHERE group_id=?", (group_id,)).fetchone()[0]
    conn.execute("DELETE FROM labor_logs WHERE group_id=?", (group_id,))
    conn.commit(); conn.close()
    flash(f'Split deleted — {n} entries removed.', 'success')
    return redirect(url_for('labor_list'))


@app.route('/species-prices', methods=['GET', 'POST'])
def species_prices():
    init_db()
    conn = get_db()
    if request.method == 'POST':
        for key, val in request.form.items():
            if key.startswith('price_'):
                sp = key[6:].replace('_', ' ')
                try:
                    price = float(val)
                    conn.execute(
                        "INSERT INTO species_prices (species, price_per_lb, updated_at) VALUES (?,?,?) "
                        "ON CONFLICT(species) DO UPDATE SET price_per_lb=excluded.price_per_lb, updated_at=excluded.updated_at",
                        (sp, price, str(date.today()))
                    )
                except (ValueError, TypeError):
                    pass
        conn.commit()
        flash('Species prices saved.', 'success')
        conn.close()
        return redirect(url_for('species_prices'))
    prices = conn.execute("SELECT * FROM species_prices ORDER BY species").fetchall()
    conn.close()
    return render_template('species_prices.html', prices=prices)


# ── Chamber management ────────────────────────────────────────────────────────

@app.route('/chambers')
def chambers_list():
    conn = get_db()
    chambers = conn.execute("SELECT * FROM chambers ORDER BY id").fetchall()
    # B-010: open blocks by location (colonizing blocks count in their incubator).
    loc = location_chamber_sql('')
    batch_counts = {r[0]: r[1] for r in conn.execute(
        f"SELECT {loc} AS loc, COUNT(*) FROM batches "
        "WHERE (status IS NULL OR status NOT IN ('done','contaminated','aborted')) "
        f"AND {loc} IS NOT NULL GROUP BY loc"
    ).fetchall()}
    conn.close()
    # All chambers are listed (history); the template marks retired ones.
    return render_template('chambers_list.html', chambers=chambers,
                           batch_counts=batch_counts, chamber_types=CHAMBER_TYPES)


@app.route('/chambers/new', methods=['GET', 'POST'])
def chamber_add():
    if request.method == 'POST':
        f = request.form
        conn = get_db()
        conn.execute(
            "INSERT INTO chambers(name,location,chamber_type,target_temp_f,target_humidity_rh,notes) "
            "VALUES(?,?,?,?,?,?)",
            (f.get('name') or 'Chamber',
             f.get('location') or None,
             f.get('chamber_type') or None,
             # B-014: blank = no target, not 72 / 90.
             _form_float(f, 'target_temp'),
             _form_float(f, 'target_humidity'),
             f.get('notes') or None))
        conn.commit(); conn.close()
        flash('Chamber added.', 'success')
        return redirect(url_for('chambers_list'))
    return render_template('chamber_form.html', chamber=None, chamber_types=CHAMBER_TYPES)


@app.route('/chambers/<int:chamber_id>/edit', methods=['GET', 'POST'])
def chamber_edit(chamber_id):
    conn = get_db()
    chamber = conn.execute("SELECT * FROM chambers WHERE id=?", (chamber_id,)).fetchone()
    if not chamber:
        conn.close(); flash('Chamber not found.', 'error')
        return redirect(url_for('chambers_list'))
    if request.method == 'POST':
        f = request.form
        retired_at = (f.get('retired_at') or '').strip() or None  # B-009: blank = active
        if retired_at:
            try:
                retired_at = date.fromisoformat(retired_at).isoformat()
            except ValueError:
                conn.close(); flash('Retired date must be YYYY-MM-DD.', 'error')
                return redirect(url_for('chamber_edit', chamber_id=chamber_id))
        if retired_at and not is_retired(chamber):
            # B-010: refuse retiring a chamber that still holds open blocks (by location).
            held = [r[0] for r in conn.execute(
                f"SELECT label FROM batches WHERE {location_chamber_sql('')}=? "
                "AND (status IS NULL OR status NOT IN ('done','contaminated','aborted')) ORDER BY label",
                (chamber_id,))]
            if held:
                conn.close()
                flash(f"{chamber['name']} still holds open blocks: {', '.join(held)}. "
                      "Move or end them before retiring it.", 'error')
                return redirect(url_for('chamber_edit', chamber_id=chamber_id))
        conn.execute(
            "UPDATE chambers SET name=?,location=?,chamber_type=?,target_temp_f=?,target_humidity_rh=?,notes=?,retired_at=? WHERE id=?",
            (f.get('name') or chamber['name'],
             f.get('location') or None,
             f.get('chamber_type') or None,
             # B-010 / B-014: blank = no target (an incubator has no humidity target), not 72 / 90.
             _form_float(f, 'target_temp'),
             _form_float(f, 'target_humidity'),
             f.get('notes') or None,
             retired_at,
             chamber_id))
        conn.commit(); conn.close()
        flash('Chamber updated.', 'success')
        return redirect(url_for('chambers_list'))
    conn.close()
    return render_template('chamber_form.html', chamber=chamber, chamber_types=CHAMBER_TYPES)


# Legacy redirect so old /setup/edit bookmarks still work
@app.route('/setup/edit')
def chamber_edit_legacy():
    ch = get_primary_chamber()
    if ch:
        return redirect(url_for('chamber_edit', chamber_id=ch['id']))
    return redirect(url_for('setup'))


@app.route('/batch/<int:batch_id>/edit', methods=['GET','POST'])
def batch_edit(batch_id):
    conn = get_db()
    batch = conn.execute("SELECT * FROM batches WHERE id=?", (batch_id,)).fetchone()
    if not batch:
        conn.close(); flash('Batch not found.','error')
        return redirect(url_for('batches'))
    chamber = get_primary_chamber()
    # B-009: active chambers plus whatever chamber(s) this batch is already in,
    # so a batch in a retired chamber can still be edited without moving it.
    current_ids = {batch['chamber_id'], batch['colonization_chamber_id']} - {None}
    all_chambers = [ch for ch in conn.execute("SELECT * FROM chambers ORDER BY id").fetchall()
                    if not is_retired(ch) or ch['id'] in current_ids]
    all_substrate_batches = _substrate_batches_with_count(conn)
    all_vendors = _get_vendors(conn)
    all_grain_jars = conn.execute(
        "SELECT g.id, g.species, g.inoculation_date, g.outcome, l.vendor "
        "FROM grain_jars g LEFT JOIN lc_lots l ON g.lc_lot_id=l.id "
        "ORDER BY g.inoculation_date DESC"
    ).fetchall()
    if request.method == 'POST':
        f = request.form
        edit_chamber_id = int(f['chamber_id']) if f.get('chamber_id') else batch['chamber_id']
        edit_colon_id = int(f['colonization_chamber_id']) if f.get('colonization_chamber_id') else None
        allowed = {ch['id'] for ch in all_chambers}
        if edit_chamber_id not in allowed | {None} or (edit_colon_id is not None and edit_colon_id not in allowed):
            conn.close()
            flash('That chamber is retired or missing; pick an active one.', 'error')
            return redirect(url_for('batch_edit', batch_id=batch_id))
        species = f.get('species_custom','').strip() if f.get('species') == '__other__' else f.get('species','')
        if f.get('species') == '__other__' and species:
            conn.execute("INSERT OR IGNORE INTO custom_species(name) VALUES(?)", (species,))
        substrate_other = f.get('substrate_other', '').strip() or None
        if substrate_other:
            conn.execute("INSERT OR IGNORE INTO custom_substrate_other(value) VALUES(?)", (substrate_other,))
        spawn_source = f.get('spawn_source', '').strip() or None
        if spawn_source:
            conn.execute("INSERT OR IGNORE INTO custom_spawn_source(value) VALUES(?)", (spawn_source,))
        # B-010: a blank target stays NULL (a block in incubation may have none yet).
        edit_temp = float(f['target_temp']) if (f.get('target_temp') or '').strip() else None
        edit_hum = float(f['target_humidity']) if (f.get('target_humidity') or '').strip() else None
        conn.execute("""UPDATE batches SET
            chamber_id=?,label=?,species=?,strain=?,
            colonization_chamber_id=?,
            target_temp_f=?,target_humidity_rh=?,
            dry_weight_g=?,moisture_pct=?,straw_pct=?,hardwood_pct=?,bran_pct=?,
            gypsum_pct=?,coco_pct=?,substrate_other=?,substrate_notes=?,
            steril_method=?,steril_temp_f=?,steril_duration_min=?,
            inoculation_date=?,spawn_type=?,spawn_strain=?,spawn_rate_pct=?,
            spawn_source=?,spawn_lot=?,fruiting_start_date=?,sourced_block=?,notes=?,
            substrate_batch_id=?,shelf=?,cut_type=?,num_cuts=?,grain_jar_id=?
            WHERE id=?""",
            (edit_chamber_id,
             f['label'], species, f.get('strain') or None,
             edit_colon_id,
             edit_temp, edit_hum,
             float(f['dry_weight_g']) if f.get('dry_weight_g') else None,
             float(f['moisture_pct']) if f.get('moisture_pct') else None,
             float(f.get('straw_pct') or 0), float(f.get('hardwood_pct') or 0),
             float(f.get('bran_pct') or 0), float(f.get('gypsum_pct') or 0),
             float(f.get('coco_pct') or 0), substrate_other,
             f.get('substrate_notes') or None,
             f.get('steril_method') or None,
             float(f['steril_temp_f']) if f.get('steril_temp_f') else None,
             int(f['steril_duration_min']) if f.get('steril_duration_min') else None,
             f.get('inoculation_date') or str(date.today()),
             f.get('spawn_type') or None, f.get('spawn_strain') or None,
             float(f['spawn_rate_pct']) if f.get('spawn_rate_pct') else None,
             spawn_source, f.get('spawn_lot') or None,
             f.get('fruiting_start_date') or None,
             1 if f.get('sourced_block') else 0,
             f.get('notes') or None,
             int(f['substrate_batch_id']) if f.get('substrate_batch_id') else None,
             int(f['shelf']) if f.get('shelf') else None,
             f.get('cut_type') or None,
             int(f['num_cuts']) if f.get('num_cuts') else None,
             int(f['grain_jar_id']) if f.get('grain_jar_id') else None,
             batch_id))
        # B-008: targets typed on the edit form become 'manual', only when they change.
        if tuple(round(v, 2) if v is not None else None for v in (edit_temp, edit_hum)) != \
                tuple(round(v, 2) if v is not None else None for v in (batch['target_temp_f'], batch['target_humidity_rh'])):
            conn.execute("UPDATE batches SET targets_source='manual' WHERE id=?", (batch_id,))
        conn.commit(); conn.close()
        flash(f"Batch '{f['label']}' updated.", 'success')
        return redirect(url_for('batch_detail', batch_id=batch_id))
    conn.close()
    return render_template('batch_form.html', chamber=chamber, batch=batch, all_chambers=all_chambers,
                           all_substrate_batches=all_substrate_batches, all_vendors=all_vendors,
                           all_grain_jars=all_grain_jars,
                           species_defaults=json.dumps(_SPECIES_DEFAULTS),
                           CUT_TYPES=CUT_TYPES, today=str(date.today()))


@app.route('/batch/<int:batch_id>/delete', methods=['POST'])
def batch_delete(batch_id):
    conn = get_db()
    batch = conn.execute("SELECT label FROM batches WHERE id=?", (batch_id,)).fetchone()
    if not batch:
        conn.close(); flash('Batch not found.','error')
        return redirect(url_for('batches'))
    label = batch['label']
    conn.execute("DELETE FROM sales WHERE batch_id=?", (batch_id,))
    conn.execute("DELETE FROM flushes WHERE batch_id=?", (batch_id,))
    conn.execute("UPDATE environment_logs SET batch_id=NULL WHERE batch_id=?", (batch_id,))
    conn.execute("DELETE FROM batches WHERE id=?", (batch_id,))
    conn.commit(); conn.close()
    flash(f"Batch '{label}' and all its flushes and sales have been deleted.", 'success')
    return redirect(url_for('batches'))


@app.route('/flush/<int:flush_id>/edit', methods=['GET','POST'])
def flush_edit(flush_id):
    conn = get_db()
    flush = conn.execute("SELECT * FROM flushes WHERE id=?", (flush_id,)).fetchone()
    if not flush:
        conn.close(); flash('Flush not found.','error')
        return redirect(url_for('batches'))
    batch = conn.execute("SELECT * FROM batches WHERE id=?", (flush['batch_id'],)).fetchone()
    if request.method == 'POST':
        f = request.form
        conn.execute("""UPDATE flushes SET
            flush_number=?,pinning_date=?,harvest_date=?,
            fresh_weight_g=?,quality_rating=?,notes=?
            WHERE id=?""",
            (int(f['flush_number']),
             f.get('pinning_date') or None,
             f.get('harvest_date') or str(date.today()),
             float(f['weight_g']),
             int(f['quality_rating']) if f.get('quality_rating') else None,
             f.get('notes') or None, flush_id))
        totals = conn.execute(
            "SELECT COUNT(*) cnt, COALESCE(SUM(fresh_weight_g),0) total FROM flushes WHERE batch_id=?",
            (flush['batch_id'],)).fetchone()
        conn.execute("UPDATE batches SET total_flushes=?,total_yield_g=? WHERE id=?",
            (totals['cnt'], totals['total'], flush['batch_id']))
        conn.commit(); conn.close()
        flash(f"Flush #{f['flush_number']} updated.", 'success')
        return redirect(url_for('batch_detail', batch_id=flush['batch_id']))
    conn.close()
    return render_template('flush_form.html', batch=batch,
                           next_flush=flush['flush_number'], flush=flush)


@app.route('/flush/<int:flush_id>/delete', methods=['POST'])
def flush_delete(flush_id):
    conn = get_db()
    flush = conn.execute("SELECT * FROM flushes WHERE id=?", (flush_id,)).fetchone()
    if not flush:
        conn.close(); flash('Flush not found.','error')
        return redirect(url_for('batches'))
    batch_id, num = flush['batch_id'], flush['flush_number']
    conn.execute("DELETE FROM flushes WHERE id=?", (flush_id,))
    totals = conn.execute(
        "SELECT COUNT(*) cnt, COALESCE(SUM(fresh_weight_g),0) total FROM flushes WHERE batch_id=?",
        (batch_id,)).fetchone()
    conn.execute("UPDATE batches SET total_flushes=?,total_yield_g=? WHERE id=?",
        (totals['cnt'], totals['total'], batch_id))
    conn.commit(); conn.close()
    flash(f"Flush #{num} deleted and batch totals recalculated.", 'success')
    return redirect(url_for('batch_detail', batch_id=batch_id))


# ── Cold Shocks ───────────────────────────────────────────────────────────────

@app.route('/batch/<int:batch_id>/cold_shock/add', methods=['POST'])
def cold_shock_add(batch_id):
    init_db()
    f = request.form
    conn = get_db()
    conn.execute("""INSERT INTO cold_shocks (batch_id, date_in, date_out, temp_f, notes)
                    VALUES (?,?,?,?,?)""",
                 (batch_id,
                  f.get('date_in') or None,
                  f.get('date_out') or None,
                  float(f['temp_f']) if f.get('temp_f') else None,
                  f.get('notes') or None))
    conn.commit(); conn.close()
    flash('Cold shock recorded.', 'success')
    return redirect(url_for('batch_detail', batch_id=batch_id))


@app.route('/cold_shock/<int:cs_id>/edit', methods=['POST'])
def cold_shock_edit(cs_id):
    init_db()
    f = request.form
    conn = get_db()
    cs = conn.execute("SELECT batch_id FROM cold_shocks WHERE id=?", (cs_id,)).fetchone()
    if not cs:
        conn.close(); flash('Record not found.', 'error')
        return redirect(url_for('batches'))
    conn.execute("""UPDATE cold_shocks SET date_in=?, date_out=?, temp_f=?, notes=?
                    WHERE id=?""",
                 (f.get('date_in') or None,
                  f.get('date_out') or None,
                  float(f['temp_f']) if f.get('temp_f') else None,
                  f.get('notes') or None, cs_id))
    conn.commit(); conn.close()
    flash('Cold shock updated.', 'success')
    return redirect(url_for('batch_detail', batch_id=cs['batch_id']))


@app.route('/cold_shock/<int:cs_id>/delete', methods=['POST'])
def cold_shock_delete(cs_id):
    conn = get_db()
    cs = conn.execute("SELECT batch_id FROM cold_shocks WHERE id=?", (cs_id,)).fetchone()
    if cs:
        conn.execute("DELETE FROM cold_shocks WHERE id=?", (cs_id,))
        conn.commit()
    conn.close()
    flash('Cold shock deleted.', 'success')
    return redirect(url_for('batch_detail', batch_id=cs['batch_id'] if cs else 0))


@app.route('/batch/<int:batch_id>/contamination/add', methods=['POST'])
def contamination_event_add(batch_id):
    init_db()
    f = request.form
    conn = get_db()
    conn.execute(
        "INSERT INTO contamination_events (batch_id, stage, day_in_cycle, appearance, notes) "
        "VALUES (?, ?, ?, ?, ?)",
        (batch_id,
         f.get('stage') or 'block',
         int(f['day_in_cycle']) if f.get('day_in_cycle') else None,
         f.get('appearance') or None,
         f.get('notes') or None)
    )
    conn.commit(); conn.close()
    flash('Contamination event logged.', 'success')
    return redirect(url_for('batch_detail', batch_id=batch_id))


@app.route('/contamination/<int:event_id>/delete', methods=['POST'])
def contamination_event_delete(event_id):
    conn = get_db()
    ev = conn.execute("SELECT batch_id FROM contamination_events WHERE id=?", (event_id,)).fetchone()
    if ev:
        conn.execute("DELETE FROM contamination_events WHERE id=?", (event_id,))
        conn.commit()
    conn.close()
    flash('Contamination event deleted.', 'success')
    return redirect(url_for('batch_detail', batch_id=ev['batch_id'] if ev else 0))


@app.route('/env/<int:log_id>/edit', methods=['GET','POST'])
def env_edit(log_id):
    chamber = get_primary_chamber()
    conn = get_db()
    log = conn.execute("SELECT * FROM environment_logs WHERE id=?", (log_id,)).fetchone()
    if not log:
        conn.close(); flash('Reading not found.','error')
        return redirect(url_for('env_history'))
    active_batches = conn.execute("SELECT id,label,species FROM batches ORDER BY id").fetchall()
    if request.method == 'POST':
        f = request.form
        conn.execute("""UPDATE environment_logs SET
            batch_id=?,phase=?,temp_f=?,humidity_rh=?,co2_ppm=?,
            fae_fan_cycles_day=?,light_hours=?,misting_count=?,notes=?,shelf=?
            WHERE id=?""",
            (int(f['batch_id']) if f.get('batch_id') else None,
             f.get('phase','fruiting'),
             float(f['temp_f']), float(f['humidity_rh']),
             float(f['co2_ppm']) if f.get('co2_ppm') else None,
             int(f['fae_fan_cycles_day']) if f.get('fae_fan_cycles_day') else None,
             float(f['light_hours']) if f.get('light_hours') else None,
             int(f['misting_count']) if f.get('misting_count') else None,
             f.get('notes') or None,
             int(f['shelf']) if f.get('shelf') else None,
             log_id))
        conn.commit(); conn.close()
        flash('Environment reading updated.', 'success')
        return redirect(url_for('env_history'))
    conn.close()
    return render_template('env_log.html', chamber=chamber,
                           active_batches=active_batches, log=log)


@app.route('/env/<int:log_id>/delete', methods=['POST'])
def env_delete(log_id):
    conn = get_db()
    conn.execute("DELETE FROM environment_logs WHERE id=?", (log_id,))
    conn.commit(); conn.close()
    flash('Environment reading deleted.', 'success')
    return redirect(url_for('env_history'))


@app.route('/sales/<int:sale_id>/edit', methods=['GET','POST'])
def sale_edit(sale_id):
    conn = get_db()
    sale = conn.execute("SELECT * FROM sales WHERE id=?", (sale_id,)).fetchone()
    if not sale:
        conn.close(); flash('Sale not found.','error')
        return redirect(url_for('sales_list'))
    all_batches = conn.execute("SELECT id,label,species FROM batches ORDER BY id").fetchall()
    flushes_for_batch = conn.execute(
        "SELECT * FROM flushes WHERE batch_id=? ORDER BY flush_number",
        (sale['batch_id'],)).fetchall()
    batch_species_map = {str(b['id']): b['species'] for b in all_batches}
    if request.method == 'POST':
        f = request.form
        bid = int(f['batch_id']) if f.get('batch_id') else None
        conn.execute("""UPDATE sales SET
            batch_id=?,flush_id=?,sale_date=?,
            destination=?,customer=?,
            fresh_weight_sold_g=?,dried_weight_sold_g=?,
            price_per_lb=?,notes=?,species=?
            WHERE id=?""",
            (bid,
             int(f['flush_id']) if f.get('flush_id') else None,
             f.get('sale_date') or str(date.today()),
             f.get('destination') or None,
             f.get('customer') or None,
             float(f['fresh_weight_sold_g']) if f.get('fresh_weight_sold_g') else None,
             float(f['dried_weight_sold_g']) if f.get('dried_weight_sold_g') else None,
             float(f['price_per_lb']) if f.get('price_per_lb') else None,
             f.get('notes') or None,
             f.get('species') or None,
             sale_id))
        conn.commit(); conn.close()
        flash('Sale updated.', 'success')
        return redirect(url_for('sales_list'))
    conn.close()
    return render_template('sales_form.html',
        all_batches=all_batches, selected_batch=None,
        flushes_for_batch=flushes_for_batch, sale=sale,
        today=str(date.today()),
        batch_species_map=json.dumps(batch_species_map))


@app.route('/sales/<int:sale_id>/delete', methods=['POST'])
def sale_delete(sale_id):
    conn = get_db()
    conn.execute("DELETE FROM sales WHERE id=?", (sale_id,))
    conn.commit(); conn.close()
    flash('Sale deleted.', 'success')
    return redirect(url_for('sales_list'))


# ── Briefing ──────────────────────────────────────────────────────────────────

@app.route('/briefing')
@app.route('/briefing/<briefing_date>')
def briefing(briefing_date=None):
    init_db()
    conn = get_db()
    history = conn.execute("""
        SELECT briefing_date, attention_count, critical_count,
               generated_at, triggered_by
        FROM daily_briefings
        ORDER BY briefing_date DESC
        LIMIT 7
    """).fetchall()
    target_date = briefing_date or (history[0]['briefing_date'] if history else str(date.today()))
    record = conn.execute(
        "SELECT * FROM daily_briefings WHERE briefing_date = ?", (target_date,)
    ).fetchone()
    gemini_record = conn.execute(
        "SELECT * FROM gemini_briefings WHERE briefing_date = ?", (target_date,)
    ).fetchone()
    conn.close()
    briefing_data = None
    if record:
        try:
            briefing_data = json.loads(record['raw_json'])
        except Exception:
            pass
    gemini_data = None
    if gemini_record:
        try:
            gemini_data = json.loads(gemini_record['raw_json'])
        except Exception:
            pass
    roadmap_data = None
    try:
        _gate_res = evaluate_gates(db_path=active_db_path())
        _rconn = get_db()
        _ms_rows = _rconn.execute(
            "SELECT * FROM roadmap_milestones ORDER BY target_date, id"
        ).fetchall()
        _rconn.close()
        _today = date.today()
        _milestones = []
        for _r in _ms_rows:
            _m = dict(_r)
            _m['display_status'], _m['gate_result'] = _roadmap_display_status(
                _m, _gate_res, _today)
            _milestones.append(_m)
        roadmap_data = {
            'milestones':     _milestones,
            'gate_results':   _gate_res,
            'days_to_market': (date(2027, 5, 24) - _today).days,
        }
    except Exception:
        pass

    return render_template('briefing.html',
        briefing=briefing_data, record=record,
        gemini=gemini_data, gemini_record=gemini_record,
        history=history, target_date=target_date,
        roadmap_data=roadmap_data)


@app.route('/briefing/run', methods=['POST'])
def briefing_run():
    try:
        from mushroom_agent import run_briefing
        _mt.DB_PATH = active_db_path()
        result = run_briefing(triggered_by='manual')
        attn = len(result.get('attention_required', []))
        flash(f"Briefing generated — {attn} attention item{'s' if attn != 1 else ''}.", 'success')
    except Exception as exc:
        flash(f"Briefing failed: {exc}", 'error')
    return redirect(url_for('briefing'))


@app.route('/briefing/gemini/run', methods=['POST'])
def briefing_gemini_run():
    briefing_date = request.form.get('briefing_date') or str(date.today())
    try:
        from mushroom_agent import get_snapshot, call_gemini, GEMINI_MODEL
        _mt.DB_PATH = active_db_path()
        conn = get_db()
        snapshot = get_snapshot(conn)
        result = call_gemini(snapshot)
        result['briefing_date'] = briefing_date
        conn.execute("DELETE FROM gemini_briefings WHERE briefing_date=?", (briefing_date,))
        conn.execute(
            "INSERT INTO gemini_briefings (briefing_date, raw_json, model, triggered_by, generated_at) "
            "VALUES (?,?,?,?,?)",
            (briefing_date, json.dumps(result), GEMINI_MODEL, 'manual',
             datetime.now().strftime("%Y-%m-%d %H:%M:%S")))
        conn.commit(); conn.close()
        attn = len(result.get('attention_required', []))
        flash(f"Gemini take generated — {attn} attention item{'s' if attn != 1 else ''}.", 'success')
    except Exception as exc:
        flash(f"Gemini briefing failed: {exc}", 'error')
    return redirect(url_for('briefing', briefing_date=briefing_date))


# ── Scheduler ─────────────────────────────────────────────────────────────────

# B-027: the scheduler (briefing, Govee poll, light schedules) starts at app
# start-up, after init_db(), never at import. Starting it at import made
# "import mushroom_app" (tests, tools, fresh checkouts) connect to the prod DB
# path for the light schedules, and sqlite3.connect created an empty
# mushroom_data.db. mushroom_agent.init_scheduler still guards one scheduler per
# process (B-018).
_scheduler = None


def start_background_jobs():
    """Start the APScheduler jobs once. Called from the __main__ block below."""
    global _scheduler
    if app.debug and os.environ.get('WERKZEUG_RUN_MAIN') != 'true':
        return _scheduler   # Werkzeug reloader parent: the child process starts it
    try:
        from mushroom_agent import init_scheduler
        _scheduler = init_scheduler(app)
    except Exception as _e:
        import logging
        logging.getLogger(__name__).warning("Could not start briefing scheduler: %s", _e)
    # B-029: the poll watchdog runs on its own thread, so it still alerts when
    # the scheduler or its poll job dies. Started here only, once per process.
    start_poll_watchdog()
    return _scheduler


# ── Govee API ─────────────────────────────────────────────────────────────────

_GOVEE_BASE = "https://openapi.api.govee.com/router/api/v1"


def _get_govee_key() -> str | None:
    key = os.environ.get('GOVEE_API_KEY')
    if key:
        return key
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, 'Environment') as reg:
            value, _ = winreg.QueryValueEx(reg, 'GOVEE_API_KEY')
            return value
    except Exception:
        return None


def _govee_request(path: str, api_key: str, body: dict | None = None) -> dict:
    import urllib.request, urllib.error
    headers = {'Govee-API-Key': api_key, 'Content-Type': 'application/json'}
    data = json.dumps(body).encode() if body else None
    method = 'POST' if body else 'GET'
    req = urllib.request.Request(_GOVEE_BASE + path, data=data,
                                 headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=10) as resp:
        return json.loads(resp.read().decode())


def _govee_list_devices(api_key: str) -> list:
    data = _govee_request('/user/devices', api_key)
    return data.get('data', [])


def _govee_get_state(api_key: str, device_id: str, sku: str) -> dict:
    import uuid
    body = {'requestId': str(uuid.uuid4()),
            'payload': {'sku': sku, 'device': device_id}}
    data = _govee_request('/device/state', api_key, body)
    caps = data.get('payload', {}).get('capabilities', [])
    result = {}
    for cap in caps:
        inst = cap.get('instance', '')
        val  = cap.get('state', {}).get('value')
        if inst == 'sensorTemperature':
            result['temp_f'] = val
        elif inst == 'sensorHumidity':
            result['humidity_rh'] = val
        elif inst == 'carbonDioxideConcentration':
            result['co2_ppm'] = val
    return result


_GOVEE_RECENT_MINUTES = 8   # poll runs every 10 min; skip a device logged within 8


def _govee_already_logged(conn, dev, now_str: str, recent_cutoff: str) -> bool:
    """B-018 write guard: True if this device was already written by this poll or
    another one in the recent window. Keyed on the device only
    (govee_devices.last_synced, set in the same transaction as the insert): a
    chamber/shelf check would drop a second sensor on the same chamber and shelf,
    and all unmapped sensors (chamber/shelf NULL). The upper bound keeps a
    last_synced later than now (DST fall-back, clock change) from blocking polls."""
    row = conn.execute(
        "SELECT 1 FROM govee_devices WHERE device_id=? AND last_synced >= ? AND last_synced <= ?",
        (dev['device_id'], recent_cutoff, now_str)).fetchone()
    return row is not None


def govee_sync_all(app=None):
    """Fetch current readings for all enabled Govee devices and insert into env logs.
    Returns (inserted, skipped, errors) counts."""
    api_key = _get_govee_key()
    if not api_key:
        return 0, 0, ['GOVEE_API_KEY not set']

    ctx = app.app_context() if app else None
    if ctx:
        ctx.push()

    try:
        # Phase 1: read device list and recent-log check, then close the connection
        # before doing any network I/O so we don't hold a write lock during HTTP calls.
        try:
            conn = get_db()
            devices = conn.execute("SELECT * FROM govee_devices WHERE enabled=1").fetchall()
            devices = list(devices)
            # B-018: logged_at is local time, so the recent-row cutoff must be too
            # (SQLite's datetime('now') is UTC and never matched here).
            now = datetime.now()
            now_str = now.strftime('%Y-%m-%d %H:%M:%S')
            recent_cutoff = (now - timedelta(minutes=_GOVEE_RECENT_MINUTES)).strftime('%Y-%m-%d %H:%M:%S')
            recent_keys = set()
            for dev in devices:
                row = conn.execute("""
                    SELECT id FROM environment_logs
                    WHERE chamber_id IS ? AND shelf IS ?
                      AND logged_at >= ? AND logged_at <= ?
                    LIMIT 1
                """, (dev['chamber_id'], dev['shelf'], recent_cutoff, now_str)).fetchone()
                if row:
                    recent_keys.add(dev['device_id'])
            conn.close()
        except Exception as e:
            return 0, 0, [f'DB read error (skipping poll): {e}']
        poll_up_since = _note_poll_run(now)   # B-029: the poller is running

        # Phase 2: HTTP calls with no DB connection held.
        errors = []
        results = []  # list of (dev, readings) to write
        skipped = len(recent_keys)

        for dev in devices:
            if dev['device_id'] in recent_keys:
                continue
            try:
                readings = _govee_get_state(api_key, dev['device_id'], dev['sku'])
                # B-029: "is None", so a reported 0 is stored and judged (not dropped)
                if readings.get('temp_f') is None or readings.get('humidity_rh') is None:
                    skipped += 1
                    continue
                results.append((dev, readings))
            except Exception as e:
                errors.append(f"{dev['device_name']}: {e}")

        # Phase 3: short write transaction — DB held for milliseconds, not seconds.
        inserted = 0
        pending_alerts = []   # B-023: sent only after the rows are committed
        if results:
            try:
                conn = get_db()
                try:
                    # B-018: take the write lock before checking, so a second caller
                    # (manual sync, a stray second scheduler) waits and then sees
                    # this poll's rows instead of inserting the same reading again.
                    # Each device is committed on its own, so re-take the lock per device.
                    try:                         # B-023: unmapped sensors keep no state
                        _prune_unmapped_alert_rows(conn)
                        conn.commit()
                    except sqlite3.Error as e:
                        conn.rollback()
                        errors.append(f'alert state prune error: {e}')
                    for dev, readings in results:
                        if not conn.in_transaction:
                            conn.execute("BEGIN IMMEDIATE")
                        chamber_id = dev['chamber_id']
                        if _govee_already_logged(conn, dev, now_str, recent_cutoff):
                            skipped += 1
                            continue
                        # B-029: an impossible value is stored as NULL with the raw
                        # value in notes (charts and averages skip NULL); the
                        # alert check below gets the raw reading.
                        stored, odd = {}, []
                        for param, col in _PARAM_COLUMNS:
                            v = readings.get(col)
                            if v is not None and not _storable(param, v):
                                odd.append(f"{col}={v}")
                                v = None
                            stored[col] = v
                        conn.execute("""
                            INSERT INTO environment_logs
                            (chamber_id, logged_at, phase, temp_f, humidity_rh, co2_ppm, shelf,
                             sensor_key, notes)
                            VALUES (?, ?, 'fruiting', ?, ?, ?, ?, ?, ?)
                        """, (chamber_id, now_str,
                              stored['temp_f'], stored['humidity_rh'],
                              stored['co2_ppm'], dev['shelf'],
                              dev['device_id'],   # B-029: the alert window reads per sensor
                              ("impossible reading, not stored: " + ", ".join(odd))
                              if odd else None))
                        conn.execute(
                            "UPDATE govee_devices SET last_synced=? WHERE device_id=?",
                            (now_str, dev['device_id']))
                        inserted += 1
                        dev_alerts = []
                        if chamber_id:
                            # B-023/B-029: per-sensor checks; a failing alert check
                            # rolls back only its own state rows, never the reading.
                            conn.execute("SAVEPOINT env_alerts")
                            try:
                                dev_alerts = _check_env_alerts(
                                    conn, chamber_id,
                                    readings['temp_f'], readings['humidity_rh'],
                                    readings.get('co2_ppm'),
                                    sensor_key=dev['device_id'],
                                    sensor_name=dev['device_name'], now=now)
                            except Exception as e:
                                conn.execute("ROLLBACK TO env_alerts")
                                errors.append(f"{dev['device_name']}: alert check error: {e}")
                            conn.execute("RELEASE env_alerts")
                        conn.commit()
                        pending_alerts += dev_alerts   # only alerts whose rows committed
                    conn.commit()
                finally:
                    conn.close()
            except Exception as e:
                errors.append(f'DB write error: {e}')
        if inserted:
            _note_poll_success(now)   # B-029: the watchdog's "poll succeeded"

        # B-029 check 2: sensors with no reading for SENSOR_QUIET_MIN while the
        # poller runs. Every poll, also when no device answered.
        try:
            conn = get_db()
            try:
                conn.execute("BEGIN IMMEDIATE")
                quiet_alerts = _check_quiet_sensors(conn, now, poll_up_since)
                conn.commit()
                pending_alerts += quiet_alerts
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()
        except Exception as e:
            errors.append(f'sensor quiet check error: {e}')

        # B-023: network sends after commit and close; a failed send loses nothing.
        _send_pending_alerts(pending_alerts)

        return inserted, skipped, errors
    finally:
        if ctx:
            ctx.pop()


_GOVEE_LIGHT_SKUS  = {'H6159','H6160','H6163','H6170','H6182','H619B',
                      'H7005','H7021','H7041','H7042','H7065'}
_GOVEE_SWITCH_SKUS = {'H5083','H5086','H5080'}


def _govee_device_type(sku: str) -> str:
    if sku in _GOVEE_LIGHT_SKUS:  return 'light'
    if sku in _GOVEE_SWITCH_SKUS: return 'switch'
    return 'sensor'


def _govee_control(api_key: str, device_id: str, sku: str, instance: str, value) -> dict:
    import uuid
    cap_type = ('devices.capabilities.on_off' if instance == 'powerSwitch'
                else 'devices.capabilities.range'  if instance == 'brightness'
                else 'devices.capabilities.color_setting')
    body = {'requestId': str(uuid.uuid4()),
            'payload': {'sku': sku, 'device': device_id,
                        'capability': {'type': cap_type, 'instance': instance, 'value': value}}}
    return _govee_request('/device/control', api_key, body)


def _govee_fetch_power_state(api_key: str, device_id: str, sku: str) -> int | None:
    import uuid
    body = {'requestId': str(uuid.uuid4()),
            'payload': {'sku': sku, 'device': device_id}}
    try:
        data = _govee_request('/device/state', api_key, body)
        for cap in data.get('payload', {}).get('capabilities', []):
            if cap.get('instance') == 'powerSwitch':
                return cap.get('state', {}).get('value')
    except Exception:
        pass
    return None


def _govee_refresh_power_states(conn):
    """Fetch and cache current power state for all light/switch devices."""
    api_key = _get_govee_key()
    if not api_key:
        return
    now = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    devices = conn.execute(
        "SELECT device_id, sku FROM govee_devices WHERE device_type IN ('light','switch') AND enabled=1"
    ).fetchall()
    for dev in devices:
        state = _govee_fetch_power_state(api_key, dev['device_id'], dev['sku'])
        if state is not None:
            conn.execute(
                "UPDATE govee_devices SET power_state=?, power_state_at=? WHERE device_id=?",
                (state, now, dev['device_id']))
    conn.commit()


@app.route('/govee/toggle/<device_id>', methods=['POST'])
def govee_toggle(device_id):
    init_db()
    api_key = _get_govee_key()
    if not api_key:
        flash('GOVEE_API_KEY not set.', 'error')
        return redirect(request.referrer or url_for('dashboard'))
    conn = get_db()
    dev = conn.execute("SELECT * FROM govee_devices WHERE device_id=?", (device_id,)).fetchone()
    if not dev:
        conn.close()
        flash('Device not found.', 'error')
        return redirect(request.referrer or url_for('dashboard'))
    new_state = 0 if dev['power_state'] else 1
    try:
        _govee_control(api_key, device_id, dev['sku'], 'powerSwitch', new_state)
        now = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        conn.execute("UPDATE govee_devices SET power_state=?, power_state_at=? WHERE device_id=?",
                     (new_state, now, device_id))
        conn.commit()
        flash(f"{'On' if new_state else 'Off'} — {dev['device_name']}", 'success')
    except Exception as e:
        flash(f'Control error: {e}', 'error')
    conn.close()
    return redirect(request.referrer or url_for('dashboard'))


@app.route('/govee/brightness/<device_id>', methods=['POST'])
def govee_set_brightness(device_id):
    init_db()
    api_key = _get_govee_key()
    if not api_key:
        flash('GOVEE_API_KEY not set.', 'error')
        return redirect(request.referrer or url_for('dashboard'))
    val = request.form.get('brightness', 100, type=int)
    val = max(1, min(100, val))
    conn = get_db()
    dev = conn.execute("SELECT * FROM govee_devices WHERE device_id=?", (device_id,)).fetchone()
    if not dev:
        conn.close()
        flash('Device not found.', 'error')
        return redirect(request.referrer or url_for('govee_lights'))
    try:
        _govee_control(api_key, device_id, dev['sku'], 'brightness', val)
        conn.execute("UPDATE govee_devices SET brightness=? WHERE device_id=?", (val, device_id))
        conn.commit()
        flash(f"Brightness set to {val}% — {dev['device_name']}", 'success')
    except Exception as e:
        flash(f"Error setting brightness: {e}", 'error')
    finally:
        conn.close()
    return redirect(request.referrer or url_for('govee_lights'))


@app.route('/govee/lights', methods=['GET', 'POST'])
def govee_lights():
    init_db()
    api_key = _get_govee_key()
    conn = get_db()
    chambers = conn.execute("SELECT * FROM chambers ORDER BY id").fetchall()

    if request.method == 'POST':
        action = request.form.get('action')

        if action == 'save_devices':
            for key in request.form:
                if key.startswith('chamber_'):
                    did         = key[len('chamber_'):]
                    chamber_val = request.form.get(key)
                    role_val    = request.form.get(f'role_{did}') or None
                    enabled_val = 1 if request.form.get(f'enabled_{did}') else 0
                    chamber_id  = int(chamber_val) if chamber_val else None
                    conn.execute("""UPDATE govee_devices
                        SET chamber_id=?, role=?, enabled=? WHERE device_id=?""",
                        (chamber_id, role_val, enabled_val, did))
            conn.commit()
            flash('Device settings saved.', 'success')

        elif action == 'save_schedule':
            did      = request.form.get('device_id')
            on_time  = request.form.get('on_time') or None
            off_time = request.form.get('off_time') or None
            enabled  = 1 if request.form.get('schedule_enabled') else 0
            existing = conn.execute(
                "SELECT id FROM light_schedules WHERE device_id=?", (did,)).fetchone()
            if existing:
                conn.execute(
                    "UPDATE light_schedules SET on_time=?, off_time=?, enabled=? WHERE device_id=?",
                    (on_time, off_time, enabled, did))
            else:
                conn.execute(
                    "INSERT INTO light_schedules (device_id, on_time, off_time, enabled) VALUES (?,?,?,?)",
                    (did, on_time, off_time, enabled))
            conn.commit()
            flash('Schedule saved.', 'success')
            # Reload scheduler jobs
            try:
                from mushroom_agent import reload_light_schedules
                reload_light_schedules(conn)
            except Exception:
                pass

        elif action == 'refresh_states':
            _govee_refresh_power_states(conn)
            flash('Power states refreshed.', 'success')

        conn.close()
        return redirect(url_for('govee_lights'))

    devices = conn.execute(
        "SELECT d.*, s.on_time, s.off_time, s.enabled AS sched_enabled "
        "FROM govee_devices d "
        "LEFT JOIN light_schedules s ON s.device_id = d.device_id "
        "WHERE d.device_type IN ('light','switch') ORDER BY d.device_name"
    ).fetchall()
    conn.close()
    return render_template('govee_lights.html', devices=devices, chambers=chambers,
                           api_key_set=bool(api_key))


@app.route('/env/govee', methods=['GET', 'POST'])
def govee_setup():
    init_db()
    api_key = _get_govee_key()
    conn = get_db()
    chambers = conn.execute("SELECT * FROM chambers ORDER BY id").fetchall()
    configured = {r['device_id']: dict(r) for r in
                  conn.execute("SELECT * FROM govee_devices").fetchall()}

    if request.method == 'POST':
        action = request.form.get('action')

        if action == 'refresh':
            # Re-fetch device list from Govee API and upsert names/skus
            if not api_key:
                flash('GOVEE_API_KEY environment variable is not set.', 'error')
            else:
                try:
                    devices = _govee_list_devices(api_key)
                    for d in devices:
                        did  = d.get('device', '')
                        sku  = d.get('sku', '')
                        name = d.get('deviceName', did)
                        existing = conn.execute(
                            "SELECT device_id FROM govee_devices WHERE device_id=?", (did,)
                        ).fetchone()
                        dtype = _govee_device_type(sku)
                        if existing:
                            conn.execute(
                                "UPDATE govee_devices SET sku=?, device_name=?, device_type=? WHERE device_id=?",
                                (sku, name, dtype, did))
                        else:
                            conn.execute(
                                "INSERT INTO govee_devices (device_id, sku, device_name, device_type) VALUES (?,?,?,?)",
                                (did, sku, name, dtype))
                    conn.commit()
                    flash(f'Found {len(devices)} device(s) from Govee API.', 'success')
                except Exception as e:
                    flash(f'Govee API error: {e}', 'error')

        elif action == 'save':
            # Save chamber + shelf mappings for each device
            for key in request.form:
                if key.startswith('chamber_'):
                    did         = key[len('chamber_'):]
                    chamber_val = request.form.get(key)
                    shelf_val   = request.form.get(f'shelf_{did}')
                    enabled_val = 1 if request.form.get(f'enabled_{did}') else 0
                    is_ambient  = 1 if chamber_val == 'ambient' else 0
                    chamber_id  = None if (not chamber_val or chamber_val == 'ambient') else int(chamber_val)
                    shelf       = int(shelf_val) if shelf_val else None
                    conn.execute("""
                        UPDATE govee_devices
                        SET chamber_id=?, is_ambient=?, shelf=?, enabled=?
                        WHERE device_id=?
                    """, (chamber_id, is_ambient, shelf, enabled_val, did))
                    # B-034: placement, sensors only (lights keep their role)
                    if f'role_{did}' in request.form:
                        role = request.form.get(f'role_{did}')
                        conn.execute(
                            "UPDATE govee_devices SET role=? WHERE device_id=? "
                            "AND COALESCE(device_type, 'sensor') = 'sensor'",
                            (BLOCK_SURFACE_ROLE if role == BLOCK_SURFACE_ROLE else None, did))
            conn.commit()
            flash('Sensor mappings saved.', 'success')

        elif action == 'sync':
            ins, skp, errs = govee_sync_all()
            if errs:
                flash(f'Sync errors: {"; ".join(errs)}', 'error')
            else:
                flash(f'Sync complete — {ins} reading(s) inserted, {skp} skipped.', 'success')

        conn.close()
        return redirect(url_for('govee_setup'))

    devices = conn.execute("SELECT * FROM govee_devices ORDER BY device_name").fetchall()
    conn.close()
    return render_template('govee_setup.html', devices=devices, chambers=chambers,
                           api_key_set=bool(api_key))


# ── SMS Alerts ────────────────────────────────────────────────────────────────

def _get_app_setting(key: str, default=None):
    try:
        conn = get_db()
        row = conn.execute("SELECT value FROM app_settings WHERE key=?", (key,)).fetchone()
        conn.close()
        return row['value'] if row else default
    except Exception:
        return default


def _set_app_setting(conn, key: str, value: str):
    conn.execute("INSERT OR REPLACE INTO app_settings (key,value) VALUES (?,?)", (key, value))


def _get_gmail_password() -> str | None:
    pw = os.environ.get('GMAIL_APP_PASSWORD')
    if pw:
        return pw
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, 'Environment') as reg:
            value, _ = winreg.QueryValueEx(reg, 'GMAIL_APP_PASSWORD')
            return value
    except Exception:
        return None


def _send_alert_email(subject: str, body: str) -> bool:
    """Send one alert email. True if sent; False if skipped or failed (B-023)."""
    import logging, smtplib
    from email.mime.text import MIMEText
    log      = logging.getLogger(__name__)
    gmail    = _get_app_setting('alert_gmail')
    gmail_pw = _get_gmail_password()
    if not gmail:
        log.warning("Email alert skipped — alert_gmail not configured"); return False
    if not gmail_pw:
        log.warning("Email alert skipped — GMAIL_APP_PASSWORD not set"); return False
    try:
        msg = MIMEText(f"Mushroom Tracker Alert\n\n{body}")
        msg['From']    = gmail
        msg['To']      = gmail
        msg['Subject'] = subject
        with smtplib.SMTP('smtp.gmail.com', 587) as server:
            server.ehlo(); server.starttls()
            server.login(gmail, gmail_pw)
            server.sendmail(gmail, [gmail], msg.as_string())
        log.info("Email alert sent: %s", subject)
        return True
    except Exception as e:
        log.error("Email alert failed: %s", e)
        return False


def _send_ntfy_alert(subject: str, body: str) -> bool:
    """Send one ntfy alert. True if sent; False if skipped or failed (B-023)."""
    import logging, urllib.request
    log   = logging.getLogger(__name__)
    topic = _get_app_setting('alert_ntfy_topic')
    if not topic:
        log.warning("ntfy alert skipped — alert_ntfy_topic not configured"); return False
    try:
        req = urllib.request.Request(
            f"https://ntfy.sh/{topic}",
            data=body.encode('utf-8'),
            headers={
                'Title':    subject.encode('ascii', 'replace').decode(),
                'Priority': 'high',
                'Tags':     'warning,mushroom',
            },
            method='POST'
        )
        urllib.request.urlopen(req, timeout=10)
        log.info("ntfy alert sent: %s", subject)
        return True
    except Exception as e:
        log.error("ntfy send failed: %s", e)
        return False


UNKNOWN_SENSOR = 'unknown'   # B-023: sensor_key for a reading with no sensor identity

# B-023 (Paul, 2026-12-20): an incubation chamber alerts only this far outside
# the colonizing temperature range of its blocks (70-75 F alerts below 68 or
# above 77). Incubation chambers only; fruiting ranges get no margin.
# B-031: defined in env_window, shared with the morning briefing.
from env_window import INCUBATION_TEMP_MARGIN_F   # noqa: E402

# (parameter, timeline key, unit, margin) checked per chamber kind. An incubation
# chamber uses the species' colonizing range; species data has a colonizing
# temperature only (colonization is humidity-insensitive, no colonizing CO2), so
# an incubation chamber's range check is on temperature alone.
_FRUITING_CHECKS = (('temp', 'fruiting_temp_f', '°F', 0.0),
                    ('humidity', 'fruiting_humidity_rh', '%', 0.0),
                    ('co2', 'fruiting_co2_ppm', ' ppm', 0.0))
_COLONIZING_CHECKS = (('temp', 'colonization_temp_f', '°F', INCUBATION_TEMP_MARGIN_F),)

# B-029 (Paul, 2026-12-20): alerts are for a failed sensor or other hardware,
# not for normal control swings. A closed-loop humidifier cycling 70-89 %
# hourly against 85-95 % is working, so "3 readings in a row out of range" is
# gone. Failure checks per sensor instead:
#   1. range: out of range for the whole window - LOW when even the window's
#      highest reading is below the range, HIGH when even its lowest is above;
#   2. quiet: a mapped climate sensor sends nothing for SENSOR_QUIET_MIN while
#      the poller is running;
#   3. stuck: the exact same value for SENSOR_STUCK_MIN, or an impossible value
#      (100 % RH only after HUMIDITY_SATURATED_MIN of polls at 100);
# plus one summary when no sensor reports at all (poller dead, Govee or network
# down), sent by a watchdog thread that does not depend on the poll.
# Each check alerts once; after alerting it must stay clear for
# ALERT_CLEAR_HOLD_MIN before it can alert again, so a value flipping in and
# out of a condition alerts once. One sensor gets at most one message per poll.
# B-030: the window rule and plausibility limits live in env_window, shared
# with the morning briefing (mushroom_agent).
from env_window import (ALERT_POLL_MIN, ALERT_WINDOW_MIN,          # noqa: E402
                        WINDOW_MIN_FILL, WINDOW_EDGE_SLACK_MIN,
                        HUMIDITY_IMPOSSIBLE_LO, HUMIDITY_IMPOSSIBLE_HI,
                        TEMP_PLAUSIBLE_LO_F, TEMP_PLAUSIBLE_HI_F,
                        plausible as _plausible, window_full as _window_full)
SENSOR_QUIET_MIN = 30           # check 2
SENSOR_STUCK_MIN = 120          # check 3
POLL_GAP_RESET_MIN = 2 * ALERT_POLL_MIN + 5   # a longer gap between polls = poller was down
ALERT_CLEAR_HOLD_MIN = 30       # an alerted check re-arms only after this long clear
HUMIDITY_SATURATED_MIN = 20     # RH at 100 is impossible once it lasts this long (consecutive polls)
HUMIDITY_SATURATED_POLLS = HUMIDITY_SATURATED_MIN // ALERT_POLL_MIN
POLLER_DOWN_MIN = 30            # summary: no successful poll for this long
WATCHDOG_INTERVAL_SEC = 60      # how often the watchdog thread looks

_TS_FMT = '%Y-%m-%d %H:%M:%S'
_PARAM_NAMES = {'temp': 'Temperature', 'humidity': 'Humidity', 'co2': 'CO2'}
_PARAM_UNITS = {'temp': '°F', 'humidity': '%', 'co2': ' ppm'}
_PARAM_COLUMNS = (('temp', 'temp_f'), ('humidity', 'humidity_rh'), ('co2', 'co2_ppm'))


def _storable(param, value) -> bool:
    """False for a reading no working sensor reports (RH <= 0 or > 100,
    temperature outside TEMP_PLAUSIBLE_*). The poll stores NULL in its column
    instead, with the raw value in notes, so charts, dashboards and briefing
    averages (which all skip NULL) never see it; the alert check gets the raw
    value. 100 % RH is stored: a real, if saturated, reading."""
    if param == 'humidity':
        return HUMIDITY_IMPOSSIBLE_LO < value <= HUMIDITY_IMPOSSIBLE_HI
    return _plausible(param, value)


def _reset_alert_rows(conn, chamber_id, sensor_key=None, now_str=None):
    """Zero streak/alerted for a chamber (one sensor, or every sensor when None)."""
    now_str = now_str or datetime.now().strftime(_TS_FMT)
    sql = ("UPDATE env_alert_sensor_state SET streak=0, alerted=0, clear_since=NULL, "
           "updated_at=? WHERE chamber_id=? AND (streak<>0 OR alerted<>0)")
    params = [now_str, chamber_id]
    if sensor_key is not None:
        sql += " AND sensor_key=?"
        params.append(sensor_key)
    conn.execute(sql, params)


def _prune_unmapped_alert_rows(conn):
    """B-023: drop state rows of sensors no longer mapped (enabled) to that chamber.
    'unknown' rows (readings with no sensor identity) are kept."""
    conn.execute("""DELETE FROM env_alert_sensor_state
        WHERE sensor_key <> ? AND NOT EXISTS (
            SELECT 1 FROM govee_devices g
            WHERE g.device_id = env_alert_sensor_state.sensor_key
              AND g.chamber_id = env_alert_sensor_state.chamber_id
              AND g.enabled = 1)""", (UNKNOWN_SENSOR,))


def _parse_ts(value):
    try:
        return datetime.strptime(str(value)[:19], _TS_FMT)
    except (TypeError, ValueError):
        return None


def _set_check(conn, chamber_id, sensor_key, check, state, value, lo, hi, detail, now,
               need=1):
    """Record one check for one sensor; True when an alert is due now.

    state True: condition holds; streak counts the polls it has held and the
    alert is due once streak reaches need. False: clear; streak resets, and an
    alerted check re-arms only after ALERT_CLEAR_HOLD_MIN of clear polls
    (clear_since). None: not enough data, nothing changes but the details.
    alerted is set when due and cleared again by _send_pending_alerts if no
    channel delivers, so the next poll that still sees the condition retries."""
    now_str = now.strftime(_TS_FMT)
    row = conn.execute("SELECT streak, alerted, clear_since FROM env_alert_sensor_state "
                       "WHERE chamber_id=? AND sensor_key=? AND parameter=?",
                       (chamber_id, sensor_key, check)).fetchone()
    streak, alerted, clear_since = ((row[0] or 0), (row[1] or 0), row[2]) if row else (0, 0, None)
    due = False
    if state is True:
        streak += 1
        clear_since = None
        if not alerted and streak >= need:
            due, alerted = True, 1
    elif state is False:
        streak = 0
        if alerted:
            clear_since = clear_since or now_str
            since = _parse_ts(clear_since) or now
            if now - since >= timedelta(minutes=ALERT_CLEAR_HOLD_MIN):
                alerted, clear_since = 0, None
            else:
                detail = f"{detail}; clear, re-arms after {ALERT_CLEAR_HOLD_MIN} min clear"
        else:
            clear_since = None
    conn.execute("""INSERT OR REPLACE INTO env_alert_sensor_state
        (chamber_id, sensor_key, parameter, streak, alerted, last_value,
         range_lo, range_hi, updated_at, detail, clear_since)
        VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
        (chamber_id, sensor_key, check, streak, alerted, value, lo, hi, now_str, detail,
         clear_since))
    return due


def _sensor_message(chamber_id, sensor_key, display, found):
    """One message per sensor per poll (B-029): found is [(check, short, body)].
    Several checks firing together go out as one combined alert."""
    if not found:
        return []
    keys = [(chamber_id, sensor_key, check) for check, _, _ in found]
    if len(found) == 1:
        subject = f"Alert: {display} {found[0][1]}"
    else:
        subject = (f"Alert: {display} - {len(found)} problems: "
                   + ", ".join(short for _, short, _ in found))
    body = "\n\n".join(b for _, _, b in found)
    return [{'keys': keys, 'args': (subject, body)}]


def _sensor_readings(conn, chamber_id, sensor_key, now, minutes):
    """This sensor's plausible readings in (now - minutes, now], per parameter.

    B-029: a polled reading carries its Govee device id in
    environment_logs.sensor_key (schema 7). 'unknown' falls back to the
    chamber's readings without a sensor id. Impossible values are left out:
    check 3 reports them, the range and stuck checks judge the rest."""
    cutoff = (now - timedelta(minutes=minutes)).strftime(_TS_FMT)
    rows = conn.execute(
        "SELECT logged_at, temp_f, humidity_rh, co2_ppm FROM environment_logs "
        "WHERE chamber_id=? AND sensor_key IS ? AND logged_at > ? AND logged_at <= ? "
        "ORDER BY logged_at",
        (chamber_id, None if sensor_key == UNKNOWN_SENSOR else sensor_key,
         cutoff, now.strftime(_TS_FMT))).fetchall()
    out = {p: [] for p, _ in _PARAM_COLUMNS}
    for r in rows:
        ts = _parse_ts(r[0])
        if ts is None:
            continue
        for i, (param, _) in enumerate(_PARAM_COLUMNS, start=1):
            v = r[i]
            if v is not None and _plausible(param, float(v)):
                out[param].append((ts, float(v)))
    return out


# B-034 (A-0061): optional extra high-temperature alert per chamber, e.g. for a
# setpoint trial: "warn when temperature >= X F for a full N-minute window",
# set separately for room-air sensors and block-surface sensors. A sensor is
# block-surface when govee_devices.role = BLOCK_SURFACE_ROLE (set on the Govee
# sensor page; role is otherwise used only by lights and switches); every
# other sensor is room air. Settings live in app_settings, keys
# extra_high_f:<chamber_id>:<kind> and extra_high_min:<chamber_id>:<kind>;
# no threshold = off. Same per-sensor window rule (window_full) and the same
# one-alert-then-re-arm state as the range check.
BLOCK_SURFACE_ROLE = 'block_surface'
EXTRA_HIGH_KINDS = (('air', 'room air'), ('block', 'block surface'))
EXTRA_HIGH_CHECK = 'extra_high:temp'
EXTRA_HIGH_MIN_RANGE = (30, 1440)    # allowed window length, minutes


def _extra_high_keys(chamber_id, kind):
    return f'extra_high_f:{chamber_id}:{kind}', f'extra_high_min:{chamber_id}:{kind}'


def _extra_high_settings(conn):
    """{(chamber_id, kind): (threshold_f, minutes)} for every rule that is on."""
    vals = {r[0]: r[1] for r in conn.execute(
        "SELECT key, value FROM app_settings WHERE key LIKE 'extra_high_%'")}
    out = {}
    for key, raw in vals.items():
        if not key.startswith('extra_high_f:'):
            continue
        try:
            _, cid, kind = key.split(':')
            thr = float(raw)
            mins = int(vals.get(f'extra_high_min:{cid}:{kind}') or ALERT_WINDOW_MIN)
            out[(int(cid), kind)] = (thr, mins)
        except (TypeError, ValueError):
            continue
    return out


def _sensor_kind(conn, sensor_key):
    """'block' for a block-surface sensor, else 'air' ('unknown' is room air)."""
    if sensor_key == UNKNOWN_SENSOR:
        return 'air'
    row = conn.execute("SELECT role FROM govee_devices WHERE device_id=?",
                       (sensor_key,)).fetchone()
    return 'block' if row and row[0] == BLOCK_SURFACE_ROLE else 'air'


def _parse_extra_high(raw_f, raw_min):
    """Form input -> (threshold_f or None, minutes or None, error or None)."""
    raw_f, raw_min = (raw_f or '').strip(), (raw_min or '').strip()
    if not raw_f:
        return None, None, None                      # off
    try:
        thr = float(raw_f)
    except ValueError:
        return None, None, f"'{raw_f}' is not a temperature"
    if not (TEMP_PLAUSIBLE_LO_F <= thr <= TEMP_PLAUSIBLE_HI_F):
        return None, None, (f"{thr:g} °F is outside {TEMP_PLAUSIBLE_LO_F:g}-"
                            f"{TEMP_PLAUSIBLE_HI_F:g} °F")
    if not raw_min:
        return thr, ALERT_WINDOW_MIN, None
    try:
        mins = int(raw_min)
    except ValueError:
        return None, None, f"'{raw_min}' is not a whole number of minutes"
    lo, hi = EXTRA_HIGH_MIN_RANGE
    if not (lo <= mins <= hi):
        return None, None, f"window must be {lo}-{hi} min"
    return thr, mins, None


def _check_env_alerts(conn, chamber_id: int, temp_f, humidity_rh, co2_ppm=None,
                      sensor_key=None, sensor_name=None, now=None):
    """Run the per-reading failure checks for one sensor (B-029).

    Pass the reading as the sensor reported it (impossible values included)
    after it is in environment_logs (same transaction): the window checks read
    the sensor's recent readings from there.
      1. range: out of range for the whole ALERT_WINDOW_MIN window. Ranges are
         those of the active blocks physically in the chamber (B-023): an
         incubation chamber uses colonizing temperature widened by
         INCUBATION_TEMP_MARGIN_F, any other chamber its fruiting ranges; out
         of range for any block counts and the first such block names it.
      3. stuck: the exact same value for SENSOR_STUCK_MIN, or an impossible
         value (RH >= 100 only after HUMIDITY_SATURATED_POLLS polls in a row).
    Check 2 (quiet) runs once per poll in _check_quiet_sensors. A chamber with
    no active blocks, or a retired one, raises nothing. Only parameters with a
    value in this reading are judged; an impossible value is judged by check 3
    only. State is kept per sensor (env_alert_sensor_state); sensor_key None
    counts as one 'unknown' sensor per chamber.

    Never commits and never sends: it returns at most one alert for the sensor,
    {'keys': [(chamber_id, sensor_key, check), ...], 'args': (subject, body)},
    combining every check that fired; the caller sends it with
    _send_pending_alerts() after its commit."""
    if not _get_app_setting('alert_enabled', '0') == '1':
        return []

    chamber = conn.execute("SELECT * FROM chambers WHERE id=?", (chamber_id,)).fetchone()
    if not chamber:
        return []
    now = now or datetime.now()
    now_str = now.strftime(_TS_FMT)
    if is_retired(chamber):  # B-009: a retired chamber raises no alerts
        _reset_alert_rows(conn, chamber_id, None, now_str)
        return []
    chamber_name = chamber['name']
    sensor_key = str(sensor_key) if sensor_key not in (None, '') else UNKNOWN_SENSOR
    display = f"{chamber_name} ({sensor_name})" if sensor_name else chamber_name
    if sensor_key != UNKNOWN_SENSOR:
        # the sensor reports from this chamber now; rows from an old mapping go
        conn.execute("DELETE FROM env_alert_sensor_state WHERE sensor_key=? AND chamber_id<>?",
                     (sensor_key, chamber_id))

    batches = conn.execute(f"""
        SELECT label, species FROM batches
        WHERE {location_chamber_sql('')}=? AND status NOT IN ('done','contaminated','aborted')
        ORDER BY id
    """, (chamber_id,)).fetchall()
    if not batches:
        _reset_alert_rows(conn, chamber_id, sensor_key, now_str)
        return []

    values = {'temp': temp_f, 'humidity': humidity_rh, 'co2': co2_ppm}
    # range and stuck judge only plausible values; check 3b judges the rest
    judged = {p: v for p, v in values.items() if v is not None and _plausible(p, v)}
    found = []   # (check, short, body) for one combined message

    # Check 3b: impossible value in this reading
    limits = {'temp': (TEMP_PLAUSIBLE_LO_F, TEMP_PLAUSIBLE_HI_F),
              'humidity': (HUMIDITY_IMPOSSIBLE_LO, HUMIDITY_IMPOSSIBLE_HI)}
    for param, (lo, hi) in limits.items():
        val = values[param]
        if val is None:
            continue
        unit, name = _PARAM_UNITS[param], _PARAM_NAMES[param]
        bad = not _plausible(param, val)
        need = 1
        if param == 'humidity' and val >= HUMIDITY_IMPOSSIBLE_HI:
            need = HUMIDITY_SATURATED_POLLS   # one 100 % reading is not a failure
        detail = (f"{val:.1f}{unit} is impossible" if bad else f"{val:.1f}{unit} plausible")
        if bad and need > 1:
            detail += f" if it lasts {HUMIDITY_SATURATED_MIN} min"
        if _set_check(conn, chamber_id, sensor_key, f'impossible:{param}', bad,
                      val, lo, hi, detail, now, need=need):
            held = (f" for {HUMIDITY_SATURATED_MIN} min" if need > 1 else "")
            found.append((f'impossible:{param}', f"{name} impossible reading",
                          f"{display}: {name} read {val:.1f}{unit}{held}, which no working "
                          f"sensor reports (possible: above {lo:g} and below {hi:g}{unit}).\n"
                          f"Check: impossible value. The sensor has probably failed."))

    kind = _sensor_kind(conn, sensor_key)                            # B-034
    extra_high = _extra_high_settings(conn).get((chamber_id, kind))
    readings = _sensor_readings(conn, chamber_id, sensor_key, now,
                                max(ALERT_WINDOW_MIN, SENSOR_STUCK_MIN,
                                    extra_high[1] if extra_high else 0))

    # Check 1: out of range for the whole window
    timelines = [(b, _lookup_timeline(b['species'], conn)) for b in batches]   # B-017 cache
    checks = _COLONIZING_CHECKS if is_incubation(chamber) else _FRUITING_CHECKS
    window_start = now - timedelta(minutes=ALERT_WINDOW_MIN)
    for param, key, unit, margin in checks:
        if param not in judged:
            continue
        val = judged[param]
        ranges = []
        for b, tl in timelines:
            lo, hi = tl[key]
            ranges.append((lo - margin, hi + margin, b['label'], b['species']))
        pts = [p for p in readings[param] if p[0] > window_start]
        full, cover = _window_full(pts, now, ALERT_WINDOW_MIN)
        lo, hi = ranges[0][:2]
        if not full:
            _set_check(conn, chamber_id, sensor_key, param, None, val, lo, hi,
                       f"waiting: {cover}", now)
            continue
        wmin, wmax = min(v for _, v in pts), max(v for _, v in pts)
        hit = None
        for r_lo, r_hi, label, species in ranges:
            if wmax < r_lo:
                hit = ('LOW', 'below', 'highest', wmax, r_lo, r_hi, label, species)
                break
            if wmin > r_hi:
                hit = ('HIGH', 'above', 'lowest', wmin, r_lo, r_hi, label, species)
                break
        detail = f"last {ALERT_WINDOW_MIN} min: {cover}, {wmin:.1f}-{wmax:.1f}{unit}"
        if hit:
            word, side, edge, edge_val, lo, hi, label, species = hit
            detail += f", all {side} {lo:g}-{hi:g}{unit}"
        if _set_check(conn, chamber_id, sensor_key, param, bool(hit), val, lo, hi,
                      detail, now):
            name = _PARAM_NAMES[param]
            found.append((param, f"{name} {word}",
                          f"{display}: {name} stayed {side} {lo:g}-{hi:g}{unit} for "
                          f"{ALERT_WINDOW_MIN} min ({len(pts)} readings, {edge} "
                          f"{edge_val:.1f}{unit}; now {val:.1f}{unit}).\n"
                          f"Check: out of range for the whole window. Look for a failed "
                          f"humidifier, heater, fan or sensor.\n"
                          f"Affected batch: {label} ({species})"))

    # Check 1b (B-034): optional extra high-temperature alert for this chamber
    # and sensor kind; at or above the threshold for the whole window
    if extra_high is None:
        conn.execute("DELETE FROM env_alert_sensor_state WHERE chamber_id=? AND sensor_key=? "
                     "AND parameter=?", (chamber_id, sensor_key, EXTRA_HIGH_CHECK))
    elif 'temp' in judged:
        thr, mins = extra_high
        where = dict(EXTRA_HIGH_KINDS)[kind]
        val = judged['temp']
        pts = [p for p in readings['temp'] if p[0] > now - timedelta(minutes=mins)]
        full, cover = _window_full(pts, now, mins)
        if not full:
            _set_check(conn, chamber_id, sensor_key, EXTRA_HIGH_CHECK, None, val, None, thr,
                       f"waiting: {cover}", now)
        else:
            wmin, wmax = min(v for _, v in pts), max(v for _, v in pts)
            hit = wmin >= thr
            detail = (f"{where}, last {mins} min: {cover}, {wmin:.1f}-{wmax:.1f}°F"
                      + (f", all at or above {thr:g}°F" if hit else f"; alerts at {thr:g}°F"))
            if _set_check(conn, chamber_id, sensor_key, EXTRA_HIGH_CHECK, hit, val, None, thr,
                          detail, now):
                found.append((EXTRA_HIGH_CHECK, f"Temperature at or above {thr:g}°F",
                              f"{display}: {where} temperature stayed at or above {thr:g}°F "
                              f"for {mins} min ({len(pts)} readings, lowest {wmin:.1f}°F; "
                              f"now {val:.1f}°F).\n"
                              f"Check: extra high-temperature alert ({where}), set on the "
                              f"Alert Settings page.\n"
                              f"Blocks here: " + ", ".join(b['label'] for b in batches)))

    # Check 3a: the exact same value for SENSOR_STUCK_MIN
    stuck_start = now - timedelta(minutes=SENSOR_STUCK_MIN)
    for param, _ in _PARAM_COLUMNS:
        if param not in judged:
            continue
        val = judged[param]
        pts = [p for p in readings[param] if p[0] > stuck_start]
        full, cover = _window_full(pts, now, SENSOR_STUCK_MIN)
        check = f'stuck:{param}'
        if not full:
            _set_check(conn, chamber_id, sensor_key, check, None, val, None, None,
                       f"waiting: {cover}", now)
            continue
        distinct = {v for _, v in pts}
        stuck = len(distinct) == 1
        unit, name = _PARAM_UNITS[param], _PARAM_NAMES[param]
        detail = (f"exactly {val:.1f}{unit} for {cover}" if stuck
                  else f"{len(distinct)} different values, {cover}")
        if _set_check(conn, chamber_id, sensor_key, check, stuck, val, None, None,
                      detail, now):
            found.append((check, f"{name} sensor stuck",
                          f"{display}: {name} has read exactly {val:.1f}{unit} for "
                          f"{SENSOR_STUCK_MIN} min ({len(pts)} readings).\n"
                          f"Check: sensor stuck. The sensor may have frozen or failed."))

    return _sensor_message(chamber_id, sensor_key, display, found)


# B-029 check 2 judges a sensor quiet only while the poller is running: a gap
# between polls longer than POLL_GAP_RESET_MIN (app stopped, PC asleep) starts
# the clock again, so nothing alerts for the time the app was down.
_POLL_CLOCK = {'last': None, 'up_since': None}


def _reset_poll_clock():
    _POLL_CLOCK.update(last=None, up_since=None)
    _reset_poll_health()


def _note_poll_run(now):
    """Record a poll that ran; return when the poller's current run started."""
    last = _POLL_CLOCK['last']
    if last is None or now < last or now - last > timedelta(minutes=POLL_GAP_RESET_MIN):
        _POLL_CLOCK['up_since'] = now
    _POLL_CLOCK['last'] = now
    return _POLL_CLOCK['up_since']


# B-029 summary / dead-poller watchdog. A poll SUCCEEDS when it stores at least
# one reading. The watchdog thread (started with the scheduler at app start-up,
# never at import) alerts once when no poll has succeeded for POLLER_DOWN_MIN
# while the app is up: poll thread dead, poll failing, Govee or network down, or
# every sensor silent. While that holds, per-sensor quiet alerts are held back.
_HEALTH_LOCK = threading.Lock()
_POLL_HEALTH = {}


def _reset_poll_health(started=None):
    with _HEALTH_LOCK:
        _POLL_HEALTH.clear()
        _POLL_HEALTH.update(since=started, last_tick=None, last_success=None, alerted=False,
                            clear_since=None, last_attempt=None)


_reset_poll_health()


def _note_poll_success(now):
    with _HEALTH_LOCK:
        _POLL_HEALTH['last_success'] = now


def _all_silent(now, up_since):
    """True when no poll has stored a reading for SENSOR_QUIET_MIN of the
    poller's current run: the summary alert covers it, not per-sensor ones."""
    with _HEALTH_LOCK:
        last = _POLL_HEALTH['last_success']
    ref = max(last, up_since) if last else up_since
    return now - ref >= timedelta(minutes=SENSOR_QUIET_MIN)


_CLIMATE_SENSORS_SQL = """
    SELECT g.device_id, g.device_name, g.chamber_id, g.last_synced, c.name AS chamber_name,
           c.retired_at,
           (SELECT COUNT(*) FROM batches b
             WHERE """ + location_chamber_sql('b') + """ = g.chamber_id
               AND b.status NOT IN ('done','contaminated','aborted')) AS active_blocks
    FROM govee_devices g JOIN chambers c ON c.id = g.chamber_id
    WHERE g.enabled = 1 AND COALESCE(g.is_ambient, 0) = 0
      AND g.last_synced IS NOT NULL
      AND COALESCE(g.device_type, 'sensor') = 'sensor'
    ORDER BY g.chamber_id, g.device_id"""


def _check_quiet_sensors(conn, now, up_since):
    """Check 2 (B-029): a climate sensor with no reading for SENSOR_QUIET_MIN.

    A climate sensor is an enabled, non-ambient sensor mapped to a chamber
    that has reported before (last_synced is set only when the poll stored a
    reading with temperature and humidity, so misters, lights and plugs never
    qualify). Quiet time counts from the later of its last reading and the
    start of the poller's current run (up_since). A retired chamber or one
    with no active blocks raises nothing. When every sensor is silent
    (_all_silent) the watchdog's one summary covers it, so none alerts here.
    Alerts once per outage; resets when a reading arrives. Never commits or
    sends."""
    if not _get_app_setting('alert_enabled', '0') == '1':
        return []
    now_str = now.strftime(_TS_FMT)
    everyone_silent = _all_silent(now, up_since)
    pending = []
    for s in conn.execute(_CLIMATE_SENSORS_SQL).fetchall():
        if s['retired_at'] or not s['active_blocks']:
            _reset_alert_rows(conn, s['chamber_id'], s['device_id'], now_str)
            continue
        last = _parse_ts(s['last_synced'])
        if last is None:
            continue
        last = min(last, now)              # a clock change can leave it in the future
        quiet = now - max(last, up_since) >= timedelta(minutes=SENSOR_QUIET_MIN)
        age = int((now - last).total_seconds() // 60)
        detail = f"last reading {last.strftime('%Y-%m-%d %H:%M')} ({age} min ago)"
        if not quiet and age >= SENSOR_QUIET_MIN:
            detail += "; poller restarted, not judged yet"
        state = quiet
        if quiet and everyone_silent:
            state = None
            detail += "; no sensor reporting, covered by the summary alert"
        display = f"{s['chamber_name']} ({s['device_name'] or s['device_id']})"
        if _set_check(conn, s['chamber_id'], s['device_id'], 'quiet', state,
                      None, None, None, detail, now):
            pending += _sensor_message(s['chamber_id'], s['device_id'], display, [(
                'quiet', "sensor quiet",
                f"{display}: no reading for {age} min (last "
                f"{last.strftime('%Y-%m-%d %H:%M')}) while the poller is running.\n"
                f"Check: sensor quiet. Look at the sensor's battery, power and Wi-Fi.")])
    return pending


def _watchdog_tick(now):
    """One watchdog look (B-029). Returns True if the summary alert went out.

    Judges only while the app is up: the clock starts at app start-up and
    starts again after a gap longer than POLL_GAP_RESET_MIN between looks (PC
    asleep), so it never fires in the first POLLER_DOWN_MIN. Alerts once, then
    re-arms after ALERT_CLEAR_HOLD_MIN of successful polls; a failed send is
    retried at most once per ALERT_POLL_MIN."""
    with _HEALTH_LOCK:
        h = _POLL_HEALTH
        last_tick = h['last_tick']
        if h['since'] is None or (last_tick is not None and (
                now < last_tick or now - last_tick > timedelta(minutes=POLL_GAP_RESET_MIN))):
            h['since'] = now
        h['last_tick'] = now
        last = h['last_success']
        ref = max(last, h['since']) if last else h['since']
        down = now - ref >= timedelta(minutes=POLLER_DOWN_MIN)
        due = False
        if down:
            h['clear_since'] = None
            due = not h['alerted'] and (h['last_attempt'] is None or now - h['last_attempt']
                                        >= timedelta(minutes=ALERT_POLL_MIN))
        elif h['alerted']:
            h['clear_since'] = h['clear_since'] or now
            if now - h['clear_since'] >= timedelta(minutes=ALERT_CLEAR_HOLD_MIN):
                h['alerted'], h['clear_since'] = False, None
        else:
            h['last_attempt'] = None
    if not due or _get_app_setting('alert_enabled', '0') != '1':
        return False
    try:
        conn = get_db()
        try:
            watched = [s for s in conn.execute(_CLIMATE_SENSORS_SQL).fetchall()
                       if not s['retired_at'] and s['active_blocks']]
        finally:
            conn.close()
    except Exception as e:
        import logging
        logging.getLogger(__name__).error("watchdog could not read sensors: %s", e)
        return False
    if not watched:
        return False        # nothing to watch: no climate sensor guards a block
    mins = int((now - ref).total_seconds() // 60)
    names = ", ".join(f"{s['chamber_name']} ({s['device_name'] or s['device_id']})"
                      for s in watched)
    since = (f"last successful poll {last.strftime('%Y-%m-%d %H:%M')}" if last
             else "no successful poll since the app started")
    ok = _deliver("Alert: no sensors reporting",
                  f"No sensor has reported for {mins} min ({since}).\n"
                  f"Govee, the network or the app's poller may be down.\n"
                  f"Sensors: {names}\n"
                  f"Check: no sensors reporting (one summary instead of one alert per sensor).")
    with _HEALTH_LOCK:
        h['last_attempt'] = now
        if ok:
            h['alerted'] = True
    return ok


_WATCHDOG = {'thread': None, 'stop': None}
_WATCHDOG_LOCK = threading.Lock()


def _watchdog_loop(stop):
    import logging
    log = logging.getLogger(__name__)
    while not stop.wait(WATCHDOG_INTERVAL_SEC):
        try:
            with app.app_context():
                _watchdog_tick(datetime.now())
        except Exception as e:
            log.error("poll watchdog failed: %s", e)


def start_poll_watchdog():
    """Start the watchdog thread once per process (B-029); never at import."""
    with _WATCHDOG_LOCK:
        t = _WATCHDOG['thread']
        if t is not None and t.is_alive():
            return t
        _reset_poll_health(started=datetime.now())
        stop = threading.Event()
        t = threading.Thread(target=_watchdog_loop, args=(stop,), name='poll-watchdog',
                             daemon=True)
        _WATCHDOG.update(thread=t, stop=stop)
        t.start()
        return t


def _deliver(subject, body):
    """Send on every channel; True when at least one delivered."""
    import logging
    log = logging.getLogger(__name__)
    delivered = False
    for send in (_send_ntfy_alert, _send_alert_email):
        try:
            if send(subject, body):
                delivered = True
        except Exception as e:
            log.error("alert send failed (%s): %s", getattr(send, '__name__', 'send'), e)
    return delivered


def _send_pending_alerts(pending):
    """Send alerts returned by the checks. Call only after the commit (B-023).

    An alert counts as delivered when at least one channel (ntfy or email) sends
    it. If none does, the failure is logged at error level and the alerted flag
    of every check in it is cleared, so the next poll that still sees the
    condition retries: at most one retry per poll. Returns the keys that were
    not delivered."""
    import logging
    log = logging.getLogger(__name__)
    failed = []
    for item in pending or ():
        if not _deliver(*item['args']):
            log.error("alert not delivered, will retry on the next poll: %s", item['keys'])
            failed += item['keys']
    if failed:
        try:
            conn = get_db()
            try:
                conn.executemany(
                    "UPDATE env_alert_sensor_state SET alerted=0, clear_since=NULL "
                    "WHERE chamber_id=? AND sensor_key=? AND parameter=?", failed)
                conn.commit()
            finally:
                conn.close()
        except Exception as e:
            log.error("could not clear alerted flag for retry: %s", e)
    return failed


_CHECK_LABELS = {'range': 'Out of range (window)', 'stuck': 'Sensor stuck',
                 'impossible': 'Impossible value', 'quiet': 'Sensor quiet',
                 'extra_high': 'Extra high temperature'}   # B-034


def _alert_state_view(row):
    """One env_alert_sensor_state row as the settings page shows it (B-029)."""
    key = row['parameter'] or ''
    kind, _, param = key.partition(':') if ':' in key else (
        ('quiet', '', '') if key == 'quiet' else ('range', '', key))
    detail = row['detail'] or ''
    if row['alerted'] and not row['streak']:
        state = 'cleared, waiting to re-arm'
    elif row['alerted']:
        state = 'alert sent'
    elif row['streak'] and kind == 'impossible':
        state = 'watching'
    elif row['streak']:
        state = 'failing, alert not delivered yet'
    elif detail.startswith('waiting'):
        state = 'waiting for data'
    else:
        state = 'ok'
    return {'chamber_name': row['chamber_name'], 'sensor_name': row['sensor_name'],
            'check': _CHECK_LABELS.get(kind, kind),
            'parameter': _PARAM_NAMES.get(param, param),
            'state': state, 'detail': detail,
            'last_value': row['last_value'],
            'range': (f"{row['range_lo']:g}-{row['range_hi']:g}"
                      if row['range_lo'] is not None and row['range_hi'] is not None else ''),
            'updated_at': row['updated_at']}


@app.route('/settings/alerts', methods=['GET', 'POST'])
def alert_settings():
    init_db()
    conn = get_db()

    if request.method == 'POST':
        action = request.form.get('action')
        if action == 'save':
            _set_app_setting(conn, 'alert_ntfy_topic', request.form.get('alert_ntfy_topic', '').strip())
            _set_app_setting(conn, 'alert_gmail',      request.form.get('alert_gmail', '').strip())
            _set_app_setting(conn, 'alert_enabled', '1' if request.form.get('alert_enabled') else '0')
            conn.commit()
            flash('Alert settings saved.', 'success')
        elif action == 'test':
            topic = request.form.get('alert_ntfy_topic', '').strip()
            gmail = request.form.get('alert_gmail', '').strip()
            if topic:
                _set_app_setting(conn, 'alert_ntfy_topic', topic)
            if gmail:
                _set_app_setting(conn, 'alert_gmail', gmail)
            _set_app_setting(conn, 'alert_enabled', '1' if request.form.get('alert_enabled') else '0')
            conn.commit()
            results = []
            # ntfy test
            if topic:
                import urllib.request as _ur
                body = (b"Test Chamber (Test Sensor): Humidity stayed below 85-95% for 90 min\n"
                        b"Check: out of range for the whole window (test message)")
                try:
                    req = _ur.Request(f"https://ntfy.sh/{topic}", data=body,
                                      headers={'Title': 'Test Alert - Mushroom Tracker',
                                               'Priority': 'high', 'Tags': 'mushroom'},
                                      method='POST')
                    _ur.urlopen(req, timeout=10)
                    results.append('ntfy notification sent')
                except Exception as e:
                    results.append(f'ntfy error: {e}')
            # email test
            if gmail and _get_gmail_password():
                _send_alert_email('Test Alert - Mushroom Tracker',
                                  'Test Chamber (Test Sensor): Humidity stayed below 85-95% '
                                  'for 90 min\nCheck: out of range for the whole window '
                                  '(test message)')
                results.append('email sent')
            elif gmail:
                results.append('email skipped — GMAIL_APP_PASSWORD not set')
            flash(', '.join(results) if results else 'Nothing sent — enter a topic or Gmail address.', 'success')
        elif action == 'extra_high_save':
            # B-034: one form row per chamber and sensor kind; blank threshold = off
            errors, on = [], 0
            for ch in conn.execute("SELECT id, name FROM chambers").fetchall():
                for kind, where in EXTRA_HIGH_KINDS:
                    f_key, m_key = _extra_high_keys(ch['id'], kind)
                    if f_key not in request.form:
                        continue
                    thr, mins, err = _parse_extra_high(request.form.get(f_key),
                                                       request.form.get(m_key))
                    if err:
                        errors.append(f"{ch['name']} {where}: {err}")
                        continue
                    if thr is None:
                        conn.execute("DELETE FROM app_settings WHERE key IN (?, ?)",
                                     (f_key, m_key))
                    else:
                        _set_app_setting(conn, f_key, f"{thr:g}")
                        _set_app_setting(conn, m_key, str(mins))
                        on += 1
            conn.commit()
            if errors:
                flash('Not saved: ' + '; '.join(errors), 'error')
            else:
                flash(f'Extra high-temperature alerts saved ({on} on).', 'success')
        elif action == 'extra_high_off':
            conn.execute("DELETE FROM app_settings WHERE key LIKE 'extra_high_%'")
            conn.commit()
            flash('Extra high-temperature alerts turned off.', 'success')
        conn.close()
        return redirect(url_for('alert_settings'))

    settings = {r['key']: r['value'] for r in conn.execute("SELECT key,value FROM app_settings").fetchall()}
    rows = conn.execute("""
        SELECT a.*, c.name AS chamber_name,
               COALESCE(g.device_name, a.sensor_key) AS sensor_name
        FROM env_alert_sensor_state a
        JOIN chambers c ON c.id = a.chamber_id
        LEFT JOIN govee_devices g ON g.device_id = a.sensor_key
        WHERE a.sensor_key = ? OR (g.chamber_id = a.chamber_id AND g.enabled = 1)
        ORDER BY c.name, sensor_name, a.parameter
    """, (UNKNOWN_SENSOR,)).fetchall()   # B-023: per sensor; unmapped sensors not listed
    conn.close()
    alert_state = [_alert_state_view(r) for r in rows]
    # B-034: extra high-temperature rows, one per active chamber
    conn = get_db()
    rules = _extra_high_settings(conn)
    block_sensors = {}
    for g in conn.execute("SELECT chamber_id, COALESCE(device_name, device_id) AS name "
                          "FROM govee_devices WHERE role=? AND enabled=1 AND chamber_id IS NOT NULL",
                          (BLOCK_SURFACE_ROLE,)).fetchall():
        block_sensors.setdefault(g['chamber_id'], []).append(g['name'])
    extra_high = []
    for ch in active_chambers(conn):
        row = {'id': ch['id'], 'name': ch['name'], 'kinds': [],
               'block_sensors': block_sensors.get(ch['id'], [])}
        for kind, where in EXTRA_HIGH_KINDS:
            f_key, m_key = _extra_high_keys(ch['id'], kind)
            thr, mins = rules.get((ch['id'], kind), (None, None))
            row['kinds'].append({'kind': kind, 'label': where, 'f_key': f_key, 'm_key': m_key,
                                 'threshold': '' if thr is None else f"{thr:g}",
                                 'minutes': '' if mins is None else str(mins)})
        extra_high.append(row)
    conn.close()
    with _HEALTH_LOCK:
        health = dict(_POLL_HEALTH)
    return render_template('alert_settings.html', settings=settings,
                           alert_state=alert_state, gmail_pw_set=bool(_get_gmail_password()),
                           poll_health=health, extra_high=extra_high,
                           extra_high_on=bool(rules), alert_window_min=ALERT_WINDOW_MIN)


# ── Govee CSV Import ──────────────────────────────────────────────────────────

def _parse_govee_csv(conn, content, chamber_id, shelf=None):
    """Parse a Govee H5179 CSV export and insert new rows. Returns (inserted, skipped)."""
    reader = csv.reader(io.StringIO(content))
    ts_col = temp_col = hum_col = co2_col = None
    use_celsius = False
    headers_found = False

    # B-021: a reading is a duplicate only for the same chamber AND shelf, so a
    # second shelf's sensor at the same timestamp is kept. IS matches NULL.
    existing = {r[0] for r in conn.execute(
        "SELECT logged_at FROM environment_logs WHERE chamber_id IS ? AND shelf IS ?",
        (chamber_id, shelf)
    ).fetchall()}

    inserted = skipped = updated = 0

    for row in reader:
        if not row or all(c.strip() == '' for c in row):
            continue

        if not headers_found:
            hdrs = [c.strip().lower() for c in row]
            for i, h in enumerate(hdrs):
                if any(k in h for k in ('time', 'date')):
                    ts_col = i
                if 'temp' in h:
                    temp_col = i
                    use_celsius = any(k in h for k in ('°c', '(c)', 'celsius', 'cel'))
                if 'humid' in h:
                    hum_col = i
                if any(k in h for k in ('co2', 'co₂', 'carbon')):
                    co2_col = i
            if ts_col is None or temp_col is None or hum_col is None:
                raise ValueError(
                    f"Could not find Timestamp, Temperature, and Humidity columns. "
                    f"Headers detected: {row}"
                )
            headers_found = True
            continue

        try:
            ts_raw   = row[ts_col].strip()
            temp_raw = row[temp_col].strip()
            hum_raw  = row[hum_col].strip()
        except IndexError:
            continue

        # Parse timestamp — try common Govee formats
        ts = None
        for fmt in ("%Y-%m-%d %H:%M:%S", "%m/%d/%Y %H:%M:%S",
                    "%Y/%m/%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S",
                    "%m/%d/%Y %I:%M:%S %p"):
            try:
                ts = datetime.strptime(ts_raw, fmt)
                break
            except ValueError:
                continue
        if ts is None:
            continue

        ts_str = ts.strftime("%Y-%m-%d %H:%M:%S")
        if ts_str in existing:
            # Backfill CO2 into an existing ambient row that has no CO2 yet
            if co2_col is not None and chamber_id is None:
                try:
                    co2_raw = row[co2_col].strip()
                    co2_val = round(float(''.join(c for c in co2_raw if c in '0123456789.-')))
                    conn.execute(
                        "UPDATE environment_logs SET co2_ppm=? "
                        "WHERE chamber_id IS NULL AND batch_id IS NULL "
                        "AND shelf IS ? AND logged_at=? AND co2_ppm IS NULL",
                        (co2_val, shelf, ts_str)
                    )
                    updated += 1
                except (ValueError, IndexError):
                    skipped += 1
            else:
                skipped += 1
            continue

        try:
            temp_val = float(''.join(c for c in temp_raw if c in '0123456789.-'))
            hum_val  = float(''.join(c for c in hum_raw  if c in '0123456789.-'))
        except ValueError:
            continue

        if use_celsius:
            temp_val = temp_val * 9 / 5 + 32
        temp_val = round(temp_val, 1)
        hum_val  = round(hum_val, 1)

        co2_val = None
        if co2_col is not None:
            try:
                co2_raw = row[co2_col].strip()
                co2_val = round(float(''.join(c for c in co2_raw if c in '0123456789.-')))
            except (ValueError, IndexError):
                pass

        conn.execute(
            "INSERT INTO environment_logs (chamber_id, logged_at, phase, temp_f, humidity_rh, co2_ppm, shelf) "
            "VALUES (?, ?, 'fruiting', ?, ?, ?, ?)",
            (chamber_id, ts_str, temp_val, hum_val, co2_val, shelf)
        )
        existing.add(ts_str)
        inserted += 1

    return inserted, updated, skipped


@app.route('/env/import', methods=['GET', 'POST'])
def env_import():
    init_db()
    conn = get_db()
    chambers = conn.execute("SELECT * FROM chambers ORDER BY id").fetchall()
    conn.close()

    if request.method == 'POST':
        raw_id     = request.form.get('chamber_id')
        chamber_id = int(raw_id) if raw_id else None
        raw_shelf  = request.form.get('shelf')
        shelf      = int(raw_shelf) if raw_shelf else None
        f = request.files.get('csv_file')
        if not f or not f.filename:
            flash('No file selected.', 'error')
            return redirect(url_for('env_import'))
        if not f.filename.lower().endswith('.csv'):
            flash('File must be a .csv export from the Govee app.', 'error')
            return redirect(url_for('env_import'))
        try:
            content  = f.stream.read().decode('utf-8-sig')
            conn     = get_db()
            inserted, updated, skipped = _parse_govee_csv(conn, content, chamber_id, shelf=shelf)
            conn.commit()
            conn.close()
            parts = []
            if inserted:
                parts.append(f"{inserted} row{'s' if inserted != 1 else ''} inserted")
            if updated:
                parts.append(f"{updated} row{'s' if updated != 1 else ''} updated with CO2")
            if skipped:
                parts.append(f"{skipped} duplicate{'s' if skipped != 1 else ''} skipped")
            flash(f"Import complete: {', '.join(parts) or 'nothing to import'}.", 'success')
        except Exception as exc:
            flash(f"Import failed: {exc}", 'error')
        return redirect(url_for('env_history'))

    return render_template('env_import.html', chambers=chambers)


# ── Roadmap ───────────────────────────────────────────────────────────────────

def _roadmap_display_status(m: dict, gate_results: dict, today: date) -> tuple:
    """Return (display_status, gate_result) for one milestone row."""
    if m['gate_type'] == 'auto' and m['gate_key']:
        gate = gate_results.get(m['gate_key'], {})
        gs = gate.get('status', 'pending')
        try:
            target = date.fromisoformat(m['target_date'])
        except Exception:
            target = today
        if gs == 'complete':
            return 'complete', gate
        elif gs == 'on_track':
            return ('on_track' if target >= today else 'at_risk'), gate
        else:
            days_out = (target - today).days
            return ('at_risk' if days_out <= 30 else 'pending'), gate
    return m['status'], None


@app.route('/saved-recipes')
def saved_recipes_list():
    init_db()
    conn = get_db()
    rows = conn.execute(
        "SELECT * FROM saved_recipes ORDER BY type, name"
    ).fetchall()
    conn.close()
    recipes = []
    for r in rows:
        try:
            params = json.loads(r['params_json']) if r['params_json'] else {}
        except Exception:
            params = {}
        recipes.append({'row': r, 'params': params})
    return render_template('saved_recipes.html', recipes=recipes)


@app.route('/api/save-recipe', methods=['POST'])
def api_save_recipe():
    init_db()
    data = request.get_json()
    if not data or not data.get('name') or not data.get('type') or not data.get('base_recipe'):
        return {'ok': False, 'error': 'Missing required fields'}, 400
    conn = get_db()
    conn.execute(
        "INSERT INTO saved_recipes (name, type, base_recipe, params_json, notes) VALUES (?,?,?,?,?)",
        (data['name'].strip(),
         data['type'],
         data['base_recipe'],
         json.dumps(data.get('params', {})),
         data.get('notes', '').strip() or None))
    conn.commit()
    new_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    conn.close()
    return {'ok': True, 'id': new_id}


@app.route('/saved-recipes/<int:recipe_id>/delete', methods=['POST'])
def saved_recipe_delete(recipe_id):
    conn = get_db()
    conn.execute("DELETE FROM saved_recipes WHERE id=?", (recipe_id,))
    conn.commit()
    conn.close()
    flash('Recipe preset deleted.', 'success')
    return redirect(url_for('saved_recipes_list'))


@app.route('/recipes')
def recipes():
    return render_template('recipes.html')


@app.route('/roadmap')
def roadmap():
    init_db()
    conn = get_db()
    milestones = conn.execute(
        "SELECT * FROM roadmap_milestones ORDER BY target_date, id"
    ).fetchall()
    conn.close()

    try:
        gate_results = evaluate_gates(db_path=active_db_path())
    except Exception:
        gate_results = {}

    today = date.today()
    phases: dict = {}

    for row in milestones:
        m = dict(row)
        m['display_status'], m['gate_result'] = _roadmap_display_status(m, gate_results, today)
        ph = m['phase']
        if ph not in phases:
            phases[ph] = {'label': m['phase_label'], 'milestones': []}
        phases[ph]['milestones'].append(m)

    phases = dict(sorted(phases.items()))
    all_ms = [m for ph in phases.values() for m in ph['milestones']]
    total          = len(all_ms)
    complete_count = sum(1 for m in all_ms if m['display_status'] == 'complete')
    at_risk_count  = sum(1 for m in all_ms if m['display_status'] == 'at_risk')
    days_to_market = (date(2027, 5, 24) - today).days

    return render_template('roadmap.html',
        phases=phases, today=str(today),
        total=total, complete_count=complete_count,
        at_risk_count=at_risk_count, days_to_market=days_to_market,
        gate_results=gate_results)


@app.route('/roadmap/milestone/<int:mid>/complete', methods=['POST'])
def roadmap_milestone_complete(mid):
    conn = get_db()
    m = conn.execute("SELECT status, gate_type FROM roadmap_milestones WHERE id=?", (mid,)).fetchone()
    if m and m['gate_type'] == 'manual':
        if m['status'] == 'complete':
            conn.execute(
                "UPDATE roadmap_milestones SET status='pending', completed_at=NULL WHERE id=?",
                (mid,))
        else:
            conn.execute(
                "UPDATE roadmap_milestones SET status='complete', completed_at=? WHERE id=?",
                (str(date.today()), mid))
        conn.commit()
    conn.close()
    return redirect(url_for('roadmap'))


@app.route('/roadmap/milestone/<int:mid>/note', methods=['POST'])
def roadmap_milestone_note(mid):
    note = request.form.get('notes', '').strip() or None
    conn = get_db()
    conn.execute("UPDATE roadmap_milestones SET notes=? WHERE id=?", (note, mid))
    conn.commit()
    conn.close()
    return redirect(url_for('roadmap'))


# ── Interactive Q&A ───────────────────────────────────────────────────────────

_ASK_SYSTEM = (
    "You are a mushroom cultivation data analyst for a small farm operation. "
    "Use run_sql to query the SQLite database and answer questions about batches, "
    "harvests, yields, contamination rates, environmental conditions, and performance. "
    "Always query before answering — never guess at data. "
    "Keep answers concise and conversational. "
    "Never run UPDATE, INSERT, DELETE, DROP, or any write operation."
)

_ASK_TOOLS = [
    {
        "name": "run_sql",
        "description": "Execute a read-only SQL SELECT query against the mushroom tracker database.",
        "input_schema": {
            "type": "object",
            "properties": {"query": {"type": "string", "description": "A SQL SELECT statement"}},
            "required": ["query"],
        },
    },
    {
        "name": "get_schema",
        "description": "Get the database schema — table names and column definitions.",
        "input_schema": {"type": "object", "properties": {}, "required": []},
    },
]


def _ask_schema_text():
    conn = get_db()
    tables = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
    ).fetchall()
    parts = []
    for t in tables:
        cols = conn.execute(f"PRAGMA table_info({t['name']})").fetchall()
        col_str = ', '.join(f"{c['name']} {c['type']}" for c in cols)
        parts.append(f"{t['name']}({col_str})")
    conn.close()
    return '\n'.join(parts)


@app.route('/ask', methods=['POST'])
def ask():
    data = request.get_json(silent=True) or {}
    question = (data.get('question') or '').strip()
    context  = data.get('context') or {}
    history  = data.get('history') or []  # [{role, content}, ...] plain-text pairs

    if not question:
        return jsonify({'error': 'No question provided'}), 400

    try:
        client = _anthropic.Anthropic()
    except Exception:
        return jsonify({'error': 'AI client unavailable — check ANTHROPIC_API_KEY'}), 503

    # Prepend batch context to the question when present
    user_content = question
    if context.get('batch_id'):
        user_content = f"[Context: viewing batch #{context['batch_id']}]\n\n{question}"

    # Cap history to 10 messages (5 exchange pairs) to stay within token budget
    trimmed = history[-10:] if len(history) > 10 else history
    messages = [{'role': h['role'], 'content': h['content']} for h in trimmed]
    messages.append({'role': 'user', 'content': user_content})

    queries_run = []
    last_resp   = None

    try:
        for _ in range(5):
            resp = client.messages.create(
                model='claude-haiku-4-5-20251001',
                max_tokens=1024,
                system=_ASK_SYSTEM,
                tools=_ASK_TOOLS,
                messages=messages,
            )
            last_resp = resp
            if _TRACKER_AVAILABLE:
                _log_anthropic(resp, label="mushroom_qa")
            messages.append({'role': 'assistant', 'content': resp.content})

            if resp.stop_reason in ('end_turn', None):
                break
            if resp.stop_reason != 'tool_use':
                break

            tool_results = []
            for block in resp.content:
                if block.type != 'tool_use':
                    continue
                if block.name == 'get_schema':
                    result = _ask_schema_text()
                elif block.name == 'run_sql':
                    q = (block.input.get('query') or '').strip()
                    if not re.match(r'^\s*(SELECT|WITH)\b', q, re.IGNORECASE):
                        result = 'ERROR: Only SELECT/WITH queries are permitted.'
                    else:
                        try:
                            conn = get_db()
                            rows = conn.execute(q).fetchmany(200)
                            conn.close()
                            if rows:
                                cols = list(rows[0].keys())
                                lines = ['\t'.join(cols)]
                                lines += ['\t'.join('' if rows[i][c] is None else str(rows[i][c]) for c in cols)
                                          for i in range(len(rows))]
                                result = '\n'.join(lines)
                            else:
                                result = '(no rows)'
                            queries_run.append(q)
                        except Exception as e:
                            result = f'ERROR: {e}'
                else:
                    result = 'Unknown tool.'
                tool_results.append({
                    'type': 'tool_result',
                    'tool_use_id': block.id,
                    'content': result,
                })
            messages.append({'role': 'user', 'content': tool_results})

    except Exception as e:
        return jsonify({'error': str(e)}), 500

    if last_resp is None:
        return jsonify({'answer': 'No response generated.', 'queries_run': []}), 200

    answer = ' '.join(
        b.text for b in last_resp.content if hasattr(b, 'text')
    ).strip() or "I wasn't able to answer that question."

    return jsonify({'answer': answer, 'queries_run': queries_run})


if __name__ == '__main__':
    init_db()                  # creates the DB on a fresh install (B-003)
    start_background_jobs()    # B-027: after init_db, so light schedules can load
    from waitress import serve
    print("\n  Mushroom Tracker v2 running at http://localhost:5000\n")
    serve(app, host='0.0.0.0', port=5000, threads=8)
