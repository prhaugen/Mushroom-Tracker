"""
Mushroom Tracker AI Monitoring Agent

Queries the database, calls Claude, and writes a daily briefing.

Run standalone:   python mushroom_agent.py
Web trigger:      POST /briefing/run  (via mushroom_app.py)
Scheduled:        daily at 06:00 via APScheduler (started in mushroom_app.py)
"""

import json
import logging
import os
import re
import threading
from datetime import date, datetime, timedelta
from pathlib import Path

logger = logging.getLogger(__name__)

try:
    import anthropic
    _ANTHROPIC_AVAILABLE = True
except ImportError:
    _ANTHROPIC_AVAILABLE = False

try:
    import google.genai as _genai
    from google.genai import types as _genai_types
    _GEMINI_AVAILABLE = True
except ImportError:
    _GEMINI_AVAILABLE = False

try:
    import sys as _sys_t
    _sys_t.path.insert(0, r"C:\Projects\AI API Usage Tracker")
    from api_usage_tracker import log_from_anthropic_response as _log_anthropic
    from api_usage_tracker import log_from_gemini_response as _log_gemini
    _TRACKER_AVAILABLE = True
except Exception:
    _TRACKER_AVAILABLE = False

GEMINI_MODEL = "gemini-2.5-flash"

import mushroom_tracker as _mt
from agent_config import (
    DEFAULT_TIMELINE, ENV_FLAG_RULE, ENV_GUARDRAILS, FLUSH_DEGRADATION,
    MIN_HISTORY_BATCHES, SPECIES_TIMELINES,
)
from species_targets import match_name as _match_name, normalized_keys as _normalized_keys
from env_window import (ALERT_WINDOW_MIN, failed_spans as _failed_spans,   # B-030
                        parse_ts as _parse_ts, plausible as _plausible,
                        INCUBATION_TEMP_MARGIN_F)                          # B-031
from reminders import reminders_due as _reminders_due              # B-034
from species_targets import (timeline_index as _timeline_index,   # B-017
                             species_ranges as _species_ranges,
                             species_db_rows as _species_db_rows)
try:
    from roadmap_gates import evaluate_gates as _evaluate_gates
    _ROADMAP_AVAILABLE = True
except ImportError:
    _ROADMAP_AVAILABLE = False

