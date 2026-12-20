"""Species codes and the quick entry species picker (backlog B-011).

This module is the one code resolver for batch labels: quick entry's New
block, /api/next-label (the /batch/add label suggestion) and
mushroom_tracker.next_batch_label all go through code_for() / build(), so a
species gets the same code on every path. (The CLI "add" asks for a label as
free text and builds none.)

Picker groups:
  "Your species": BLOCK_CODES, in their order, with their confirmed codes.
  "All species":  every distinct species_db common_name, alphabetical,
                  without names a BLOCK_CODES species already covers.
Names are compared with species_targets.normalize (case-insensitive,
apostrophes removed, spaces collapsed). Of several species_db rows with the
same normalised name, the first by id is shown and stored, exactly as written
(the row resolve_targets uses). A name is covered by BLOCK_CODES when it
normalises to a BLOCK_CODES label or stored name. Near names are kept but
flagged: an "All species" name whose words include all words of a BLOCK_CODES
name, or the other way round, shows "like CODE".

Form values: a BLOCK_CODES code ("KO"), or "db:" + the code shown + ":" + the
exact species_db common_name ("db:PGH:Pink Ghost"). The server rebuilds the
picker; an unknown value is refused, and a known name whose code is no longer
the one shown is refused too (the page was stale), so nothing is saved under a
code Paul did not see. No free text is ever stored as a species.

Label prefixes in use ("PREFIX-..." with the part after the last "-"): from
batches.label (with batches.species) and slants.label (with slants.species).
Slant labels carry a leading "S-" marker ("S-BH-001"); scan_labels strips
it (case-insensitive, slants only) before taking the prefix, so S-BH-001
counts as BH exactly as BH-001 did. Batch labels are read as they are, so a
batch code that starts with S ("SNO-002") is never touched.
lc_jars, grain_jars and lc_lots have no label column; process_runs.label is
free text ("Straw - 2026-01-02") with no species, so neither counts.
Label numbering counts batches only: next = highest numeric suffix among batch
labels "CODE-NNN" (case-insensitive) + 1, zero-padded to 3.

Code rule (deterministic; BLOCK_CODES codes never change):
  1. Pinned: if existing batch or slant labels of this species use a prefix
     that no other species uses, that is not a BLOCK_CODES code and not the
     SPECIES_CODES code of another species, that prefix is the code (most
     labels first, then alphabetical). Once labelled, a species keeps its code.
  2. Words: digit-only words are dropped ("Shiitake 0557" -> "Shiitake").
     base = mushroom_tracker.species_code(remaining words) (SPECIES_CODES,
     else initials, max 4), reduced to A-Z0-9 (empty -> first 3 letters, else
     "SP").
  3. Candidates, tried in order until one is free:
     Name without digit-only words:
       a. base, unless it is a single character (one-word names);
       b. initials of the other words + the first 2, 3, then 4 letters of the
          last word, skipping any longer than MAX_CODE_LEN
          ("Birch Polypore" -> BPO, BPOL; "Agarikon" -> AG, AGA, AGAR);
       c. base + "2", base + "3", ... base + "99".
     Name with digit-only words (a strain): base + those digits
       ("Shiitake 0557" -> SHI0557) if at most MAX_STRAIN_CODE_LEN long, then
       base + "2", ... It never takes the plain base, which is the species'.
     A candidate is taken if it is a BLOCK_CODES code, a SPECIES_CODES code
     of a different species, already given to another species, or a label
     prefix used by a different species.
  4. species_db names are processed alphabetically by normalised name, so the
     earlier name gets the earlier free candidate. A species not in species_db
     or BLOCK_CODES (a custom species typed in /batch/add) is resolved after
     all of them with the same steps, so it never moves their codes.
  Before a species' first label its code is a preview: a new species_db row
  earlier in the alphabet with the same candidates could take it. Quick entry
  refuses the save if that happened since the page loaded.
"""
import re

from mushroom_tracker import SPECIES_CODES, species_code
from species_targets import normalize

