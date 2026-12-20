"""Tests for B-011: the full species list in quick entry's New block and the
one species-code resolver. Temp DB only; species rows, labels and weights are made up."""
import html as htmllib
import json
import re
import sqlite3
import unittest
from unittest import mock

from tests.helpers import query
# Reuse the mushroom_app that test_quick_entry imported with the scheduler stubbed.
from tests.test_quick_entry import INCUBATOR_ID, QuickEntryBase, mushroom_app  # noqa: F401

import mushroom_tracker
import quick_entry
import species_picker
from species_targets import SPECIES_DB_COLUMNS

# (common_name, fruit lo, fruit hi, rh lo, rh hi, col lo, col hi), inserted in this id order.
SPECIES_ROWS = [
    ("Reishi", None, None, None, None, None, None),            # covered by REI
    ("reishi", None, None, None, None, None, None),            # duplicate
    ("Lion\u2019s Mane", None, None, None, None, None, None),  # covered by "Lions Mane" (LM)
    ("Princess Pearl Oyster", None, None, None, None, None, None),  # covered by PPO's label
    ("Turkey Tail", None, None, None, None, None, None),       # SPECIES_CODES -> TT
    ("Tiger Tooth", None, None, None, None, None, None),       # initials TT = Turkey Tail's SPECIES_CODES code
    ("turkey  tail", None, None, None, None, None, None),      # duplicate of Turkey Tail
    ("Kurly Oyster", None, None, None, None, None, None),      # initials KO = a BLOCK_CODES code
    ("Pink Ghost", 60, 70, 85, 95, 70, 76),                    # PG prefix used by another species
    ("Golden Shelf", None, None, None, None, None, None),      # pinned by its own GS batches
    ("Amber Fan", None, None, None, None, None, None),         # plain AF
    ("Enoki Golden", None, None, None, None, None, None),      # same words as Golden Enoki (GEN)
    ("Snow White Oyster", None, None, None, None, None, None), # contains Snow Oyster's words
    ("Shiitake 0557", None, None, None, None, None, None),     # strain: digit-only word
]
BLOCK = {"sourcing": "own", "wet_weight_g": "1300", "count": "1"}


class Base(QuickEntryBase):
    WITH_INCUBATOR = True

    def setUp(self):
        super().setUp()
        conn = sqlite3.connect(self.db)
        conn.executemany(f"INSERT INTO species_db ({', '.join(SPECIES_DB_COLUMNS)}) VALUES (?,?,?,?,?,?,?)",
                         SPECIES_ROWS)
        conn.commit(); conn.close()
        self.add_batch("PG-001", "Made-up Strain")          # a different species uses PG
        self.add_batch("GS-003", "golden shelf", "done")
        self.add_batch("GS-004", "Golden Shelf")

    def picker(self):
        conn = sqlite3.connect(self.db)
        try:
            return species_picker.build(conn, quick_entry.BLOCK_CODES)
        finally:
            conn.close()

    def add_slant(self, label, species):
        self.sql_exec("INSERT INTO slants (label, species, made_date) VALUES (?, ?, '2026-01-01')",
                      (label, species))

    def sql_exec(self, statement, params=()):
        conn = sqlite3.connect(self.db)
        try:
            conn.execute(statement, params)
            conn.commit()
        finally:
            conn.close()

    def select_html(self):
        html = self.client.get("/quick").get_data(as_text=True)
        return re.search(r'<select id="q-code".*?</select>', html, re.S)[0]

    def api_label(self, species):
        return self.client.get("/api/next-label", query_string={"species": species}).get_json()["label"]