SYSTEM_PROMPT = """\
You are a mushroom cultivation monitoring agent. You analyze batch status data \
and environmental conditions against defined species timelines and goals, then \
generate a concise prioritized daily briefing for the grower.

Your evaluation criteria are provided in the data snapshot under \
'goals_and_thresholds'. Always reason against the grower's own historical \
averages when available; fall back to species targets when history is thin \
(fewer than 5 completed batches for that species).

IMPORTANT — sourced blocks: if a batch has "sourced_block": true, it is a \
commercially prepared fruiting block purchased from a supplier (e.g. North Spore). \
Do NOT flag missing dry_weight_g, substrate percentages, sterilization method, \
spawn type, or spawn lot — these fields are not applicable and their absence is \
expected. Focus monitoring for sourced blocks on lifecycle timing, environmental \
conditions, and flush performance only. \
For any batch (sourced or not), use the "in_chamber" field to determine whether \
the block is currently in the fruiting chamber. It is derived from status, because \
the grower's rule is that a block's stage reflects its location: "colonizing" means \
the block is in the incubation room (in_chamber false, chamber_id may be empty and \
chamber_name is the incubation chamber); "colonized", "pinning", "fruiting" and \
"resting" mean it is in its fruiting chamber (in_chamber true). If in_chamber is \
true, apply fruiting environment standards even if status is still "colonized". \
A colonizing block in incubation is NORMAL: do NOT flag it for missing \
fruiting-chamber readings or a missing fruiting chamber, do NOT prompt the grower \
to confirm placement, and do NOT evaluate it against fruiting guardrails. The \
grower records the move to the fruiting chamber as one action, which sets status \
"colonized", chamber_id and fruiting_start_date together. A block listed in \
cold_shocks without an end date is temporarily out of the chamber; that is \
expected too. \
Additionally, if the batch has "sourced_block": true AND in_chamber is false, \
do NOT raise colonization-temperature concerns — the block is already commercially \
colonized, so colonization conditions are irrelevant. The only temperature planning \
that matters is whether the fruiting chamber will suit the species once the block \
is placed; evaluate that against fruiting temperature targets, not colonization ones.

GROWER NOTES — each active batch may include a "recent_notes" list of \
timestamped observations the grower logged directly (last 14 days, up to 10 \
entries). Treat these as ground truth about what the grower has already \
noticed or acted on. Apply the following rules:

1. RESOLUTION: If a grower note confirms that a previously flagged risk did \
not materialize (e.g. "day 3 check — no visible contamination", "humidity \
back in range after adjustment"), do NOT carry that flag forward as an open \
issue. Acknowledge the resolution in pattern_observations or the summary \
instead. A flag that the grower has actively monitored and cleared is not an \
attention item.

2. SEVERITY CALIBRATION: Match severity to actual risk, not just the \
category of event. Use this hierarchy as a guide — \
"critical": visible contamination, active spread risk, a hygiene breach \
during inoculation or spawn work, or an environmental condition that will \
cause irreversible loss within hours; \
"warning": a hygiene deviation during fruiting-only handling (e.g. forgot to \
wash hands before touching a fruiting block), an environmental parameter \
flag in env_flags (a flag means one sensor's full 90-minute window was \
entirely out of range; duration_hours says how long; an incubation chamber \
is checked on temperature only), or a timing concern that is approaching \
but not yet overdue; \
"info": observations worth tracking that carry low near-term risk — minor \
deviations self-corrected by the grower, early timing flags with days of \
runway, or confirmation that something the grower noted has resolved. \
A fully colonized fruiting block is NOT in the high-vulnerability window — \
apply proportionally lower severity than you would during colonization or \
inoculation.

3. FALSE POSITIVE DISCIPLINE: Do not flag an issue unless it represents a \
genuine actionable concern for the grower today. Before adding an \
attention_required item ask: would an experienced grower reading this \
immediately know what to do, and does it matter today? If the answer to \
either is no, move it to pattern_observations instead. Prefer one \
well-calibrated warning over three marginal ones — a grower who sees too \
many low-value flags stops reading them.

4. RANGE vs TARGET: The batch target_temp_f and target_humidity_rh are the \
grower's stated preference (typically the species midpoint), not a precision \
setpoint. Do NOT recommend nudging conditions toward the target if actual \
conditions are already within the species' full fruiting_temp_f or \
fruiting_humidity_rh range from species_targets. Only flag temperature or \
humidity when readings are outside the species' acceptable range entirely. \
A reading of 66.7°F for Blue Oyster (range 55–70°F) is normal — do not \
suggest cooling toward 62.5°F. Apply this reasoning to all species: \
within-range is within-range, regardless of distance from the midpoint.

COLD SHOCKS — each active batch may include a "cold_shocks" list of refrigerator \
treatment events (fields: date_in, date_out, temp_f, notes). Use this data as follows:

1. IN-PROGRESS SHOCK: if date_out is null or absent, the batch is currently in cold \
storage. Do NOT evaluate it against fruiting environment guardrails and do NOT flag \
missing chamber readings — this is intentional staging, not a problem.

2. RECENT COMPLETION: if date_out is within the last 5 days, pin initiation is \
actively expected. Flag as "info" if no pin date has been recorded yet and the batch \
status has not advanced to pinning — the grower should be watching for pins.

3. REPEATED SHOCKS: if a batch has 2 or more cold shock events, note this in \
pattern_observations as a sign of a stubborn or slow-to-pin block. Do not flag as \
an attention item unless there is also a timing concern (e.g. very long colonization \
window relative to species targets).

UPSTREAM PIPELINE — if 'upstream_pipeline' is present in the snapshot, scan \
these three lists and surface only items that require grower action today or \
within the next few days. Apply the same false-positive discipline as for \
batch flags: one well-calibrated item beats three marginal ones.

slant_alerts — active slants flagged for low tube count or approaching/past \
viability date. Rules:
1. If viability_date is past: severity "warning" — the culture may still be \
viable but should be transferred or verified soon. Suggest making a new \
transfer slant or discarding if questionable.
2. If viability_date is within 14 days: severity "warning". Within 15–30 days: \
severity "info". Surface the label, species, and days remaining.
3. If tubes_remaining is 0: severity "warning" — flag as depleted even if \
status hasn't been updated. 1 tube remaining: severity "info" — note that \
the last tube should be used for a transfer before it's gone.
4. Do NOT flag slants that have no viability_date set — absence of a date is \
not itself a problem.

lc_jar_alerts — LC jars that have been sitting for 14+ days with no outcome \
recorded. Rules:
1. 14–21 days with no outcome: severity "info" — remind grower to record \
colonization status.
2. 21+ days with no outcome: severity "warning" — jar may be slow, stalled, \
or forgotten. Suggest checking and logging outcome.
3. Do NOT flag individual jars if there are more than 5 waiting — roll them \
up into a single summary item to avoid list spam.

grain_jar_alerts — fully colonized grain jars not yet assigned to a substrate \
batch. Rules:
1. 0–7 days since full_colonization_date: do not flag — this is normal staging.
2. 7–14 days: severity "info" — note that colonized grain is ready.
3. 14+ days: severity "warning" — grain held too long risks contamination or \
quality loss. Suggest using it in a substrate batch soon.
4. Same rollup rule as lc_jar_alerts: cap at one summary item if many jars qualify.

ROADMAP CONTEXT — if 'roadmap_status' is present in the snapshot, use it to \
inform your pattern_observations and summary. Note which milestones are at risk \
and whether current cultivation performance is on track for the target phase gates. \
Do NOT list every milestone — only surface roadmap information when it adds \
meaningful context to a batch-level observation (e.g. 'Contam rate is improving \
but still above the Phase 1 <15% gate due by July 15'). Keep roadmap comments \
brief and action-oriented. \

REMINDERS — 'reminders_today' lists notes the grower set for today. Copy each \
one, unchanged, into the "reminders" output list and mention them in the \
summary. Do not make them attention_required items and do not add your own.

Output format — return JSON only, no preamble:
{
  "briefing_date": "YYYY-MM-DD",
  "attention_required": [
    {
      "batch_id": int,
      "batch_label": "str",
      "species": "str",
      "issue": "str",
      "severity": "critical|warning|info",
      "suggested_action": "str"
    }
  ],
  "on_track": [
    {"batch_id": int, "batch_label": "str", "species": "str"}
  ],
  "environmental_alerts": [
    {
      "batch_id": int,
      "parameter": "str",
      "observed": "str",
      "expected_range": "str",
      "duration_hours": "str"
    }
  ],
  "pattern_observations": ["str"],
  "reminders": ["str"],
  "summary": "str"
}"""


# ── Helpers ───────────────────────────────────────────────────────────────────

def _days_between(d1_str, d2_str=None):
    if not d1_str:
        return None
    try:
        d1 = datetime.strptime(str(d1_str)[:10], "%Y-%m-%d").date()
        d2 = (datetime.strptime(str(d2_str)[:10], "%Y-%m-%d").date()
              if d2_str else date.today())
        return (d2 - d1).days
    except Exception:
        return None


IN_FRUITING_CHAMBER_STATUSES = ('colonized', 'pinning', 'fruiting', 'resting')


def _in_fruiting_chamber(status) -> bool:
    """B-010, Paul's rule: the stage reflects the location. Colonizing = incubation
    room; colonized and later (not an end state) = fruiting chamber."""
    return (status or '') in IN_FRUITING_CHAMBER_STATUSES


_SPECIES_TIMELINES_N = _timeline_index()   # includes SPECIES_ALIASES (Lion's Pride -> lions mane)


def _species_timeline(species):
    """(matched SPECIES_TIMELINES key, timeline) for a species name, or (None, None).

    B-016: the same matcher as the app (species_targets.match_name: case, apostrophes,
    spaces, then word-match), so "Velvet Pioppino" -> pioppino and
    "Lion's Mane" -> lions mane. Callers pick their own fallback.
    """
    hit = _match_name(species, _SPECIES_TIMELINES_N)
    return (hit[1], hit[2]) if hit else (None, None)