# Confirmed block-code table: (code, label shown, species stored in batches).
# Stored names follow existing rows ("Lions Mane") or species_db names.
BLOCK_CODES = [
    ("LP",   "Lion's Pride",                    "Lion's Pride"),
    ("LPAW", "Lion's Paw",                      "Lion's Paw"),
    ("LM",   "Lion's Mane (bought, strain unknown)", "Lions Mane"),
    ("BO",   "Blue Oyster",                     "Blue Oyster"),
    ("PPO",  "Princess Pearl Oyster",           "Princess Pearl"),
    ("KO",   "King Oyster",                     "King Oyster"),
    ("REI",  "Reishi",                          "Reishi"),
    ("VP",   "Velvet Pioppino",                 "Velvet Pioppino"),
    ("SNO",  "Snow Oyster",                     "Snow Oyster"),
    ("GEN",  "Golden Enoki",                    "Golden Enoki"),
]

DB_PREFIX = "db:"
MAX_SUFFIX = 99
MAX_CODE_LEN = 5
MAX_STRAIN_CODE_LEN = 8


def _clean(code):
    return re.sub(r"[^A-Z0-9]", "", (code or "").upper())


def _split(name):
    """(words without digit-only words, digit-only words), from the normalised name."""
    words = normalize(name).split()
    return [w for w in words if not w.isdigit()], [w for w in words if w.isdigit()]


def base_code(name):
    """species_code() of the name without digit-only words, A-Z0-9, never empty."""
    alpha, _digits = _split(name)
    text = " ".join(alpha)
    code = _clean(species_code(text)) if text else ""
    if code and code != "XX":
        return code
    return _clean(text)[:3] or "SP"


def candidates(name):
    """Codes to try for a name, in order (rule step 3)."""
    base = base_code(name)
    alpha, digits = _split(name)
    out = []
    if digits:
        strain = base + "".join(digits)
        if len(strain) <= MAX_STRAIN_CODE_LEN:
            out.append(strain)
    else:
        if len(base) > 1:
            out.append(base)
        words = [w for w in (_clean(w) for w in alpha) if w]
        if words:
            head = "".join(w[0] for w in words[:-1])
            for k in (2, 3, 4):
                cand = head + words[-1][:k]
                if len(words[-1]) >= k and len(cand) <= MAX_CODE_LEN and cand not in out:
                    out.append(cand)
    out += [f"{base}{n}" for n in range(2, MAX_SUFFIX + 1) if f"{base}{n}" not in out]
    return out


def _label_rows(conn):
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    for table in ("batches", "slants"):
        if table in tables:
            for label, species in conn.execute(
                    f"SELECT label, species FROM {table} WHERE label LIKE '%-%'"):
                yield table, label, species


SLANT_MARKER = "S-"


def label_prefix(table, label):
    """(prefix, number part) of a label; a slant label drops a leading "S-" first."""
    label = label or ""
    if table == "slants" and label[:len(SLANT_MARKER)].upper() == SLANT_MARKER:
        label = label[len(SLANT_MARKER):]
    prefix, _, num = label.rpartition("-")
    return prefix, num


def scan_labels(conn):
    """({PREFIX: {normalised species: count}} over batches + slants,
    {PREFIX: highest numeric suffix} over batches only)."""
    users, max_seq = {}, {}
    for table, label, species in _label_rows(conn):
        prefix, num = label_prefix(table, label)
        prefix = prefix.upper()
        if not prefix:
            continue
        counts = users.setdefault(prefix, {})
        key = normalize(species)
        counts[key] = counts.get(key, 0) + 1
        if table == "batches" and num.isdigit():
            max_seq[prefix] = max(max_seq.get(prefix, 0), int(num))
    return users, max_seq


def next_label(conn, code):
    """Next batch label for a code, e.g. KO-006 (batches only)."""
    max_seq = 0
    for (label,) in conn.execute("SELECT label FROM batches WHERE label LIKE ?", (f"{code}-%",)):
        prefix, _, num = label.rpartition("-")
        if prefix.upper() == code and num.isdigit():
            max_seq = max(max_seq, int(num))
    return f"{code}-{max_seq + 1:03d}"


def distinct_db_species(names, block_codes=BLOCK_CODES):
    """[(normalised key, exact name)] alphabetical, first by id per key, minus BLOCK_CODES."""
    covered = {normalize(n) for _, label, stored in block_codes for n in (label, stored)}
    seen = {}
    for name in names:
        key = normalize(name)
        if key and key not in covered and key not in seen:
            seen[key] = name
    return sorted(seen.items(), key=lambda kv: (kv[0], kv[1]))