class TestPicker(Base):
    def test_your_species_first_then_full_list_deduplicated(self):
        sel = self.select_html()
        groups = re.findall(r'<optgroup label="([^"]+)">(.*?)</optgroup>', sel, re.S)
        self.assertEqual([g[0] for g in groups],
                         ["Your species", "All species (pick from Your species when it's one of yours)"])
        yours = re.findall(r'<option value="([^"]+)"', groups[0][1])
        self.assertEqual(yours, [c for c, _, _ in quick_entry.BLOCK_CODES])
        self.assertEqual(len(yours), 10)
        values = [htmllib.unescape(v) for v in re.findall(r'<option value="(db:[^"]+)"', groups[1][1])]
        self.assertEqual(values, ["db:AF:Amber Fan", "db:EG:Enoki Golden", "db:GS:Golden Shelf",
                                  "db:KOY:Kurly Oyster", "db:PGH:Pink Ghost", "db:SHI0557:Shiitake 0557",
                                  "db:SWO:Snow White Oyster", "db:TTO:Tiger Tooth", "db:TT:Turkey Tail"])
        for covered in ("Reishi", "reishi", "Lion\u2019s Mane", "Princess Pearl Oyster", "turkey  tail"):
            self.assertNotIn(f":{covered}\"", sel)
        self.assertIn("KO · King Oyster (next KO-001)", groups[0][1])
        self.assertIn("PGH · Pink Ghost (next PGH-001)", groups[1][1])
        self.assertIn("GS · Golden Shelf (next GS-005)", groups[1][1])
        self.assertIn('id="q-filter"', self.client.get("/quick").get_data(as_text=True))

    def test_near_names_marked_like_your_species(self):
        likes = {c["name"]: c["like"] for c in self.picker().all}
        self.assertEqual(likes["Enoki Golden"], "GEN")
        self.assertEqual(likes["Snow White Oyster"], "SNO")
        self.assertIsNone(likes["Pink Ghost"])
        self.assertIn("EG · Enoki Golden (next EG-001) · like GEN", self.select_html())

    def test_filter_attribute_is_code_and_name_only(self):
        sel = self.select_html()
        self.assertIn('value="db:PGH:Pink Ghost" data-filter="pgh pink ghost"', sel)
        self.assertIn('value="LM" data-filter="lm lions mane (bought, strain unknown)"', sel)
        for attr in re.findall(r'data-filter="([^"]*)"', sel):
            self.assertNotIn("next", attr)
        self.assertIn("getAttribute('data-filter')", self.client.get("/quick").get_data(as_text=True))

    def test_codes_unique_and_collisions_extended(self):
        p = self.picker()
        codes = {c["name"]: c["code"] for c in p.all}
        self.assertEqual(codes, {"Amber Fan": "AF", "Enoki Golden": "EG", "Golden Shelf": "GS",
                                 "Kurly Oyster": "KOY", "Pink Ghost": "PGH", "Shiitake 0557": "SHI0557",
                                 "Snow White Oyster": "SWO", "Tiger Tooth": "TTO", "Turkey Tail": "TT"})
        all_codes = [c["code"] for c in p.yours + p.all]
        self.assertEqual(len(all_codes), len(set(all_codes)))
        self.assertEqual(sorted(p.collisions), [("Kurly Oyster", "KO", "KOY"),    # BLOCK_CODES code
                                                ("Pink Ghost", "PG", "PGH"),      # other species' label
                                                ("Tiger Tooth", "TT", "TTO")])    # SPECIES_CODES code

    def test_rule_is_deterministic_and_skips_taken_suffixes(self):
        block = [("AB", "Alpha Beta", "Alpha Beta")]
        species = [("ab bo", "Ab Bo"), ("acme blue", "Acme Blue"), ("ash bloom", "Ash Bloom"),
                   ("pearl oddity", "Pearl Oddity"), ("woodtuft", "Woodtuft")]
        users = {"ABO": {"other thing": 1}, "AB2": {"other thing": 1}}
        codes, collisions = species_picker.assign_codes(species, block, users)
        self.assertEqual(codes, {"ab bo": "AB3",           # AB block, ABO and AB2 other labels
                                 "acme blue": "ABL", "ash bloom": "ABLO",
                                 "pearl oddity": "POD",    # PO stays with Pearl Oyster
                                 "woodtuft": "WOO"})       # base W skipped, WO is White Oyster
        self.assertEqual(species_picker.assign_codes(species, block, users), (codes, collisions))
        self.assertEqual(species_picker.candidates("Woodtuft")[:5], ["WO", "WOO", "WOOD", "W2", "W3"])
        self.assertEqual(species_picker.base_code("Hen of the Woods"), "HOTW")
        self.assertEqual(species_picker.base_code("???"), "SP")

    def test_digit_only_words_dropped(self):
        self.assertEqual(mushroom_tracker.species_code("Shiitake 0557"), "S0")   # the old behaviour
        self.assertEqual(species_picker.base_code("Shiitake 0557"), "SHI")
        self.assertEqual(species_picker.candidates("Shiitake 0557")[:3], ["SHI0557", "SHI2", "SHI3"])
        self.assertEqual(species_picker.candidates("Maine Oyster 2019")[0], "MO2019")
        self.assertEqual(species_picker.candidates("Blue Thing 1234567")[0], "BT2")   # over 8: digits
        self.assertEqual(species_picker.candidates("4711")[0], "SP4711")
        codes, _ = species_picker.assign_codes([("shiitake 1", "Shiitake 1"), ("shiitake 1 1", "Shiitake 1 1")],
                                               [], {"SHI11": {"other": 1}})
        self.assertEqual(codes, {"shiitake 1": "SHI1", "shiitake 1 1": "SHI2"})

    def test_choice_accepts_only_listed_values(self):
        p = self.picker()
        self.assertEqual(p.choice(" ko ")["species"], "King Oyster")
        self.assertEqual(p.choice("db:PGH:Pink Ghost")["code"], "PGH")
        for bad in ("db:PGH:pink ghost", "db:REI:Reishi", "db:MU:Made Up", "PGH", "Pink Ghost",
                    "db:Pink Ghost", "db:PG:Pink Ghost", "", None):
            self.assertIsNone(p.choice(bad), bad)