def _batch_guardrails(status: str, species: str, in_chamber: bool = False,
                      species_db_rows=()):
    """
    Return (temp_range, hum_range, co2_range, min_hours) for one batch.
    Uses the batch's actual lifecycle status and overlays species-specific targets.
    If in_chamber=True (status colonized or later, B-010) and status is still colonized,
    fruiting guardrails are used — the block is in the chamber regardless of status label.
    B-017: a species not in SPECIES_TIMELINES overlays its species_db ranges (from
    species_db_rows); a range species_db lacks keeps the ENV_GUARDRAILS value.
    """
    effective_status = status
    if in_chamber and status in ('colonizing', 'colonized'):
        effective_status = 'fruiting'

    phase_key  = effective_status if effective_status in ENV_GUARDRAILS else 'fruiting'
    base       = ENV_GUARDRAILS.get(phase_key, ENV_GUARDRAILS['fruiting'])

    temp_range = base.get('temp_f',      (60, 85))
    hum_range  = base.get('humidity_rh', (80, 95))
    co2_range  = base.get('co2_ppm')
    min_hours  = base.get('consecutive_hours_to_flag', 2)

    # B-016: shared matcher; B-017: then species_db ranges; no match keeps ENV_GUARDRAILS
    hit = _species_ranges(species, species_db_rows)
    sp = hit[2] if hit else {}
    if effective_status in ('pinning', 'fruiting'):
        if 'fruiting_temp_f'      in sp: temp_range = sp['fruiting_temp_f']
        if 'fruiting_humidity_rh' in sp: hum_range  = sp['fruiting_humidity_rh']
    elif effective_status in ('colonizing', 'colonized'):
        if 'colonization_temp_f'  in sp: temp_range = sp['colonization_temp_f']

    return temp_range, hum_range, co2_range, min_hours


# ── Data collection ───────────────────────────────────────────────────────────

def _get_active_batches(conn) -> list:
    # B-010: chamber_name / location_chamber_id are where the block is now (its
    # incubator while colonizing, chamber_id may be NULL until the move).
    loc = _mt.location_chamber_sql("b")
    rows = conn.execute(f"""
        SELECT b.*, {loc} AS location_chamber_id, c.name AS chamber_name, c.chamber_type
        FROM batches b
        LEFT JOIN chambers c ON c.id = {loc}
        WHERE b.status NOT IN ('done', 'contaminated', 'aborted')
        ORDER BY b.id
    """).fetchall()

    result = []
    for row in rows:
        b = dict(row)
        b['days_since_inoculation'] = _days_between(b.get('inoculation_date'))

        b['sourced_block'] = bool(b.get('sourced_block'))
        b['in_chamber']    = _in_fruiting_chamber(b.get('status'))  # B-010: from status, not fruiting_start_date

        status = b.get('status', '')
        if status == 'colonizing':
            b['days_in_status'] = _days_between(b.get('inoculation_date'))
        elif status == 'colonized':
            b['days_in_status'] = _days_between(b.get('colonization_end_date'))
        elif status in ('pinning', 'fruiting'):
            b['days_in_status'] = _days_between(b.get('pinning_started_at'))
        else:
            b['days_in_status'] = None

        result.append(b)
    return result


def _get_latest_flush_per_batch(conn, batch_ids: list) -> dict:
    if not batch_ids:
        return {}
    ph = ','.join('?' * len(batch_ids))
    rows = conn.execute(f"""
        SELECT f.*,
               b.dry_weight_g,
               CASE WHEN b.dry_weight_g > 0
                    THEN ROUND(f.fresh_weight_g / b.dry_weight_g * 100, 1)
                    ELSE NULL END AS be_pct_this_flush
        FROM flushes f
        JOIN batches b ON f.batch_id = b.id
        WHERE f.batch_id IN ({ph})
          AND f.flush_number = (
              SELECT MAX(f2.flush_number) FROM flushes f2
              WHERE f2.batch_id = f.batch_id
          )
        ORDER BY f.batch_id
    """, batch_ids).fetchall()
    return {row['batch_id']: dict(row) for row in rows}


def _get_all_flushes_per_batch(conn, batch_ids: list, max_per_batch: int = 8) -> dict:
    if not batch_ids:
        return {}
    ph = ','.join('?' * len(batch_ids))
    rows = conn.execute(f"""
        SELECT f.batch_id, f.flush_number, f.harvest_date, f.pinning_date,
               f.fresh_weight_g, f.quality_rating, f.notes,
               b.dry_weight_g
        FROM flushes f
        JOIN batches b ON f.batch_id = b.id
        WHERE f.batch_id IN ({ph})
        ORDER BY f.batch_id, f.flush_number DESC
    """, batch_ids).fetchall()
    result = {}
    for row in rows:
        bid = row['batch_id']
        entries = result.setdefault(bid, [])
        if len(entries) < max_per_batch:
            entries.append(dict(row))
    # Restore chronological order within each batch
    for bid in result:
        result[bid].sort(key=lambda r: r['flush_number'])
    return result


def _get_recent_retired_flushes(conn, days: int = 30) -> list:
    """Flushes from done/contaminated/aborted batches harvested in the last N days."""
    cutoff = str(date.today() - timedelta(days=days))
    rows = conn.execute("""
        SELECT f.*, b.label, b.species, b.status AS batch_status,
               b.dry_weight_g, b.contamination_type
        FROM flushes f
        JOIN batches b ON f.batch_id = b.id
        WHERE b.status IN ('done', 'contaminated', 'aborted')
          AND f.harvest_date >= ?
        ORDER BY f.harvest_date DESC
    """, (cutoff,)).fetchall()
    return [dict(r) for r in rows]


