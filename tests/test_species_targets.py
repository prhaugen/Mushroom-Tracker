"""Tests for B-008 species/stage targets on temp DBs.

The species_db fixtures are the corrected public ranges from change set
A-0028 (growing ranges only, no business data); everything else is made up.
"""
import html as html_mod
import json
import sqlite3
import unittest
from unittest import mock

from tests.helpers import init_temp_db, query
from tests.test_quick_entry import QuickEntryBase

import mushroom_tracker
import species_targets
from species_targets import normalize, resolve_targets

CHAMBER = {"target_temp_f": 68.0, "target_humidity_rh": 88.0}
CHAMBER_NULL = {"target_temp_f": None, "target_humidity_rh": None}


def sp_row(name, fruit=(None, None), rh=(None, None), col=(None, None)):
    return {"common_name": name, "fruiting_temp_lo_f": fruit[0], "fruiting_temp_hi_f": fruit[1],
            "humidity_lo_rh": rh[0], "humidity_hi_rh": rh[1],
            "colonization_temp_lo_f": col[0], "colonization_temp_hi_f": col[1]}


# species_db rows after A-0028 (names as stored in species_db).
A0028 = [
    sp_row("Lion's Mane",    (60, 75), (85, 95), (65, 75)),
    sp_row("Lion's Paw",     (65, 80), (85, 95), (70, 75)),
    sp_row("Lion's Pride",   (60, 75), (85, 95), (70, 75)),
    sp_row("Princess Pearl", (60, 80), (85, 95), (70, 75)),
]


def key(t):
    return (t["target_temp_f"], t["target_humidity_rh"], t["targets_source"],
            t["colonization_target_temp_f"])


class TestNormalize(unittest.TestCase):
    def test_case_apostrophes_spaces(self):
        self.assertEqual(normalize("Lion's  Mane "), "lions mane")
        self.assertEqual(normalize("LION\u2019S PRIDE"), "lions pride")
        self.assertEqual(normalize(None), "")


