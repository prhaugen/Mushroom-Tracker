"""
Mushroom Agent configuration — species timelines, environmental guardrails,
flush degradation thresholds.

All temporal values in days. Temperatures in Fahrenheit. Humidity in % RH.
"""
from env_window import ALERT_WINDOW_MIN, INCUBATION_TEMP_MARGIN_F   # B-031: DB-free

SPECIES_TIMELINES = {
    "blue oyster": {
        "colonization_days": (14, 18),
        "days_to_pin":       (3, 5),
        "days_to_harvest":   (4, 6),
        "target_be_pct":     (80, 110),
        "colonization_temp_f":  (70, 77),
        "fruiting_temp_f":      (55, 70),
        "fruiting_humidity_rh": (85, 95),
        "fruiting_co2_ppm":     (400, 800),
    },
    "pearl oyster": {
        "colonization_days": (14, 18),
        "days_to_pin":       (3, 5),
        "days_to_harvest":   (4, 6),
        "target_be_pct":     (70, 140),
        "colonization_temp_f":  (70, 77),
        "fruiting_temp_f":      (65, 75),
        "fruiting_humidity_rh": (85, 95),
        "fruiting_co2_ppm":     (400, 800),
    },
    "pink oyster": {
        "colonization_days": (10, 14),
        "days_to_pin":       (2, 4),
        "days_to_harvest":   (3, 5),
        "target_be_pct":     (60, 120),
        "colonization_temp_f":  (75, 85),
        "fruiting_temp_f":      (75, 85),
        "fruiting_humidity_rh": (85, 95),
        "fruiting_co2_ppm":     (400, 800),
    },
    "golden oyster": {
        "colonization_days": (10, 16),
        "days_to_pin":       (3, 5),
        "days_to_harvest":   (3, 5),
        "target_be_pct":     (50, 100),
        "colonization_temp_f":  (72, 80),
        "fruiting_temp_f":      (65, 75),
        "fruiting_humidity_rh": (85, 95),
        "fruiting_co2_ppm":     (400, 800),
    },
    "lions mane": {
        "colonization_days": (18, 24),
        "days_to_pin":       (5, 7),
        "days_to_harvest":   (5, 7),
        "target_be_pct":     (60, 80),
        # B-013 (estimated, mycologist 2026-12-19, moderate-low confidence): grower
        # guides plus one peer-reviewed study put pinning cooler; quality problems
        # reported above ~75 F. Was 65-75 for both.
        "colonization_temp_f":  (68, 76),
        "fruiting_temp_f":      (60, 72),
        "fruiting_humidity_rh": (85, 95),
        "fruiting_co2_ppm":     (400, 1500),
    },
    "shiitake": {
        "colonization_days": (30, 45),
        "days_to_pin":       (7, 10),
        "days_to_harvest":   (5, 8),
        "target_be_pct":     (50, 70),
        "colonization_temp_f":  (65, 75),
        "fruiting_temp_f":      (55, 75),
        "fruiting_humidity_rh": (80, 90),
        "fruiting_co2_ppm":     (400, 1000),
    },
    "king oyster": {
        "colonization_days": (20, 28),
        "days_to_pin":       (5, 8),
        "days_to_harvest":   (6, 9),
        "target_be_pct":     (70, 90),
        "colonization_temp_f":  (65, 75),
        "fruiting_temp_f":      (55, 65),
        "fruiting_humidity_rh": (85, 95),
        "fruiting_co2_ppm":     (400, 1500),
    },
    "chestnut": {
        "colonization_days": (18, 25),
        "days_to_pin":       (5, 8),
        "days_to_harvest":   (5, 7),
        "target_be_pct":     (50, 100),
        "colonization_temp_f":  (65, 75),
        "fruiting_temp_f":      (55, 65),
        "fruiting_humidity_rh": (85, 95),
        "fruiting_co2_ppm":     (400, 800),
    },
    "reishi": {
        "colonization_days": (25, 40),
        "days_to_pin":       (10, 20),
        "days_to_harvest":   (20, 40),
        "target_be_pct":     (10, 40),
        "colonization_temp_f":  (75, 85),
        "fruiting_temp_f":      (75, 85),
        "fruiting_humidity_rh": (85, 95),
        "fruiting_co2_ppm":     (400, 1500),
    },
    "maitake": {
        "colonization_days": (30, 50),
        "days_to_pin":       (10, 20),
        "days_to_harvest":   (7, 14),
        "target_be_pct":     (30, 70),
        "colonization_temp_f":  (65, 72),
        "fruiting_temp_f":      (55, 65),
        "fruiting_humidity_rh": (85, 95),
        "fruiting_co2_ppm":     (400, 800),
    },
    "nameko": {
        "colonization_days": (20, 30),
        "days_to_pin":       (7, 12),
        "days_to_harvest":   (5, 8),
        "target_be_pct":     (40, 80),
        "colonization_temp_f":  (65, 72),
        "fruiting_temp_f":      (55, 65),
        "fruiting_humidity_rh": (85, 95),
        "fruiting_co2_ppm":     (400, 1000),
    },
    "pioppino": {
        "colonization_days": (20, 35),
        "days_to_pin":       (7, 14),
        "days_to_harvest":   (5, 10),
        "target_be_pct":     (30, 70),
        "colonization_temp_f":  (68, 77),  # 2026-12-22: was 65-75; A. aegerita mycelial optimum ~25 C / 77 F (Zervakis et al. 2001), applied to blocks = estimated
        "fruiting_temp_f":      (55, 65),
        "fruiting_humidity_rh": (85, 95),
        "fruiting_co2_ppm":     (400, 800),
    },
    "elm oyster": {
        "colonization_days": (18, 25),
        "days_to_pin":       (5, 8),
        "days_to_harvest":   (5, 8),
        "target_be_pct":     (40, 80),
        "colonization_temp_f":  (65, 75),
        "fruiting_temp_f":      (60, 72),
        "fruiting_humidity_rh": (85, 95),
        "fruiting_co2_ppm":     (400, 800),
    },
    "white oyster": {
        "colonization_days": (14, 18),
        "days_to_pin":       (3, 5),
        "days_to_harvest":   (4, 6),
        "target_be_pct":     (70, 140),
        "colonization_temp_f":  (70, 77),
        "fruiting_temp_f":      (65, 75),
        "fruiting_humidity_rh": (85, 95),
        "fruiting_co2_ppm":     (400, 800),
    },
    "snow oyster": {
        "colonization_days": (14, 18),
        "days_to_pin":       (3, 5),
        "days_to_harvest":   (4, 6),
        "target_be_pct":     (70, 140),
        "colonization_temp_f":  (70, 77),
        "fruiting_temp_f":      (65, 75),
        "fruiting_humidity_rh": (85, 95),
        "fruiting_co2_ppm":     (400, 800),
    },
    "black oyster": {
        "colonization_days": (14, 18),
        "days_to_pin":       (3, 6),
        "days_to_harvest":   (4, 7),
        "target_be_pct":     (70, 130),
        "colonization_temp_f":  (70, 77),
        "fruiting_temp_f":      (50, 65),
        "fruiting_humidity_rh": (85, 95),
        "fruiting_co2_ppm":     (400, 800),
    },
    "enoki": {
        "colonization_days": (18, 25),
        "days_to_pin":       (7, 12),
        "days_to_harvest":   (7, 14),
        "target_be_pct":     (30, 70),
        "colonization_temp_f":  (65, 75),
        "fruiting_temp_f":      (45, 55),
        "fruiting_humidity_rh": (85, 95),
        "fruiting_co2_ppm":     (400, 2000),
    },
    "golden enoki": {
        "colonization_days": (18, 25),
        "days_to_pin":       (7, 12),
        "days_to_harvest":   (7, 14),
        "target_be_pct":     (30, 70),
        "colonization_temp_f":  (65, 75),
        "fruiting_temp_f":      (50, 65),
        "fruiting_humidity_rh": (85, 95),
        "fruiting_co2_ppm":     (400, 2000),
    },
    "cordyceps": {
        "colonization_days": (14, 21),
        "days_to_pin":       (21, 35),
        "days_to_harvest":   (14, 21),
        "target_be_pct":     (10, 30),
        "colonization_temp_f":  (65, 75),
        "fruiting_temp_f":      (65, 75),
        "fruiting_humidity_rh": (80, 90),
        "fruiting_co2_ppm":     (400, 800),
    },
    "turkey tail": {
        "colonization_days": (21, 35),
        "days_to_pin":       (14, 28),
        "days_to_harvest":   (14, 30),
        "target_be_pct":     (5, 20),
        "colonization_temp_f":  (65, 80),
        "fruiting_temp_f":      (60, 80),
        "fruiting_humidity_rh": (70, 90),
        "fruiting_co2_ppm":     (400, 1000),
    },
    "wine cap": {
        "colonization_days": (21, 45),
        "days_to_pin":       (7, 21),
        "days_to_harvest":   (5, 10),
        "target_be_pct":     (30, 80),
        "colonization_temp_f":  (55, 75),
        "fruiting_temp_f":      (50, 75),
        "fruiting_humidity_rh": (80, 90),
        "fruiting_co2_ppm":     (400, 800),
    },
    "bunashimeji": {
        "colonization_days": (45, 90),
        "days_to_pin":       (7, 14),
        "days_to_harvest":   (7, 14),
        "target_be_pct":     (30, 60),
        "colonization_temp_f":  (65, 75),
        "fruiting_temp_f":      (55, 65),
        "fruiting_humidity_rh": (85, 95),
        "fruiting_co2_ppm":     (400, 1000),
    },
}