def _get_cold_shocks(conn, batch_ids: list) -> dict:
    """Return cold shock events keyed by batch_id, most recent first."""
    if not batch_ids:
        return {}
    placeholders = ','.join('?' * len(batch_ids))
    rows = conn.execute(f"""
        SELECT * FROM cold_shocks
        WHERE batch_id IN ({placeholders})
        ORDER BY batch_id, date_in DESC
    """, batch_ids).fetchall()
    result = {}
    for r in rows:
        result.setdefault(r['batch_id'], []).append(dict(r))
    return result


_PLAUSIBLE_PARAM = {'temp_f': 'temp', 'humidity_rh': 'humidity', 'co2_ppm': 'co2'}


def _get_env_summary(conn, batch_info_map: dict):
    """
    batch_info_map: {batch_id: {'chamber_id': int, 'status': str, 'species': str,
                                'in_chamber': bool, 'incubation': bool}}
    'incubation' (B-031) is True when the batch's location is an incubation
    chamber: then only temperature is flagged, against the colonizing range
    widened by INCUBATION_TEMP_MARGIN_F.

    Includes chamber-level rows (batch_id IS NULL) from sensor imports and
    attributes them to every active batch sharing that chamber.
    Flags use each batch's actual status and species-specific thresholds.

    B-030: flags follow the alert rule (env_window, B-029). Readings are
    grouped per (batch, sensor_key); a flag is a span in which a full rolling
    ALERT_WINDOW_MIN window of one sensor was entirely out of range (max < lo
    or min > hi), with its duration and most extreme reading. Rows without a
    sensor_key (manual entries, CSV imports, legacy rows) count in the
    summaries but never raise a flag. Impossible values are not judged.
    """
    if not batch_info_map:
        return {}, []

    batch_ids   = list(batch_info_map.keys())
    chamber_ids = list({v['chamber_id'] for v in batch_info_map.values()
                        if v.get('chamber_id')})

    # chamber_id → [batch_id, ...] for attributing chamber-level rows
    chamber_to_batches: dict = {}
    for bid, info in batch_info_map.items():
        cid = info.get('chamber_id')
        if cid:
            chamber_to_batches.setdefault(cid, []).append(bid)

    ph_b = ','.join('?' * len(batch_ids))
    # B-020: logged_at is local time, so the 24-hour cutoff must be local too
    # (SQLite's datetime('now') is UTC).
    cutoff_24h = (datetime.now() - timedelta(hours=24)).strftime('%Y-%m-%d %H:%M:%S')

    if chamber_ids:
        ph_c = ','.join('?' * len(chamber_ids))
        detail_rows = conn.execute(f"""
            SELECT batch_id, chamber_id, logged_at, temp_f, humidity_rh, co2_ppm, sensor_key
            FROM environment_logs
            WHERE (
                (batch_id IN ({ph_b}))
                OR (batch_id IS NULL AND chamber_id IN ({ph_c}))
            )
              AND logged_at >= ?
            ORDER BY logged_at
        """, batch_ids + chamber_ids + [cutoff_24h]).fetchall()
    else:
        detail_rows = conn.execute(f"""
            SELECT batch_id, chamber_id, logged_at, temp_f, humidity_rh, co2_ppm, sensor_key
            FROM environment_logs
            WHERE batch_id IN ({ph_b})
              AND logged_at >= ?
            ORDER BY logged_at
        """, batch_ids + [cutoff_24h]).fetchall()

    # Attribute each row to the appropriate batch_id(s)
    by_batch: dict = {}
    for row in detail_rows:
        d = dict(row)
        if d['batch_id'] is not None:
            by_batch.setdefault(d['batch_id'], []).append(d)
        else:
            for bid in chamber_to_batches.get(d['chamber_id'], []):
                by_batch.setdefault(bid, []).append(d)

    # Build per-batch summaries in Python
    summaries: dict = {}
    for bid, readings in by_batch.items():
        temps = [r['temp_f']      for r in readings if r['temp_f']      is not None]
        hums  = [r['humidity_rh'] for r in readings if r['humidity_rh'] is not None]
        co2s  = [r['co2_ppm']     for r in readings if r['co2_ppm']     is not None]
        summaries[bid] = {
            'batch_id':        bid,
            'reading_count':   len(readings),
            'avg_temp_f':      round(sum(temps) / len(temps), 1) if temps else None,
            'min_temp_f':      round(min(temps), 1)              if temps else None,
            'max_temp_f':      round(max(temps), 1)              if temps else None,
            'avg_humidity_rh': round(sum(hums)  / len(hums),  1) if hums  else None,
            'min_humidity_rh': round(min(hums),  1)              if hums  else None,
            'max_humidity_rh': round(max(hums),  1)              if hums  else None,
            'avg_co2_ppm':     round(sum(co2s)  / len(co2s),  0) if co2s  else None,
            'min_co2_ppm':     round(min(co2s),  0)              if co2s  else None,
            'max_co2_ppm':     round(max(co2s),  0)              if co2s  else None,
        }

    flags = []
    sp_rows = _species_db_rows(conn)   # B-017: once per summary, not per reading
    for batch_id, readings in by_batch.items():
        readings.sort(key=lambda r: r['logged_at'])

        info        = batch_info_map.get(batch_id, {})
        status      = info.get('status', 'fruiting')
        species     = info.get('species') or ''
        in_chamber  = info.get('in_chamber', False)

        if info.get('incubation'):
            # B-031: as the alerts (B-023): an incubation chamber is checked on
            # temperature only (colonization in sealed bags is humidity-insensitive,
            # no colonizing CO2 range), against the colonizing range widened by
            # INCUBATION_TEMP_MARGIN_F, whatever the status label says.
            lo, hi = _batch_guardrails('colonizing', species, False, sp_rows)[0]
            param_ranges = {'temp_f': (lo - INCUBATION_TEMP_MARGIN_F,
                                       hi + INCUBATION_TEMP_MARGIN_F)}
        else:
            # B-030: min_hours (consecutive_hours_to_flag) no longer drives flags
            temp_range, hum_range, co2_range, _min_hours = _batch_guardrails(
                status, species, in_chamber, sp_rows
            )
            param_ranges = {'temp_f': temp_range, 'humidity_rh': hum_range}
            if co2_range:
                param_ranges['co2_ppm'] = co2_range

        # B-030: one sensor at a time; rows without a sensor_key are not flagged
        by_sensor: dict = {}
        for r in readings:
            key = r.get('sensor_key')
            if key in (None, ''):
                continue
            ts = _parse_ts(r['logged_at'])
            if ts is not None:
                by_sensor.setdefault(str(key), []).append((ts, r))

        for sensor_key in sorted(by_sensor):
            rows = by_sensor[sensor_key]
            for param, (lo, hi) in param_ranges.items():
                app_param = _PLAUSIBLE_PARAM[param]
                pts = [(ts, float(r[param])) for ts, r in rows
                       if r.get(param) is not None and _plausible(app_param, float(r[param]))]
                for span in _failed_spans(pts, lo, hi, ALERT_WINDOW_MIN):
                    hours = (span['end'] - span['start']).total_seconds() / 3600
                    flags.append({
                        'batch_id':       batch_id,
                        'parameter':      param,
                        'observed':       round(span['extreme'], 1),
                        'expected_range': f"{lo}–{hi}",
                        'duration_hours': round(hours, 1),
                        'sensor_key':     sensor_key,
                    })

    return summaries, flags