class TestResolveTargets(unittest.TestCase):
    def test_timeline_exact(self):
        t = resolve_targets("King Oyster", CHAMBER, A0028)
        self.assertEqual(key(t), (60.0, 90.0, "species", 70.0))
        self.assertEqual((t["species_match"], t["species_match_from"]), ("king oyster", "agent_config"))
        self.assertEqual(t["colonization_source"], "agent_config")

    def test_apostrophe_hits_timeline_before_species_db(self):
        # "Lion's Mane" -> 'lions mane' in SPECIES_TIMELINES (60-72 since B-013), before species_db (60-75).
        t = resolve_targets("Lion's Mane", CHAMBER, A0028)
        self.assertEqual(key(t), (66.0, 90.0, "species", 72.0))
        self.assertEqual(t["species_match_from"], "agent_config")

    def test_species_db_exact_for_fruiting_and_colonizing(self):
        # Lion's Pride / Lion's Paw are SPECIES_TIMELINES aliases / entries since B-013.
        for name, expected in (("Princess Pearl", (70.0, 90.0, "species", 72.5)),
                               ("princess  PEARL", (70.0, 90.0, "species", 72.5))):
            t = resolve_targets(name, CHAMBER, A0028)
            self.assertEqual(key(t), expected, name)
            self.assertEqual(t["species_match_from"], "species_db", name)
            self.assertEqual(t["colonization_source"], "species_db", name)
            self.assertFalse(t["species_range_too_wide"], name)   # 60-80 is exactly 20: allowed

    def test_order_db_exact_beats_timeline_word_match(self):
        # "Princess Pearl Oyster": no exact hit anywhere, so timeline word-match 'pearl oyster'.
        t = resolve_targets("Princess Pearl Oyster", None, A0028)
        self.assertEqual((t["species_match"], t["species_match_from"]), ("pearl oyster", "agent_config"))
        # An exact species_db row beats the timeline word-match.
        rows = A0028 + [sp_row("Princess Pearl Oyster", (62, 66), (80, 90), (70, 74))]
        t = resolve_targets("Princess Pearl Oyster", None, rows)
        self.assertEqual(key(t), (64.0, 85.0, "species", 72.0))
        self.assertEqual(t["species_match_from"], "species_db")

    def test_timeline_word_match_beats_species_db_word_match(self):
        rows = [sp_row("Pioppino", (40, 44), (70, 80), (50, 52))]
        t = resolve_targets("Velvet Pioppino", None, rows)
        self.assertEqual((t["species_match"], t["species_match_from"]), ("pioppino", "agent_config"))
        self.assertEqual(t["target_temp_f"], 60.0)
        t = resolve_targets("Giant Test Cap", None, [sp_row("Test Cap", (60, 64), (80, 90), (70, 76))])
        self.assertEqual(key(t), (62.0, 85.0, "species", 73.0))
        self.assertEqual((t["species_match"], t["species_match_from"]), ("test cap", "species_db"))

    def test_incomplete_species_db_rows_are_skipped(self):
        rows = [sp_row("Test Cap", (60, 64)),                       # no humidity
                sp_row("Test Cap", (61, 65), (80, 90)),
                sp_row("Test Cap", (50, 52), (70, 72))]             # later duplicate ignored
        t = resolve_targets("Test Cap", CHAMBER, rows)
        self.assertEqual(key(t), (63.0, 85.0, "species", None))
        self.assertIsNone(t["colonization_source"])

    def test_chamber_fallback(self):
        t = resolve_targets("Made-up Shroom", CHAMBER, A0028)
        self.assertEqual(key(t), (68.0, 88.0, "chamber", None))
        self.assertIsNone(t["species_match"])

    def test_default_when_no_species_and_no_chamber_targets(self):
        for chamber in (None, CHAMBER_NULL, {"target_temp_f": 70.0, "target_humidity_rh": None}):
            self.assertEqual(key(resolve_targets("Made-up Shroom", chamber)), (72.0, 90.0, "default", None))
        self.assertEqual(resolve_targets(None, None)["targets_source"], "default")
        self.assertEqual(resolve_targets("", CHAMBER)["targets_source"], "chamber")

    def test_wide_fruiting_range_falls_back(self):
        # 'wine cap' in SPECIES_TIMELINES is 50-75 F (25 F wide).
        t = resolve_targets("Wine Cap", CHAMBER)
        self.assertEqual(t["targets_source"], "chamber")
        self.assertEqual((t["target_temp_f"], t["target_humidity_rh"]), (68.0, 88.0))
        self.assertTrue(t["species_range_too_wide"])
        self.assertEqual(t["species_match"], "wine cap")
        t = resolve_targets("Test Cap", None, [sp_row("Test Cap", (55, 76), (80, 90), (60, 70))])
        self.assertEqual(key(t), (72.0, 90.0, "default", 65.0))   # colonizing still used
        self.assertTrue(t["species_range_too_wide"])

    def test_wide_colonizing_range_gives_none(self):
        t = resolve_targets("Test Cap", None, [sp_row("Test Cap", (60, 64), (80, 90), (55, 77))])
        self.assertEqual(key(t), (62.0, 85.0, "species", None))
        self.assertTrue(t["colonization_range_too_wide"])
        self.assertFalse(t["species_range_too_wide"])
        t = resolve_targets("Test Cap", None, [sp_row("Test Cap", (60, 64), (80, 90), (55, 75))])
        self.assertEqual(t["colonization_target_temp_f"], 65.0)   # exactly 20: allowed

    def test_pioppino_colonization_68_77_is_used(self):
        # A-0060: built-in pioppino colonizing range is 68-77 F (9 F wide, under MAX_RANGE_F).
        from agent_config import SPECIES_TIMELINES
        self.assertEqual(SPECIES_TIMELINES["pioppino"]["colonization_temp_f"], (68, 77))
        self.assertEqual(SPECIES_TIMELINES["pioppino"]["fruiting_temp_f"], (55, 65))
        self.assertFalse(species_targets._too_wide(68, 77))
        t = resolve_targets("Velvet Pioppino")
        self.assertEqual(t["colonization_target_temp_f"], 72.5)
        self.assertEqual(t["colonization_source"], "agent_config")
        self.assertFalse(t["colonization_range_too_wide"])

    def test_timeline_without_colonization_falls_to_species_db(self):
        fake = {"test cap": {"fruiting_temp_f": (60, 64), "fruiting_humidity_rh": (80, 90)}}
        with mock.patch.dict(species_targets.SPECIES_TIMELINES, fake):
            t = resolve_targets("Test Cap", None, [sp_row("Test Cap", col=(70, 72))])
        self.assertEqual(key(t), (62.0, 85.0, "species", 71.0))
        self.assertEqual(t["colonization_source"], "species_db")

    def test_match_type_exact_and_word(self):
        self.assertEqual(resolve_targets("King Oyster")["species_match_type"], "exact")
        self.assertEqual(resolve_targets("Princess Pearl", None, A0028)["species_match_type"], "exact")
        t = resolve_targets("Velvet Pioppino")
        self.assertEqual((t["species_match"], t["species_match_type"]), ("pioppino", "word"))
        self.assertIsNone(resolve_targets("Made-up Shroom")["species_match_type"])

    def test_exact_db_hit_too_wide_with_colonizing_from_other_source(self):
        # Exact species_db row: fruiting 50-80 (too wide), no colonizing temps.
        # Colonizing then comes from the timeline word-match 'pearl oyster' (70-77).
        rows = [sp_row("Princess Pearl Oyster", (50, 80), (85, 95))]
        t = resolve_targets("Princess Pearl Oyster", CHAMBER, rows)
        self.assertEqual((t["species_match"], t["species_match_from"], t["species_match_type"]),
                         ("princess pearl oyster", "species_db", "exact"))
        self.assertTrue(t["species_range_too_wide"])
        self.assertEqual(key(t), (68.0, 88.0, "chamber", 73.5))
        self.assertEqual(t["colonization_source"], "agent_config")
        self.assertFalse(t["colonization_range_too_wide"])

    def test_pauls_species(self):
        expected = {
            "King Oyster":     (60.0, 90.0, "species", 70.0),
            "Blue Oyster":     (62.5, 90.0, "species", 73.5),
            "Princess Pearl":  (70.0, 90.0, "species", 72.5),
            "Lion's Pride":    (66.0, 90.0, "species", 72.0),   # alias of lions mane (B-013)
            "Lion's Paw":      (72.5, 90.0, "species", 72.0),   # own fruiting 65-80
            "Lion's Mane":     (66.0, 90.0, "species", 72.0),
            "Lions Mane":      (66.0, 90.0, "species", 72.0),
            "Reishi":          (80.0, 90.0, "species", 80.0),
            "Velvet Pioppino": (60.0, 90.0, "species", 72.5),   # pioppino colonizing 68-77 (A-0060)
        }
        for name, exp in expected.items():
            self.assertEqual(key(resolve_targets(name, CHAMBER, A0028)), exp, name)