# Lion's Paw: Hericium erinaceus, vendor lists it as heat tolerant (fruiting 65-90 F,
# exact, The Mycelium Emporium product page, read 2026-12-19). Lion's Mane's days, BE,
# RH, CO2 and colonization temp, with its own fruiting range 65-80 F (Paul's species_db).
SPECIES_TIMELINES["lions paw"] = {**SPECIES_TIMELINES["lions mane"], "fruiting_temp_f": (65, 80)}

# Other names for a SPECIES_TIMELINES entry: alias -> timeline key. species_targets
# adds them to the shared timeline index (timeline_index()), so every caller of
# match_name resolves them the same way. Lion's Pride and Lion's Beard are
# H. erinaceus strains (exact, The Mycelium Emporium product pages, read 2026-12-19).
SPECIES_ALIASES = {
    "lions pride": "lions mane",
    "lions beard": "lions mane",
}

DEFAULT_TIMELINE = {
    "colonization_days": (14, 21),
    "days_to_pin":       (3, 7),
    "days_to_harvest":   (4, 8),
    "target_be_pct":     (50, 100),
    "colonization_temp_f":  (65, 77),
    "fruiting_temp_f":      (65, 75),
    "fruiting_humidity_rh": (85, 95),
    "fruiting_co2_ppm":     (400, 800),
}