class TestSlantPrefixes(Base):
    def test_slant_label_of_other_species_blocks_code(self):
        self.add_slant("AF-001", "Other Made-up Thing")
        codes = {c["name"]: c["code"] for c in self.picker().all}
        self.assertEqual(codes["Amber Fan"], "AFA")

    def test_slant_label_of_same_species_pins_code_batch_series_from_batches(self):
        self.add_slant("TGR-004", "tiger tooth")
        p = self.picker()
        tiger = next(c for c in p.all if c["name"] == "Tiger Tooth")
        self.assertEqual((tiger["code"], tiger["next"]), ("TGR", "TGR-001"))
        self.assertEqual(self.api_label("Tiger Tooth"), "TGR-001")


class TestSlantMarker(Base):
    """B-028: slant labels may carry a leading "S-" marker (S-BH-001); it is not part of the code."""
    EXTRA_SPECIES = ("Bear's Head", "Brown Beech", "Comb Tooth", "Hemlock Reishi", "Tarragon Oyster")
    # (label without marker, species); BBS and CTO differ from the derived codes (BB, CT), so
    # they only come out if the slant labels still pin them.
    SLANTS = [("BH-001", "Bear's Head"), ("BH-002", "Bear's Head"), ("TT-001", "Turkey Tail"),
              ("BBS-001", "Brown Beech"), ("CTO-001", "Comb Tooth"), ("HR-001", "Hemlock Reishi"),
              ("TO-001", "Tarragon Oyster")]
    EXPECTED = {"Bear's Head": "BH", "Turkey Tail": "TT", "Brown Beech": "BBS", "Comb Tooth": "CTO",
                "Hemlock Reishi": "HR", "Tarragon Oyster": "TO"}

    def setUp(self):
        super().setUp()
        for name in self.EXTRA_SPECIES:
            self.sql_exec("INSERT INTO species_db (common_name) VALUES (?)", (name,))

    def codes(self):
        p = self.picker()
        return {c["name"]: (c["code"], c["next"]) for c in p.yours + p.all}

    def test_marker_gives_same_codes_as_old_labels(self):
        for label, species in self.SLANTS:
            self.add_slant(label, species)
        before = self.codes()
        self.sql_exec("UPDATE slants SET label = 'S-' || label")
        after = self.codes()
        self.assertEqual(after, before)
        for species, code in self.EXPECTED.items():
            self.assertEqual(after[species], (code, f"{code}-001"), species)
            self.assertEqual(self.api_label(species), f"{code}-001", species)
        self.assertFalse([c for c, _ in after.values() if c.startswith("S-")])

    def test_marker_is_case_insensitive(self):
        self.add_slant("s-bbs-001", "Brown Beech")
        self.assertEqual(self.codes()["Brown Beech"], ("BBS", "BBS-001"))

    def test_species_only_on_marked_slant_gets_code_without_marker(self):
        self.add_slant("S-VMZ-001", "Velvet Made-up")
        self.add_slant("S-VMZ-002", "Velvet Made-up")
        self.assertEqual(self.api_label("Velvet Made-up"), "VMZ-001")
        conn = sqlite3.connect(self.db)
        try:
            self.assertEqual(species_picker.code_for(conn, "Velvet Made-up"), "VMZ")
            users, max_seq = species_picker.scan_labels(conn)
        finally:
            conn.close()
        self.assertIn("VMZ", users)
        self.assertNotIn("S-VMZ", users)
        self.assertNotIn("VMZ", max_seq)              # numbering counts batches only

    def test_marked_slant_of_other_species_still_blocks_code(self):
        self.add_slant("S-AF-001", "Other Made-up Thing")
        self.assertEqual(self.codes()["Amber Fan"][0], "AFA")

    def test_batch_labels_unchanged_including_codes_starting_with_s(self):
        self.add_batch("SNO-002", "Snow Oyster")
        self.add_slant("S-SNO-001", "Snow Oyster")
        self.add_slant("SNO-004", "Snow Oyster")         # an unmarked slant still counts as SNO
        self.add_batch("S-Q-001", "Made-up Q")           # a batch label is read as written
        self.assertEqual(self.api_label("Snow Oyster"), "SNO-003")
        self.assertEqual(self.codes()["Snow Oyster"], ("SNO", "SNO-003"))
        self.assertEqual(self.api_label("Made-up Q"), "S-Q-002")
        self.assertEqual(species_picker.label_prefix("batches", "S-Q-001"), ("S-Q", "001"))
        self.assertEqual(species_picker.label_prefix("batches", "SNO-002"), ("SNO", "002"))
        self.assertEqual(species_picker.label_prefix("slants", "S-SNO-001"), ("SNO", "001"))
        self.assertEqual(species_picker.label_prefix("slants", "SNO-004"), ("SNO", "004"))
        self.assertEqual(species_picker.label_prefix("slants", "S-001"), ("", "001"))
        conn = sqlite3.connect(self.db)
        try:
            self.assertEqual(species_picker.next_label(conn, "SNO"), "SNO-003")
            self.assertEqual(quick_entry.next_label(conn, "SNO"), 2)
        finally:
            conn.close()