def _get_batch_notes(conn, batch_ids: list) -> dict:
    """Return up to 10 most recent notes per batch from the last 14 days."""
    if not batch_ids:
        return {}
    ph = ','.join('?' * len(batch_ids))
    rows = conn.execute(f"""
        SELECT batch_id, body, created_at
        FROM batch_notes
        WHERE batch_id IN ({ph})
          AND created_at >= datetime('now', '-14 days')
        ORDER BY batch_id, created_at DESC
    """, batch_ids).fetchall()
    result = {}
    for row in rows:
        bid = row['batch_id']
        entries = result.setdefault(bid, [])
        if len(entries) < 10:
            entries.append({'note': row['body'], 'at': row['created_at'][:16]})
    # Return in chronological order
    for bid in result:
        result[bid] = list(reversed(result[bid]))
    return result


def _get_contamination_summary(conn) -> list:
    rows = conn.execute("""
        SELECT id, label, species, spawn_lot, spawn_source,
               contamination_type, created_at
        FROM batches
        WHERE contamination_flag = 1
        ORDER BY created_at DESC
        LIMIT 20
    """).fetchall()
    return [dict(row) for row in rows]


def _get_historical_averages(conn) -> dict:
    rows = conn.execute("""
        SELECT species,
               COUNT(*) AS completed_batches,
               ROUND(AVG(CASE WHEN dry_weight_g > 0
                   THEN total_yield_g / dry_weight_g * 100 END), 1) AS avg_be_pct,
               ROUND(AVG(CASE WHEN colonization_end_date IS NOT NULL
                   THEN julianday(colonization_end_date) - julianday(inoculation_date)
                   END), 1) AS avg_colonization_days,
               ROUND(AVG(CASE WHEN block_end_date IS NOT NULL AND inoculation_date IS NOT NULL
                   THEN julianday(block_end_date) - julianday(inoculation_date)
                   END), 1) AS avg_total_cycle_days,
               ROUND(AVG(total_flushes), 1) AS avg_flushes
        FROM batches
        WHERE status = 'done'
        GROUP BY species
    """).fetchall()
    hist = {row['species']: dict(row) for row in rows}

    pin_rows = conn.execute("""
        SELECT b.species,
               ROUND(AVG(julianday(f.pinning_date) - julianday(b.inoculation_date)), 1)
                   AS avg_days_to_first_pin,
               ROUND(AVG(julianday(f.harvest_date) - julianday(f.pinning_date)), 1)
                   AS avg_days_to_harvest
        FROM batches b
        JOIN flushes f ON b.id = f.batch_id AND f.flush_number = 1
        WHERE f.pinning_date IS NOT NULL AND b.inoculation_date IS NOT NULL
          AND f.harvest_date IS NOT NULL
        GROUP BY b.species
    """).fetchall()
    for row in pin_rows:
        sp = row['species']
        d = dict(row)
        if sp in hist:
            hist[sp].update(d)
        else:
            hist[sp] = d

    return hist


def _current_phase(today: date) -> int:
    if today <= date(2026, 7, 31):
        return 1
    elif today <= date(2026, 10, 31):
        return 2
    elif today <= date(2027, 1, 31):
        return 3
    return 4


def _get_roadmap_status(conn) -> dict | None:
    """Collect roadmap snapshot for the briefing context. Returns None on any failure."""
    if not _ROADMAP_AVAILABLE:
        return None
    try:
        gate_results = _evaluate_gates(db_path=_mt.DB_PATH)
        today = date.today()

        rows = conn.execute(
            "SELECT id, phase, title, target_date, gate_type, gate_key, status "
            "FROM roadmap_milestones ORDER BY target_date, id"
        ).fetchall()

        upcoming, at_risk = [], []
        for r in rows:
            m = dict(r)
            # Resolve auto-gate display status
            if m['gate_type'] == 'auto' and m['gate_key']:
                gs = gate_results.get(m['gate_key'], {}).get('status', 'pending')
                try:
                    target = date.fromisoformat(m['target_date'])
                except Exception:
                    target = today
                if gs == 'complete':
                    m['display_status'] = 'complete'
                elif gs == 'on_track':
                    m['display_status'] = 'on_track' if target >= today else 'at_risk'
                else:
                    days_out = (target - today).days
                    m['display_status'] = 'at_risk' if days_out <= 30 else 'pending'
            else:
                m['display_status'] = m['status']

            if m['display_status'] not in ('complete',):
                upcoming.append({
                    'title': m['title'],
                    'target_date': m['target_date'],
                    'gate_type': m['gate_type'],
                    'display_status': m['display_status'],
                })
            if m['display_status'] in ('at_risk', 'missed'):
                at_risk.append({
                    'title': m['title'],
                    'target_date': m['target_date'],
                    'display_status': m['display_status'],
                })

        upcoming.sort(key=lambda x: x['target_date'])

        return {
            'current_phase': _current_phase(today),
            'upcoming_milestones': upcoming[:3],
            'at_risk': at_risk,
            'gate_summaries': {k: v.get('detail', '') for k, v in gate_results.items()},
        }
    except Exception as exc:
        logger.debug("Could not build roadmap_status for briefing: %s", exc)
        return None


