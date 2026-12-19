"""Species- and stage-specific environment targets for new blocks (B-008).

resolve_targets() is pure: it takes the species name, the chosen chamber row
and (optionally) species_db rows, and returns the targets plus where they came
from. It never touches a database itself.

Names are compared normalised on both sides: case-insensitive, apostrophes
(' and the curly one) removed, runs of spaces collapsed. "Lion's Mane" -> "lions mane".
normalize() and match_name() are the one species-name matcher for the app (B-012):
mushroom_app's _lookup_timeline / _lookup_species_defaults use them too.

Species lookup order (first hit wins):
  1. agent_config.SPECIES_TIMELINES, exact name
  2. species_db common_name, exact name
  3. SPECIES_TIMELINES, word-match (longest run of consecutive words)
  4. species_db, word-match
A species_db row counts for fruiting only if it has all four fruiting values
(temp lo/hi, humidity lo/hi), and for colonizing only if it has both
colonization temps. With several rows of one name, the first by id wins.

Fruiting targets (batches.target_temp_f / target_humidity_rh):
  species midpoints when a species matches and its temp range is at most
  MAX_RANGE_F wide; else the chamber's targets; else 72 F / 90 % RH.
  targets_source records which: 'species', 'chamber' or 'default'.
  Wide-range rule: if the species' fruiting temp range is wider than
  MAX_RANGE_F, temperature AND humidity both fall back to chamber / default
  (one source per block keeps targets_source honest), and
  species_range_too_wide is True.

Colonizing target (batches.colonization_target_temp_f): midpoint of the
matched colonization range (same lookup order), or None. A range wider than
MAX_RANGE_F gives None and colonization_range_too_wide True. No colonizing
humidity: colonization is humidity-insensitive. colonization_source
('agent_config' / 'species_db') is kept only in the entry log values_json;
there is no column for it.

species_match_type is 'exact' or 'word' (partial match on a run of words);
quick entry names the matched entry in its confirmation for 'word' matches.

targets_source values: 'species', 'chamber', 'default' (quick-entry move and
the CLI add), 'manual' (typed on /batch/add, and the edit form when the targets
change), NULL (no target yet). B-014: /batch/add with both targets blank uses
'species' / 'chamber' and turns 'default' into NULL (no silent 72 / 90).

Schema 4 adds batches.colonization_target_temp_f REAL and
batches.targets_source TEXT (both nullable; existing rows stay NULL).

Undo (back to schema 3): stop the app; apply a change set, still on this code,
that upserts _meta {key: schema_version, value: "3"}; git revert the B-008
commit; restart. The two columns stay (additive, old code ignores them);
dropping them is a manual DDL step outside apply_changeset
(ALTER TABLE batches DROP COLUMN ..., SQLite 3.35+).
"""
from agent_config import SPECIES_TIMELINES

DEFAULT_TEMP_F = 72.0
DEFAULT_HUMIDITY_RH = 90.0
MAX_RANGE_F = 20          # wider fruiting / colonizing temp ranges are not used

SPECIES_DB_COLUMNS = ("common_name", "fruiting_temp_lo_f", "fruiting_temp_hi_f",
                      "humidity_lo_rh", "humidity_hi_rh",
                      "colonization_temp_lo_f", "colonization_temp_hi_f")


def normalize(name):
    """Lower case, no apostrophes, single spaces."""
    if not name:
        return ""
    return " ".join(str(name).lower().replace("'", "").replace("\u2019", "").split())


def _val(row, key):
    try:
        return row[key]
    except (KeyError, IndexError):
        return None


def _midpoint(lo, hi):
    return round((float(lo) + float(hi)) / 2, 1)


def _word_runs(key):
    """Consecutive word runs shorter than the full name, longest first, left to right."""
    words = key.split()
    for length in range(len(words) - 1, 0, -1):
        for start in range(len(words) - length + 1):
            yield " ".join(words[start:start + length])