# How env flags are raised (B-030, B-031); sent to the model with the guardrails.
# consecutive_hours_to_flag below no longer drives any flag: _batch_guardrails
# still returns it, so it stays here, but it is left out of the model's copy.
ENV_FLAG_RULE = (
    f"A flag means one sensor's full {ALERT_WINDOW_MIN}-minute window of readings was entirely "
    "out of range (all below the low end or all above the high end); "
    "duration_hours is how long that lasted. Normal control swings that come "
    "back into range are not flagged. A block in an incubation chamber is "
    f"checked on temperature only, against its colonizing range widened by "
    f"{INCUBATION_TEMP_MARGIN_F:g} F; "
    "humidity and CO2 there are not flagged."
)

ENV_GUARDRAILS = {
    "colonizing": {
        "temp_f":       (65, 77),
        "humidity_rh":  (70, 90),
        "consecutive_hours_to_flag": 2,
    },
    "colonized": {
        "temp_f":       (65, 77),
        "humidity_rh":  (70, 90),
        "consecutive_hours_to_flag": 2,
    },
    "pinning": {
        "temp_f":       (65, 72),
        "humidity_rh":  (90, 95),
        "co2_ppm":      (400, 1200),
        "consecutive_hours_to_flag": 2,
    },
    "fruiting": {
        "temp_f":       (65, 72),
        "humidity_rh":  (90, 95),
        "co2_ppm":      (400, 1200),
        "consecutive_hours_to_flag": 2,
    },
    "resting": {
        "temp_f":       (60, 75),
        "humidity_rh":  (80, 92),
        "consecutive_hours_to_flag": 2,
    },
}

FLUSH_DEGRADATION = {
    "normal_max_drop_pct":  50,
    "warning_max_drop_pct": 65,
}

# Minimum completed batches per species before using grower's own historical
# averages instead of species targets
MIN_HISTORY_BATCHES = 5