class TestSchema4(QuickEntryBase):
    COLS = ("colonization_target_temp_f", "targets_source")

    def version(self):
        return query(self.db, "SELECT value FROM _meta WHERE key='schema_version'")[0][0]

    def batch_cols(self):
        return [r[1] for r in query(self.db, "PRAGMA table_info(batches)")]

    def test_upgrade_from_schema_3_is_additive_and_idempotent(self):
        conn = sqlite3.connect(self.db)
        for col in self.COLS:
            conn.execute(f"ALTER TABLE batches DROP COLUMN {col}")
        conn.execute("UPDATE _meta SET value='3' WHERE key='schema_version'")
        conn.commit(); conn.close()
        self.add_batch("OLD-001", status="resting", target_temp_f=65.0, target_humidity_rh=85.0)
        before = query(self.db, "SELECT * FROM batches ORDER BY id")
        init_temp_db(self.db)
        self.assertEqual(self.version(), mushroom_tracker.SCHEMA_VERSION)
        self.assertEqual(self.batch_cols()[-2:], list(self.COLS))
        after = query(self.db, "SELECT * FROM batches ORDER BY id")
        self.assertEqual([r[:-2] for r in after], before)
        self.assertEqual([r[-2:] for r in after], [(None, None)])   # old rows stay unknown
        init_temp_db(self.db)                                     # second run changes nothing
        self.assertEqual(self.version(), mushroom_tracker.SCHEMA_VERSION)
        self.assertEqual(query(self.db, "SELECT * FROM batches ORDER BY id"), after)
        self.assertEqual(self.batch_cols().count("targets_source"), 1)

    def test_never_lowers_version(self):
        conn = sqlite3.connect(self.db)
        conn.execute("UPDATE _meta SET value='7' WHERE key='schema_version'")
        conn.commit(); conn.close()
        init_temp_db(self.db)
        self.assertEqual(self.version(), "7")

    def test_apply_changeset_version_check_uses_code_version(self):
        import apply_changeset
        self.assertEqual(apply_changeset.code_schema_version(), mushroom_tracker.SCHEMA_VERSION)
        self.assertEqual(self.version(), apply_changeset.code_schema_version())