def match_name(name, *indexes):
    """The one species-name matcher (B-012), shared by resolve_targets and mushroom_app.

    indexes are mappings keyed by normalised names (use normalized_keys()). The name is
    normalised, then: exact hit in each index in turn, then word-match (longest run of
    consecutive words first, left to right) in each index in turn. Returns
    (index position, matched key, value, 'exact' | 'word'), or None.
    """
    key = normalize(name)
    if not key:
        return None
    for pos, index in enumerate(indexes):
        if key in index:
            return pos, key, index[key], "exact"
    for pos, index in enumerate(indexes):
        for run in _word_runs(key):
            if run in index:
                return pos, run, index[run], "word"
    return None


def normalized_keys(mapping):
    """A copy of mapping keyed by normalize(key); the first key wins on a clash."""
    out = {}
    for k, v in mapping.items():
        out.setdefault(normalize(k), v)
    return out


_SOURCES = ("agent_config", "species_db")


def _lookup(species, tl_index, db_index):
    """(source, matched name, value, 'exact' | 'word') by the four-step order, or None."""
    hit = match_name(species, tl_index, db_index)
    if hit is None:
        return None
    pos, name, value, match_type = hit
    return _SOURCES[pos], name, value, match_type


def _db_index(rows, cols):
    index = {}
    for row in rows or ():
        name = normalize(_val(row, "common_name"))
        values = tuple(_val(row, c) for c in cols)
        if name and name not in index and all(v is not None for v in values):
            index[name] = values
    return index


def _fruiting_indexes(species_db_rows):
    tl = {normalize(k): (*v["fruiting_temp_f"], *v["fruiting_humidity_rh"])
          for k, v in SPECIES_TIMELINES.items()
          if v.get("fruiting_temp_f") and v.get("fruiting_humidity_rh")}
    db = _db_index(species_db_rows, ("fruiting_temp_lo_f", "fruiting_temp_hi_f",
                                     "humidity_lo_rh", "humidity_hi_rh"))
    return tl, db


def _colonization_indexes(species_db_rows):
    tl = {normalize(k): tuple(v["colonization_temp_f"])
          for k, v in SPECIES_TIMELINES.items() if v.get("colonization_temp_f")}
    db = _db_index(species_db_rows, ("colonization_temp_lo_f", "colonization_temp_hi_f"))
    return tl, db


def _too_wide(lo, hi):
    return float(hi) - float(lo) > MAX_RANGE_F


def resolve_targets(species, chamber_row=None, species_db_rows=()):
    """Return {target_temp_f, target_humidity_rh, targets_source, species_match,
    species_match_from, species_match_type, species_range_too_wide, colonization_target_temp_f,
    colonization_source, colonization_range_too_wide}."""
    out = {"species_match": None, "species_match_from": None, "species_match_type": None,
           "species_range_too_wide": False}
    hit = _lookup(species, *_fruiting_indexes(species_db_rows))
    use_species = False
    if hit:
        source, name, (t_lo, t_hi, h_lo, h_hi), match_type = hit
        out.update(species_match=name, species_match_from=source, species_match_type=match_type)
        if _too_wide(t_lo, t_hi):
            out["species_range_too_wide"] = True
        else:
            use_species = True
            out.update(target_temp_f=_midpoint(t_lo, t_hi),
                       target_humidity_rh=_midpoint(h_lo, h_hi), targets_source="species")
    if not use_species:
        if (chamber_row is not None and _val(chamber_row, "target_temp_f") is not None
                and _val(chamber_row, "target_humidity_rh") is not None):
            out.update(target_temp_f=float(chamber_row["target_temp_f"]),
                       target_humidity_rh=float(chamber_row["target_humidity_rh"]),
                       targets_source="chamber")
        else:
            out.update(target_temp_f=DEFAULT_TEMP_F, target_humidity_rh=DEFAULT_HUMIDITY_RH,
                       targets_source="default")

    out.update(colonization_target_temp_f=None, colonization_source=None,
               colonization_range_too_wide=False)
    col = _lookup(species, *_colonization_indexes(species_db_rows))
    if col:
        source, _, (lo, hi), _ = col
        if _too_wide(lo, hi):
            out["colonization_range_too_wide"] = True
        else:
            out.update(colonization_target_temp_f=_midpoint(lo, hi), colonization_source=source)
    return out