class _Allocator:
    """Hands out codes by the rule; remembers what is taken."""

    def __init__(self, block_codes, users):
        self.users = users
        self.taken = {code for code, _, _ in block_codes}
        self.reserved = {code: normalize(name) for name, code in SPECIES_CODES.items()}

    def used_by_other(self, prefix, key):
        if prefix in self.reserved and self.reserved[prefix] != key:
            return True
        return bool(set(self.users.get(prefix, {})) - {key})

    def free(self, prefix, key):
        return prefix not in self.taken and not self.used_by_other(prefix, key)

    def pinned(self, key):
        own = sorted((-who[key], p) for p, who in self.users.items()
                     if key in who and self.free(p, key))
        return own[0][1] if own else None

    def derive(self, key, name):
        for cand in candidates(name):
            if self.free(cand, key):
                return cand
        raise RuntimeError(f"No free code for {name!r}")

    def take(self, code):
        self.taken.add(code)
        return code


def assign_codes(species, block_codes, users):
    """Codes for [(key, name)] (alphabetical) by the rule in the module docstring.

    Returns ({key: code}, [(name, first candidate, code)] for each derived code
    that is not its first candidate).
    """
    alloc = _Allocator(block_codes, users)
    codes = {}
    for key, _name in species:                      # 1. pinned
        p = alloc.pinned(key)
        if p:
            codes[key] = alloc.take(p)
    collisions = []
    for key, name in species:                       # 2-4. derived
        if key in codes:
            continue
        codes[key] = alloc.take(alloc.derive(key, name))
        first = candidates(name)[0]
        if codes[key] != first:
            collisions.append((name, first, codes[key]))
    return codes, collisions


def _like(name, block_codes):
    """Code of a BLOCK_CODES species whose words all appear in name, or vice versa."""
    words = set(normalize(name).split())
    for code, label, stored in block_codes:
        for other in (label, stored):
            ow = set(normalize(re.sub(r"\(.*?\)", "", other)).split())
            if ow and words and (ow <= words or words <= ow):
                return code
    return None


class Picker:
    """yours / all: lists of dicts {value, code, name, species, next, like, filter}."""

    def __init__(self, yours, all_species, collisions, alloc):
        self.yours = yours
        self.all = all_species
        self.collisions = collisions
        self._alloc = alloc
        self._by_code = {c["value"]: c for c in yours}
        self._by_name = {c["name"]: c for c in all_species}

    def parse(self, raw):
        """(choice or None, code shown on the form) for a submitted value."""
        raw = raw or ""
        if raw.startswith(DB_PREFIX):
            shown, sep, name = raw[len(DB_PREFIX):].partition(":")
            if not sep:
                return None, None
            return self._by_name.get(name), shown
        code = raw.strip().upper()
        return self._by_code.get(code), code

    def choice(self, raw):
        """The choice for a value, only if the code shown is still current."""
        choice, shown = self.parse(raw)
        return choice if choice is not None and choice["code"] == shown else None

    def code_for(self, species):
        """Code for any species name (BLOCK_CODES, species_db or other)."""
        key = normalize(species)
        for c in self.yours:
            if key in (normalize(c["name"]), normalize(c["species"])):
                return c["code"]
        for c in self.all:
            if normalize(c["name"]) == key:
                return c["code"]
        return self._alloc.pinned(key) or self._alloc.derive(key, species or "")


def build(conn, block_codes=BLOCK_CODES):
    names = [r[0] for r in conn.execute(
        "SELECT common_name FROM species_db WHERE common_name IS NOT NULL ORDER BY id")]
    users, max_seq = scan_labels(conn)
    db_species = distinct_db_species(names, block_codes)
    codes, collisions = assign_codes(db_species, block_codes, users)
    alloc = _Allocator(block_codes, users)
    alloc.taken |= set(codes.values())

    def nxt(code):
        return f"{code}-{max_seq.get(code, 0) + 1:03d}"

    yours = [{"value": code, "code": code, "name": label, "species": stored, "next": nxt(code),
              "like": None, "source": "block_codes", "filter": normalize(f"{code} {label}")}
             for code, label, stored in block_codes]
    all_species = [{"value": f"{DB_PREFIX}{codes[key]}:{name}", "code": codes[key], "name": name,
                    "species": name, "next": nxt(codes[key]), "like": _like(name, block_codes),
                    "source": "species_db", "filter": normalize(f"{codes[key]} {name}")}
                   for key, name in db_species]
    return Picker(yours, all_species, collisions, alloc)


def code_for(conn, species):
    """The batch label code for a species name: the one resolver app-wide."""
    return build(conn).code_for(species)