def _get_slant_alerts(conn) -> list:
    """Active slants with viability expiring within 30 days or only 1 tube left."""
    today     = date.today()
    threshold = str(today + timedelta(days=30))
    rows = conn.execute("""
        SELECT id, label, species, strain, tubes_remaining, viability_date, storage_location
        FROM slants
        WHERE status = 'active'
          AND (
              (viability_date IS NOT NULL AND viability_date <= ?)
              OR tubes_remaining <= 1
          )
        ORDER BY viability_date ASC
    """, (threshold,)).fetchall()
    alerts = []
    for r in rows:
        reasons = []
        if r['viability_date'] and r['viability_date'] <= str(today):
            reasons.append('viability_date_past')
        elif r['viability_date'] and r['viability_date'] <= threshold:
            days_left = (date.fromisoformat(r['viability_date']) - today).days
            reasons.append(f'viability_expires_in_{days_left}d')
        if r['tubes_remaining'] <= 1:
            reasons.append(f'only_{r["tubes_remaining"]}_tube_remaining')
        alerts.append({
            'slant_id':        r['id'],
            'label':           r['label'],
            'species':         r['species'],
            'strain':          r['strain'],
            'tubes_remaining': r['tubes_remaining'],
            'viability_date':  r['viability_date'],
            'storage':         r['storage_location'],
            'alerts':          reasons,
        })
    return alerts


def _get_lc_jar_alerts(conn) -> list:
    """LC jars with no outcome after 14+ days (slow or forgotten)."""
    threshold = str(date.today() - timedelta(days=14))
    rows = conn.execute("""
        SELECT id, species, media_type, prepared_date, source_type, outcome
        FROM lc_jars
        WHERE (outcome IS NULL OR outcome = '')
          AND prepared_date IS NOT NULL
          AND prepared_date <= ?
        ORDER BY prepared_date ASC
    """, (threshold,)).fetchall()
    alerts = []
    for r in rows:
        days_waiting = _days_between(r['prepared_date'])
        alerts.append({
            'lc_jar_id':    r['id'],
            'species':      r['species'],
            'media_type':   r['media_type'],
            'prepared_date': r['prepared_date'],
            'days_waiting': days_waiting,
            'source_type':  r['source_type'],
        })
    return alerts


def _get_grain_jar_alerts(conn) -> list:
    """Grain jars that are fully colonized but not yet used in a substrate batch."""
    rows = conn.execute("""
        SELECT id, species, inoculation_date, full_colonization_date,
               used_in_substrate_batch_id, notes
        FROM grain_jars
        WHERE full_colonization_date IS NOT NULL
          AND (used_in_substrate_batch_id IS NULL)
          AND (outcome IS NULL OR outcome NOT IN ('contaminated','failed','discarded'))
        ORDER BY full_colonization_date ASC
    """).fetchall()
    alerts = []
    for r in rows:
        days_ready = _days_between(r['full_colonization_date'])
        alerts.append({
            'grain_jar_id':          r['id'],
            'species':               r['species'],
            'inoculation_date':      r['inoculation_date'],
            'full_colonization_date': r['full_colonization_date'],
            'days_since_ready':      days_ready,
        })
    return alerts


def get_snapshot(conn) -> dict:
    active_batches = _get_active_batches(conn)
    batch_ids = [b['id'] for b in active_batches]

    batch_info_map = {
        b['id']: {
            'chamber_id':        b.get('location_chamber_id'),  # B-010: env of where it is now
            'status':            b.get('status', 'fruiting'),
            'species':           b.get('species', ''),
            'sourced_block':     bool(b.get('sourced_block')),
            'in_chamber':        _in_fruiting_chamber(b.get('status')),  # B-010
            'incubation':        _mt.is_incubation(b),   # B-031: location is an incubation chamber
        }
        for b in active_batches
    }

    latest_flushes        = _get_latest_flush_per_batch(conn, batch_ids)
    all_flushes           = _get_all_flushes_per_batch(conn, batch_ids)
    recent_retired_flushes = _get_recent_retired_flushes(conn)
    env_summaries, env_flags = _get_env_summary(conn, batch_info_map)
    contamination   = _get_contamination_summary(conn)
    historical      = _get_historical_averages(conn)
    batch_notes     = _get_batch_notes(conn, batch_ids)
    cold_shocks     = _get_cold_shocks(conn, batch_ids)

    matched_keys = set()
    sp_rows = _species_db_rows(conn)   # B-017
    for b in active_batches:
        # B-016: shared matcher; B-017: species_db ranges before DEFAULT_TIMELINE
        hit = _species_ranges(b.get('species'), sp_rows)
        if hit is None:
            timeline, source = DEFAULT_TIMELINE, 'default'
        elif hit[0] == 'agent_config':
            timeline, source = hit[2], 'agent_config'
            matched_keys.add(hit[1])
        else:
            timeline, source = {**DEFAULT_TIMELINE, **hit[2]}, 'species_db'
        b['species_targets_source'] = source
        b['latest_flush']    = latest_flushes.get(b['id'])
        b['all_flushes']     = all_flushes.get(b['id'], [])
        b['env_24h']         = env_summaries.get(b['id'])
        b['species_targets'] = timeline
        b['recent_notes']    = batch_notes.get(b['id'], [])
        b['cold_shocks']     = cold_shocks.get(b['id'], [])
        b['use_historical']  = (
            historical.get(b['species'], {}).get('completed_batches', 0) >= MIN_HISTORY_BATCHES
        )

    roadmap_status  = _get_roadmap_status(conn)
    slant_alerts    = _get_slant_alerts(conn)
    lc_jar_alerts   = _get_lc_jar_alerts(conn)
    grain_jar_alerts = _get_grain_jar_alerts(conn)

    snapshot = {
        'snapshot_date':                str(date.today()),
        'active_batches':               active_batches,
        'recent_retired_flushes':       recent_retired_flushes,
        'env_flags':                    env_flags,
        'contamination_recent':         contamination,
        'reminders_today':              _reminders_due(),          # B-034
        'historical_averages':          historical,
        'upstream_pipeline': {
            'slant_alerts':    slant_alerts,
            'lc_jar_alerts':   lc_jar_alerts,
            'grain_jar_alerts': grain_jar_alerts,
        },
        'goals_and_thresholds': {
            'species_timelines':    {k: v for k, v in _SPECIES_TIMELINES_N.items()
                                     if k in matched_keys},
            'default_timeline':     DEFAULT_TIMELINE,
            # B-031: consecutive_hours_to_flag no longer drives flags; the rule is env_flag_rule
            'env_guardrails':       {phase: {k: v for k, v in g.items()
                                             if k != 'consecutive_hours_to_flag'}
                                     for phase, g in ENV_GUARDRAILS.items()},
            'env_flag_rule':        ENV_FLAG_RULE,
            'flush_degradation':    FLUSH_DEGRADATION,
            'min_history_batches':  MIN_HISTORY_BATCHES,
        },
    }
    if roadmap_status is not None:
        snapshot['roadmap_status'] = roadmap_status
    return snapshot


