"""Failure-only environment window rule, shared by the alerts and the briefing.

B-029 put the rule in mushroom_app (alerts); B-030 makes the morning briefing
(mushroom_agent) use the same rule. Both import it from here so neither has to
import the other: this module has no Flask, no DB and no side effects on import.

The rule: a parameter is out of range only when a whole ALERT_WINDOW_MIN window
of one sensor's readings is out of range (low: the window's highest reading is
below lo; high: its lowest reading is above hi), and the window is full
(window_full). Normal closed-loop swings that touch the range every cycle never
count.
"""
from datetime import datetime, timedelta

ALERT_POLL_MIN = 10             # Govee poll interval (mushroom_agent _govee_job)
ALERT_WINDOW_MIN = 90           # range-check window
WINDOW_MIN_FILL = 0.7           # a window needs this share of its expected polls...
WINDOW_EDGE_SLACK_MIN = 5       # ...and its oldest reading within this of window - 1 poll
HUMIDITY_IMPOSSIBLE_LO = 0.0    # humidity at or below this is impossible (one reading)
HUMIDITY_IMPOSSIBLE_HI = 100.0  # humidity at or above this is impossible (once it lasts)
TEMP_PLAUSIBLE_LO_F = 20.0      # temperature outside this range is impossible
TEMP_PLAUSIBLE_HI_F = 120.0

# B-023 (Paul, 2026-12-20): an incubation chamber is checked on temperature
# only, against its blocks' colonizing range widened by this margin (70-75 F
# flags below 68 or above 77). Fruiting ranges get no margin. Shared by the
# alerts (mushroom_app) and the briefing (mushroom_agent, B-031).
INCUBATION_TEMP_MARGIN_F = 2.0


def plausible(param, value) -> bool:
    """False for a value the range and stuck checks must not judge.
    param is 'temp', 'humidity' or 'co2'. 100 % RH is left out too: a
    saturated sensor does not measure."""
    if param == 'humidity':
        return HUMIDITY_IMPOSSIBLE_LO < value < HUMIDITY_IMPOSSIBLE_HI
    if param == 'temp':
        return TEMP_PLAUSIBLE_LO_F <= value <= TEMP_PLAUSIBLE_HI_F
    return True


def window_full(points, now, minutes):
    """(full, detail): enough readings to cover the window (B-029).

    points are (datetime, value) inside the window ending at now. Needs
    WINDOW_MIN_FILL of the expected polls and an oldest reading at least
    (window - one poll - WINDOW_EDGE_SLACK_MIN) old: at a 10-min poll a 90-min
    window holds readings 0..80 min old."""
    need = -(-int(WINDOW_MIN_FILL * minutes * 10) // (ALERT_POLL_MIN * 10))   # ceil
    span_need = minutes - ALERT_POLL_MIN - WINDOW_EDGE_SLACK_MIN
    span = int((now - min(t for t, _ in points)).total_seconds() // 60) if points else 0
    full = len(points) >= need and span >= span_need
    return full, (f"{len(points)} readings over {span} min"
                  + ("" if full else f" (needs {need} over {span_need})"))


def failed_spans(points, lo, hi, minutes=ALERT_WINDOW_MIN):
    """Spans where a rolling window of one sensor's readings was entirely out of range.

    points: (datetime, value) for one sensor and parameter, sorted by time.
    Each reading closes a window (its time - minutes, its time]; a window fails
    when it is full and its max < lo ('low') or its min > hi ('high').
    Consecutive failed windows on the same side join into one span.
    Returns [{'side', 'start', 'end', 'extreme', 'readings'}]: start/end are the
    first and last reading times in the span's windows, extreme the lowest
    (low) or highest (high) value seen in them."""
    spans = []
    cur = None          # open span
    i = 0
    width = timedelta(minutes=minutes)
    for j, (t_end, _) in enumerate(points):
        while points[i][0] <= t_end - width:
            i += 1
        win = points[i:j + 1]
        side = None
        if window_full(win, t_end, minutes)[0]:
            vals = [v for _, v in win]
            if max(vals) < lo:
                side = 'low'
            elif min(vals) > hi:
                side = 'high'
        if side is not None and cur is not None and cur['side'] == side:
            cur['last_j'] = j
            continue
        if cur is not None:
            spans.append(cur)
            cur = None
        if side is not None:
            cur = {'side': side, 'first_i': i, 'last_j': j}
    if cur is not None:
        spans.append(cur)

    out = []
    for s in spans:
        pts = points[s['first_i']:s['last_j'] + 1]
        vals = [v for _, v in pts]
        out.append({
            'side':     s['side'],
            'start':    pts[0][0],
            'end':      pts[-1][0],
            'extreme':  min(vals) if s['side'] == 'low' else max(vals),
            'readings': len(pts),
        })
    return out


def parse_ts(value):
    """environment_logs.logged_at (local naive 'YYYY-MM-DD HH:MM:SS') -> datetime or None."""
    try:
        return datetime.strptime(str(value)[:19], '%Y-%m-%d %H:%M:%S')
    except (TypeError, ValueError):
        return None