class TestQuickNewBlockTargets(QuickEntryBase):
    # B-010: a new block goes to incubation (no tent), so fruiting targets are
    # species-only at block-in; chamber/default fallback happens at the move.
    WITH_INCUBATOR = True

    def setUp(self):
        super().setUp()
        conn = sqlite3.connect(self.db)
        conn.execute("INSERT INTO chambers (id, name, target_temp_f, target_humidity_rh) "
                     "VALUES (3, 'Test Tent C', 66.0, 87.0), (4, 'Test Tent D', NULL, NULL)")
        cols = species_targets.SPECIES_DB_COLUMNS
        conn.executemany(f"INSERT INTO species_db ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
                         [tuple(r[c] for c in cols) for r in A0028])
        conn.commit(); conn.close()

    def row(self):
        return query(self.db, "SELECT target_temp_f, target_humidity_rh, targets_source, "
                              "colonization_target_temp_f FROM batches ORDER BY id DESC LIMIT 1")[0]

    def new_block(self, code):
        r = self.post("block", {"code": code, "sourcing": "own", "wet_weight_g": "1300",
                                "count": "1"}, follow_redirects=True)
        self.assertEqual(r.status_code, 200)
        values = json.loads(self.log_rows()[-1]["values_json"])
        return self.row(), values, html_mod.unescape(r.get_data(as_text=True))

    def move(self, chamber_id):
        r = self.post("move", {"batch_id": str(self.last_id()), "chamber_id": str(chamber_id)},
                      follow_redirects=True)
        self.assertEqual(r.status_code, 200)
        values = json.loads(self.log_rows()[-1]["values_json"])
        return self.row(), values, html_mod.unescape(r.get_data(as_text=True))

    def last_id(self):
        return query(self.db, "SELECT id FROM batches ORDER BY id DESC LIMIT 1")[0][0]

    def test_timeline_species_targets_and_log(self):
        row, values, html = self.new_block("KO")
        self.assertEqual(row, (60.0, 90.0, "species", 70.0))
        self.assertEqual(values["targets"]["targets_source"], "species")
        self.assertIs(values["targets"]["species_range_too_wide"], False)
        self.assertIn("Targets 60 F / 90 % RH (species), colonizing 70 F", html)
        row, _, html = self.move(3)                    # species still wins over the tent
        self.assertEqual(row, (60.0, 90.0, "species", 70.0))

    def test_species_db_species(self):
        for code, exp, src in (("PPO", (70.0, 90.0, "species", 72.5), "species_db"),
                               # B-013: Lion's Pride / Lion's Paw resolve in SPECIES_TIMELINES now
                               ("LP", (66.0, 90.0, "species", 72.0), "agent_config"),
                               ("LPAW", (72.5, 90.0, "species", 72.0), "agent_config")):
            row, values, _ = self.new_block(code)
            self.assertEqual(row, exp, code)
            self.assertEqual(values["targets"]["species_match_from"], src, code)

    def test_wide_range_waits_for_move_then_uses_chamber(self):
        conn = sqlite3.connect(self.db)
        conn.execute("UPDATE species_db SET fruiting_temp_lo_f=50, fruiting_temp_hi_f=80 "
                     "WHERE common_name='Princess Pearl'")
        conn.commit(); conn.close()
        row, values, html = self.new_block("PPO")
        self.assertEqual(row, (None, None, None, 72.5))
        self.assertIs(values["targets"]["species_range_too_wide"], True)
        self.assertIn("Fruiting targets set at the move to fruiting (species range too wide)", html)
        row, values, html = self.move(3)
        self.assertEqual(row, (66.0, 87.0, "chamber", 72.5))
        self.assertIs(values["targets"]["species_range_too_wide"], True)
        self.assertIn("(chamber: species range too wide)", html)

    def test_default_when_no_species_and_chamber_has_no_targets(self):
        conn = sqlite3.connect(self.db)
        conn.execute("DELETE FROM species_db")
        conn.commit(); conn.close()
        row, values, html = self.new_block("PPO")   # LP is a timeline alias since B-013
        self.assertEqual(row, (None, None, None, None))
        self.assertIn("Fruiting targets set at the move to fruiting (no species match). Saved", html)
        page = self.client.get(f"/batch/{self.last_id()}")
        self.assertEqual(page.status_code, 200)
        self.assertNotIn("Targets: default", page.get_data(as_text=True))
        row, values, html = self.move(4)
        self.assertEqual(row, (72.0, 90.0, "default", None))
        self.assertIn("Targets 72 F / 90 % RH (default). Saved", html)
        page = self.client.get(f"/batch/{self.last_id()}").get_data(as_text=True)
        self.assertIn("Targets: default", page)
        self.assertNotIn("Colonizing Temp", page)

    def test_word_match_named_in_confirmation_and_log(self):
        row, values, html = self.new_block("VP")
        self.assertEqual(row, (60.0, 90.0, "species", 72.5))
        self.assertIn("Targets 60 F / 90 % RH (species: matched 'pioppino'), colonizing 72.5 F", html)
        self.assertEqual((values["targets"]["species_match"], values["targets"]["species_match_type"],
                          values["targets"]["species_match_from"]), ("pioppino", "word", "agent_config"))
        self.assertEqual(values["targets"]["colonization_source"], "agent_config")
        _, _, html = self.new_block("KO")
        self.assertNotIn("matched", html)                      # exact matches are not annotated

    def test_batch_page_shows_colonizing_target(self):
        self.new_block("KO")
        page = self.client.get(f"/batch/{self.last_id()}").get_data(as_text=True)
        self.assertIn("Colonizing Temp", page)
        self.assertIn("70.0&deg;F", page)
        self.assertNotIn("Targets: default", page)