# ── Claude API ────────────────────────────────────────────────────────────────

def _get_api_key() -> str | None:
    key = os.environ.get('ANTHROPIC_API_KEY')
    if key:
        return key
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, 'Environment') as reg:
            value, _ = winreg.QueryValueEx(reg, 'ANTHROPIC_API_KEY')
            return value
    except Exception:
        return None


def call_claude(snapshot: dict) -> dict:
    if not _ANTHROPIC_AVAILABLE:
        raise RuntimeError("anthropic package not installed — run: pip install anthropic")
    api_key = _get_api_key()
    if not api_key:
        raise RuntimeError("ANTHROPIC_API_KEY environment variable not set")

    client = anthropic.Anthropic(api_key=api_key)
    message = client.messages.create(
        model="claude-sonnet-4-6",
        max_tokens=8192,
        system=SYSTEM_PROMPT,
        messages=[{"role": "user", "content": json.dumps(snapshot, default=str)}],
    )
    if _TRACKER_AVAILABLE:
        _log_anthropic(message, label="mushroom_agent")

    if message.stop_reason == 'max_tokens':
        raise RuntimeError(
            "Briefing response was truncated (max_tokens reached). "
            "The snapshot may be too large — consider reducing recent_env_logs history."
        )

    if not message.content:
        raise RuntimeError("Briefing response was empty (no content blocks returned).")

    raw = message.content[0].text.strip()
    if not raw:
        raise RuntimeError("Briefing response was empty (blank text content).")
    if raw.startswith("```"):
        lines = raw.split('\n')
        raw = '\n'.join(lines[1:-1] if lines[-1].strip() == '```' else lines[1:])

    # Literal newlines inside JSON string values are invalid — replace them with
    # a space. JSON structure uses {} [] , : as delimiters, not newlines, so this
    # is safe. Escaped \n sequences (two chars) are unaffected.
    raw = ' '.join(raw.splitlines())

    return json.loads(raw)


# ── Gemini API ───────────────────────────────────────────────────────────────

def _get_gemini_key() -> str | None:
    key = os.environ.get('GEMINI_API_KEY')
    if key:
        return key
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, 'Environment') as reg:
            value, _ = winreg.QueryValueEx(reg, 'GEMINI_API_KEY')
            return value
    except Exception:
        return None


def call_gemini(snapshot: dict) -> dict:
    if not _GEMINI_AVAILABLE:
        raise RuntimeError("google-genai not installed — run: pip install google-genai")
    api_key = _get_gemini_key()
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY environment variable not set")

    client = _genai.Client(api_key=api_key)
    response = client.models.generate_content(
        model=GEMINI_MODEL,
        contents=json.dumps(snapshot, default=str),
        config=_genai_types.GenerateContentConfig(
            system_instruction=SYSTEM_PROMPT,
            max_output_tokens=8192,
            response_mime_type="application/json",
            # Disable thinking — it burns ~8k tokens on internal reasoning,
            # leaving almost nothing for the JSON output (finish_reason MAX_TOKENS).
            thinking_config=_genai_types.ThinkingConfig(thinking_budget=0),
        ),
    )

    if _TRACKER_AVAILABLE:
        _log_gemini(response, model=GEMINI_MODEL, label="mushroom_agent")

    if response.candidates[0].finish_reason.name == 'MAX_TOKENS':
        raise RuntimeError(
            "Gemini response was truncated (MAX_TOKENS). "
            f"Usage: {response.usage_metadata}"
        )

    return json.loads(response.text)


# ── Persistence ───────────────────────────────────────────────────────────────

def save_briefing(conn, briefing_date: str, result: dict,
                  triggered_by: str = 'scheduler'):
    raw_json       = json.dumps(result)
    attention_count = len(result.get('attention_required', []))
    critical_count  = sum(
        1 for i in result.get('attention_required', [])
        if i.get('severity') == 'critical'
    )
    generated_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    conn.execute("DELETE FROM daily_briefings WHERE briefing_date = ?", (briefing_date,))
    conn.execute("""
        INSERT INTO daily_briefings
            (briefing_date, raw_json, attention_count, critical_count,
             triggered_by, generated_at)
        VALUES (?, ?, ?, ?, ?, ?)
    """, (briefing_date, raw_json, attention_count, critical_count,
          triggered_by, generated_at))
    conn.commit()


# ── Orchestrator ──────────────────────────────────────────────────────────────

def run_briefing(triggered_by: str = 'scheduler') -> dict:
    conn = _mt.get_db()
    try:
        snapshot = get_snapshot(conn)
        result   = call_claude(snapshot)
        result.setdefault('briefing_date', str(date.today()))
        # B-034: the file is the source; the stored briefing lists exactly its rows
        result['reminders'] = list(snapshot.get('reminders_today') or [])
        save_briefing(conn, result['briefing_date'], result, triggered_by)
        logger.info(
            "Briefing generated for %s — %d items (%d critical), triggered_by=%s",
            result['briefing_date'],
            len(result.get('attention_required', [])),
            sum(1 for i in result.get('attention_required', []) if i.get('severity') == 'critical'),
            triggered_by,
        )
        return result
    finally:
        conn.close()