class TestOneResolver(Base):
    def test_batch_add_label_api_and_quick_entry_agree(self):
        for species, label in (("Pink Ghost", "PGH-001"), ("Kurly Oyster", "KOY-001"),
                               ("Tiger Tooth", "TTO-001"), ("Shiitake 0557", "SHI0557-001"),
                               ("Golden Shelf", "GS-005"), ("Princess Pearl", "PPO-001"),
                               ("lion's mane", "LM-001"), ("Lions Mane", "LM-001"),
                               ("King Oyster", "KO-001"), ("turkey tail", "TT-001")):
            self.assertEqual(self.api_label(species), label, species)
            conn = sqlite3.connect(self.db)
            conn.row_factory = sqlite3.Row
            try:
                self.assertEqual(mushroom_tracker.next_batch_label(conn, species), label, species)
            finally:
                conn.close()
        self.assertEqual(self.post("block", {**BLOCK, "code": "db:PGH:Pink Ghost"}).status_code, 302)
        self.assertEqual(query(self.db, "SELECT label FROM batches WHERE species='Pink Ghost'"), [("PGH-001",)])
        self.assertEqual(self.api_label("Pink Ghost"), "PGH-002")
        self.assertIn("PGH · Pink Ghost (next PGH-002)", self.select_html())

    def test_custom_species_gets_free_code_without_moving_others(self):
        before = {c["name"]: c["code"] for c in self.picker().all}
        self.assertEqual(self.api_label("Amber Flame"), "AFL-001")   # AF is Amber Fan's
        self.assertEqual(self.api_label("Made-up Strain"), "PG-002")  # pinned by its own label
        self.assertEqual({c["name"]: c["code"] for c in self.picker().all}, before)