class TestOtherWritersSetSource(QuickEntryBase):
    FORM = {"label": "MAN-001", "species": "King Oyster", "chamber_id": "1",
            "target_temp": "61", "target_humidity": "92", "inoculation_date": "2026-01-05"}

    def source(self, label):
        return query(self.db, "SELECT targets_source, target_temp_f, target_humidity_rh "
                              "FROM batches WHERE label=?", (label,))[0]

    def test_batch_add_sets_manual(self):
        r = self.client.post("/batch/add", data=self.FORM)
        self.assertEqual(r.status_code, 302)
        self.assertEqual(self.source("MAN-001"), ("manual", 61.0, 92.0))

    def test_edit_sets_manual_only_when_targets_change(self):
        bid = self.add_batch("EDT-001", "King Oyster", target_temp_f=60.0, target_humidity_rh=90.0,
                             targets_source="species")
        form = dict(self.FORM, label="EDT-001", target_temp="60", target_humidity="90")
        self.assertEqual(self.client.post(f"/batch/{bid}/edit", data=form).status_code, 302)
        self.assertEqual(self.source("EDT-001"), ("species", 60.0, 90.0))   # unchanged: kept
        form["target_temp"] = "58.5"
        self.assertEqual(self.client.post(f"/batch/{bid}/edit", data=form).status_code, 302)
        self.assertEqual(self.source("EDT-001"), ("manual", 58.5, 90.0))

    def test_edit_of_old_row_with_null_targets_sets_manual(self):
        bid = self.add_batch("EDT-002", "King Oyster", target_temp_f=None, target_humidity_rh=None)
        form = dict(self.FORM, label="EDT-002")
        self.client.post(f"/batch/{bid}/edit", data=form)
        self.assertEqual(self.source("EDT-002"), ("manual", 61.0, 92.0))

    def test_cli_batch_add_sets_default(self):
        def ask(prompt, default=""):
            return {"Batch label": "CLI-001", "Species (required)": "King Oyster"}.get(prompt, default)
        quiet = [mock.patch.object(mushroom_tracker, n, lambda *a, **k: None)
                 for n in ("_hdr", "_info", "_ok", "_err")]
        for q in quiet:
            q.start(); self.addCleanup(q.stop)
        with mock.patch.object(mushroom_tracker, "_ask", ask), \
                mock.patch("builtins.input", lambda p="": "1" if p.startswith("Chamber ID") else ""), \
                mock.patch("builtins.print"):
            mushroom_tracker.cmd_batch_add(None)
        self.assertEqual(self.source("CLI-001"), ("default", 72.0, 90.0))


if __name__ == "__main__":
    unittest.main()