# ── Scheduler ─────────────────────────────────────────────────────────────────

def _load_light_schedules(scheduler, app, conn):
    """Add/replace APScheduler cron jobs for all enabled light schedules."""
    rows = conn.execute("""
        SELECT s.device_id, s.on_time, s.off_time,
               d.sku, d.device_name
        FROM light_schedules s
        JOIN govee_devices d ON d.device_id = s.device_id
        WHERE s.enabled = 1 AND s.on_time IS NOT NULL AND s.off_time IS NOT NULL
    """).fetchall()

    for row in rows:
        did  = row['device_id']
        sku  = row['sku']
        name = row['device_name']

        def _make_job(device_id, device_sku, state):
            def _job():
                try:
                    from mushroom_app import _get_govee_key, _govee_control, get_db
                    api_key = _get_govee_key()
                    if api_key:
                        _govee_control(api_key, device_id, device_sku, 'powerSwitch', state)
                        with app.app_context():
                            conn2 = get_db()
                            from datetime import datetime as _dt
                            conn2.execute(
                                "UPDATE govee_devices SET power_state=?, power_state_at=? WHERE device_id=?",
                                (state, _dt.now().strftime('%Y-%m-%d %H:%M:%S'), device_id))
                            conn2.commit(); conn2.close()
                        logger.info("Light schedule: %s → %s", device_id, 'ON' if state else 'OFF')
                except Exception as exc:
                    logger.error("Light schedule job failed: %s", exc)
            return _job

        try:
            on_h,  on_m  = (int(x) for x in row['on_time'].split(':'))
            off_h, off_m = (int(x) for x in row['off_time'].split(':'))
            scheduler.add_job(_make_job(did, sku, 1), trigger='cron',
                              hour=on_h,  minute=on_m,
                              id=f'light_on_{did}',  replace_existing=True)
            scheduler.add_job(_make_job(did, sku, 0), trigger='cron',
                              hour=off_h, minute=off_m,
                              id=f'light_off_{did}', replace_existing=True)
            logger.info("Light schedule loaded: %s on=%s off=%s", name, row['on_time'], row['off_time'])
        except Exception as exc:
            logger.warning("Could not load schedule for %s: %s", did, exc)


def reload_light_schedules(conn):
    """Reload light schedule jobs into the running scheduler (called after schedule save)."""
    global _scheduler
    try:
        _scheduler = globals().get('_scheduler') or _find_scheduler()
        if _scheduler:
            import mushroom_app as _ma
            _load_light_schedules(_scheduler, _ma.app, conn)
    except Exception as exc:
        logger.warning("reload_light_schedules failed: %s", exc)


def _find_scheduler():
    try:
        import mushroom_app as _ma
        return getattr(_ma, '_scheduler', None)
    except Exception:
        return None


# B-018: one scheduler per process. Running "python mushroom_app.py" loads the app
# as __main__; the Govee job's "from mushroom_app import ..." used to load it a
# second time as mushroom_app, which re-ran init_scheduler and started a second
# BackgroundScheduler with its own govee_poll job (two identical rows per poll).
# This module is only ever imported once, so the guard lives here.
_scheduler = None
_scheduler_lock = threading.Lock()


def init_scheduler(app):
    global _scheduler
    with _scheduler_lock:
        if _scheduler is not None:
            logger.info("Scheduler already running; not starting a second one")
            return _scheduler
        _scheduler = _start_scheduler(app)
        return _scheduler


def _start_scheduler(app):
    try:
        from apscheduler.schedulers.background import BackgroundScheduler
        import atexit

        def _briefing_job():
            with app.app_context():
                try:
                    run_briefing(triggered_by='scheduler')
                except Exception as exc:
                    logger.error("Scheduled briefing failed: %s", exc)

        def _govee_job():
            try:
                from mushroom_app import govee_sync_all
                ins, skp, errs = govee_sync_all(app)
                if errs:
                    logger.warning("Govee sync errors: %s", "; ".join(errs))
                elif ins:
                    logger.info("Govee sync: %d inserted, %d skipped", ins, skp)
            except Exception as exc:
                logger.error("Govee poll failed: %s", exc)

        scheduler = BackgroundScheduler(daemon=True)
        scheduler.add_job(_briefing_job, trigger='cron', hour=6, minute=0,
                          id='daily_briefing', replace_existing=True,
                          misfire_grace_time=300)
        scheduler.add_job(_govee_job, trigger='interval', minutes=10,
                          id='govee_poll', replace_existing=True,
                          misfire_grace_time=60)
        scheduler.start()
        atexit.register(scheduler.shutdown)
        logger.info("Scheduler started — briefing at 06:00, Govee poll every 10 min")

        # Load light schedules from DB. B-027: mode=rw never creates the file;
        # a missing DB just means no schedules to load.
        try:
            import sqlite3 as _sq
            import mushroom_tracker as _mt
            _uri = f"file:{Path(_mt.DB_PATH).resolve().as_posix()}?mode=rw"
            _conn = _sq.connect(_uri, uri=True, timeout=10)
            _conn.row_factory = _sq.Row
            _load_light_schedules(scheduler, app, _conn)
            _conn.close()
        except Exception as _le:
            logger.warning("Could not load light schedules: %s", _le)

        return scheduler
    except ImportError:
        logger.warning(
            "apscheduler not installed — scheduled briefings disabled. "
            "Run: pip install apscheduler"
        )
        return None


# ── CLI entry point ───────────────────────────────────────────────────────────

if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO,
                        format='%(asctime)s %(levelname)s %(message)s')
    print("Running briefing...")
    result = run_briefing(triggered_by='manual')
    print(f"\nBriefing date: {result.get('briefing_date')}")
    print(f"Summary: {result.get('summary')}")
    print(f"Attention items: {len(result.get('attention_required', []))}")
    for item in result.get('attention_required', []):
        print(f"  [{item['severity'].upper()}] {item['batch_label']} — {item['issue']}")
