"""B-012: one species-name matcher (species_targets.match_name) used by resolve_targets
and mushroom_app's _lookup_timeline / _lookup_species_defaults.

Temp DB only (QuickEntryBase). All data here is made up.
"""
import json
import re
import shutil
import subprocess
import unittest

from agent_config import SPECIES_TIMELINES, DEFAULT_TIMELINE
from species_targets import match_name, normalize, normalized_keys
# Reuse the mushroom_app that test_quick_entry imported with the scheduler stubbed.
from tests.test_quick_entry import QuickEntryBase, mushroom_app


class TestMatchName(unittest.TestCase):
    INDEX = {"alpha beta": "AB", "beta gamma": "BG", "beta": "B", "delta": "D", "gamma": "G"}

    def test_normalisation(self):
        self.assertEqual(normalize("  Lion\u2019s   MANE "), "lions mane")
        self.assertEqual(match_name("Al'pha  BETA", self.INDEX), (0, "alpha beta", "AB", "exact"))
        self.assertEqual(match_name("AL\u2019PHA\tbeta", self.INDEX)[1], "alpha beta")

    def test_exact(self):
        self.assertEqual(match_name("beta", self.INDEX), (0, "beta", "B", "exact"))

    def test_word_match_longest_first_then_left_to_right(self):
        # Runs of 2 before runs of 1; within a length, leftmost first.
        self.assertEqual(match_name("alpha beta gamma", self.INDEX), (0, "alpha beta", "AB", "word"))
        self.assertEqual(match_name("x beta gamma", self.INDEX), (0, "beta gamma", "BG", "word"))
        self.assertEqual(match_name("delta x gamma", self.INDEX), (0, "delta", "D", "word"))
        self.assertEqual(match_name("gamma x delta", self.INDEX), (0, "gamma", "G", "word"))

    def test_no_match_and_blank(self):
        self.assertIsNone(match_name("epsilon zeta", self.INDEX))
        self.assertIsNone(match_name("", self.INDEX))
        self.assertIsNone(match_name(None, self.INDEX))
        self.assertIsNone(match_name("   ", self.INDEX))

    def test_several_indexes_exact_in_all_before_word_in_any(self):
        first, second = {"delta": 1}, {"delta x": 2}
        self.assertEqual(match_name("delta x", first, second), (1, "delta x", 2, "exact"))
        self.assertEqual(match_name("delta y", first, second), (0, "delta", 1, "word"))

    def test_normalized_keys(self):
        self.assertEqual(normalized_keys({"Foo's  Bar": 1, "foos bar": 2}), {"foos bar": 1})
        self.assertEqual(normalized_keys(SPECIES_TIMELINES).keys(), SPECIES_TIMELINES.keys())


class TestAppLookups(unittest.TestCase):
    def test_lions_mane_apostrophe_hits_timeline(self):
        for name in ("Lion's Mane", "Lion\u2019s  mane", "lions mane"):
            self.assertIs(mushroom_app._lookup_timeline(name), SPECIES_TIMELINES["lions mane"])
            self.assertEqual(mushroom_app._lookup_species_defaults(name)["temp_lo"],
                             SPECIES_TIMELINES["lions mane"]["fruiting_temp_f"][0])

    def test_velvet_pioppino_word_match(self):
        self.assertIs(mushroom_app._lookup_timeline("Velvet Pioppino"), SPECIES_TIMELINES["pioppino"])
        self.assertIs(mushroom_app._lookup_species_defaults("Velvet Pioppino"),
                      mushroom_app._SPECIES_DEFAULTS["pioppino"])

    def test_unknown_and_blank_names(self):
        for name in ("Test Species", "", None):
            self.assertIs(mushroom_app._lookup_timeline(name), DEFAULT_TIMELINE)
            self.assertIsNone(mushroom_app._lookup_species_defaults(name))


class TestBatchFormKeys(QuickEntryBase):
    def _rendered(self):
        html = self.client.get("/batch/add").get_data(as_text=True)
        data = json.loads(re.search(r"const speciesDefaults = (\{.*?\});\s*\n", html).group(1))
        return html, data

    def test_js_key_agrees_with_server_for_apostrophe_name(self):
        html, data = self._rendered()
        self.assertTrue(all(k == normalize(k) for k in data))
        self.assertEqual(data[normalize("Lion's Mane")], mushroom_app._lookup_species_defaults("Lion's Mane"))
        self.assertIn("speciesDefaultsFor(species)", html)
        self.assertNotIn("species.toLowerCase()]", html)

    def test_js_normalise_matches_python(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node not installed")
        html, data = self._rendered()
        fn = re.search(r"function normalizeSpecies\(name\) \{.*?\n\}", html, re.S).group(0)
        names = ["Lion's Mane", "Lion\u2019s   MANE", "  Velvet\tPioppino ", "", "Blue Oyster"]
        script = fn + "\nconsole.log(JSON.stringify(%s.map(normalizeSpecies)));" % json.dumps(names)
        out = subprocess.run([node, "-e", script], capture_output=True, text=True,
                             encoding="utf-8", timeout=30, check=True).stdout
        self.assertEqual(json.loads(out), [normalize(n) for n in names])
        self.assertIn(json.loads(out)[0], data)


if __name__ == "__main__":
    unittest.main()