class TestNewBlockFullList(Base):
    def test_species_db_only_species_gets_code_label_targets_and_incubator(self):
        self.add_batch("PGH-007", "Pink Ghost", "done")    # series continues from existing labels
        r = self.post("block", {**BLOCK, "code": "db:PGH:Pink Ghost", "count": "2", "date": "2026-02-01"},
                      follow_redirects=True)
        self.assertEqual(r.status_code, 200)
        self.assertIn("Added PGH-008, PGH-009 to Test Incubator.", r.get_data(as_text=True))
        rows = query(self.db, "SELECT label, species, chamber_id, colonization_chamber_id, status, "
                              "target_temp_f, target_humidity_rh, targets_source, colonization_target_temp_f "
                              "FROM batches WHERE label LIKE 'PGH-00_' AND status='colonizing' ORDER BY label")
        self.assertEqual(rows, [
            ("PGH-008", "Pink Ghost", None, INCUBATOR_ID, "colonizing", 65.0, 90.0, "species", 73.0),
            ("PGH-009", "Pink Ghost", None, INCUBATOR_ID, "colonizing", 65.0, 90.0, "species", 73.0),
        ])
        values = json.loads(self.log_rows()[-1]["values_json"])
        self.assertEqual((values["code"], values["species"], values["species_source"]),
                         ("PGH", "Pink Ghost", "species_db"))
        self.assertEqual(values["targets"]["species_match_from"], "species_db")

    def test_new_derived_code_starts_at_001_and_block_codes_unchanged(self):
        self.assertEqual(self.post("block", {**BLOCK, "code": "db:KOY:Kurly Oyster"}).status_code, 302)
        self.assertEqual(self.post("block", {**BLOCK, "code": "KO"}).status_code, 302)
        self.assertEqual(query(self.db, "SELECT label, species, targets_source FROM batches "
                                        "WHERE label LIKE 'KO%' ORDER BY id"),
                         [("KOY-001", "Kurly Oyster", None), ("KO-001", "King Oyster", "species")])
        self.assertIn("KOY · Kurly Oyster (next KOY-002)", self.select_html())

    def test_tampered_species_rejected_nothing_written(self):
        before = self.counts()
        for bad in ("db:MU:Made Up Mushroom", "db:REI:Reishi", "db:PGH:pink ghost", "PGH", "Pink Ghost",
                    "db:Pink Ghost", "ZZ", "", "db:", "db::"):
            r = self.post("block", {**BLOCK, "code": bad})
            self.assertEqual(r.status_code, 400, bad)
            self.assertIn("Pick a species from the list.", r.get_data(as_text=True))
        self.assertEqual(self.counts(), before)

    def test_code_changed_since_page_load_refused(self):
        token = self.fresh_token("block")              # page shows AF for Amber Fan
        self.assertIn('value="db:AF:Amber Fan"', self.select_html())
        self.add_slant("AF-001", "Other Made-up Thing")  # now AF belongs to someone else
        before = self.counts()
        r = self.client.post("/quick/block", data={**BLOCK, "code": "db:AF:Amber Fan", "form_token": token})
        self.assertEqual(r.status_code, 400)
        self.assertIn("The code for Amber Fan changed to AFA since the page loaded; check and save again.",
                      htmllib.unescape(r.get_data(as_text=True)))
        self.assertEqual(self.counts(), before)
        self.assertEqual(self.post("block", {**BLOCK, "code": "db:AFA:Amber Fan"}).status_code, 302)
        self.assertEqual(query(self.db, "SELECT label FROM batches WHERE species='Amber Fan'"), [("AFA-001",)])

    def test_code_changed_inside_transaction_refused(self):
        real = species_picker.build
        calls = []

        def build(conn, block_codes=species_picker.BLOCK_CODES):
            calls.append(1)
            if len(calls) == 2:                       # the rebuild inside the transaction
                conn.execute("INSERT INTO slants (label, species, made_date) "
                             "VALUES ('AF-001', 'Other Made-up Thing', '2026-01-01')")
            return real(conn, block_codes)

        token = self.fresh_token("block")
        before = self.counts()
        with mock.patch.object(species_picker, "build", build):
            r = self.client.post("/quick/block", data={**BLOCK, "code": "db:AF:Amber Fan",
                                                       "form_token": token})
        self.assertEqual(r.status_code, 400)
        self.assertIn("changed to AFA", r.get_data(as_text=True))
        self.assertEqual(self.counts(), before)
        self.assertEqual(query(self.db, "SELECT COUNT(*) FROM slants"), [(0,)])   # rolled back too

    def test_double_submit_still_refused(self):
        token = self.fresh_token("block")
        data = {**BLOCK, "code": "db:AF:Amber Fan", "form_token": token}
        self.assertEqual(self.client.post("/quick/block", data=data).status_code, 302)
        before = self.counts()
        self.assertEqual(self.client.post("/quick/block", data=data).status_code, 409)
        self.assertEqual(self.counts(), before)
        self.assertEqual(query(self.db, "SELECT label FROM batches WHERE species='Amber Fan'"), [("AF-001",)])

    def test_error_rerender_keeps_selection(self):
        r = self.post("block", {**BLOCK, "code": "db:TTO:Tiger Tooth", "wet_weight_g": "0"})
        self.assertEqual(r.status_code, 400)
        self.assertRegex(r.get_data(as_text=True), r'value="db:TTO:Tiger Tooth" data-filter="[^"]*" selected')


if __name__ == "__main__":
    unittest.main()
