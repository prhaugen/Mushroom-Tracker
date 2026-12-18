import sqlite3
import tempfile
import unittest
from pathlib import Path

from tests.helpers import init_temp_db, query


def count(db):
    return query(db, "SELECT COUNT(*) FROM roadmap_milestones")[0][0]


def flag(db):
    rows = query(db, "SELECT value FROM _meta WHERE key='roadmap_seeded'")
    return rows[0][0] if rows else None


class SeedGateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "t.db"

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, sql, params=()):
        conn = sqlite3.connect(self.db)
        conn.execute(sql, params)
        conn.commit()
        conn.close()

    def test_fresh_install_seeds_and_sets_flag(self):
        init_temp_db(self.db)
        self.assertEqual(count(self.db), 20)
        self.assertEqual(flag(self.db), "1")

    def test_flag_present_never_reseeds_empty_table(self):
        init_temp_db(self.db)
        self.write("DELETE FROM roadmap_milestones")
        init_temp_db(self.db)
        init_temp_db(self.db)
        self.assertEqual(count(self.db), 0)
        self.assertEqual(flag(self.db), "1")

    def test_rows_without_flag_left_alone(self):
        # Shape of a pre-flag DB: milestones present, no roadmap_seeded key.
        init_temp_db(self.db)
        self.write("DELETE FROM _meta WHERE key='roadmap_seeded'")
        self.write("DELETE FROM roadmap_milestones WHERE id > 5")
        init_temp_db(self.db)
        self.assertEqual(count(self.db), 5)
        self.assertIsNone(flag(self.db))


if __name__ == "__main__":
    unittest.main()
