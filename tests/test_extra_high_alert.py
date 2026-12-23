"""B-034: optional extra high-temperature alert per chamber and sensor kind.

Drives the real Govee poll on a temp DB with a fake clock (PollBase), so the
same per-sensor window machinery is exercised. Chambers, sensors, species and
readings are made up; ntfy / email are mocked.
"""
import math
import sqlite3

from tests.helpers import query
from tests.test_alert_failure_checks import PollBase
from tests.test_quick_entry import INCUBATOR_ID, mushroom_app


def temps(base, dip_at=None):
    """A live sensor around base (+-0.3 F); one reading 2 F lower at dip_at."""
    def f(m):
        t = round(base + 0.3 * math.sin(m / 6), 1)
        if dip_at is not None and int(m) == dip_at:
            t = base - 2.0
        return {"temp_f": t, "humidity_rh": 40.0 + (int(m) // 10) % 3}
    return f


class ExtraHighBase(PollBase):
    def setUp(self):
        super().setUp()
        # Test Pearl colonizing 70-75 F -> incubation range check 68-77 F
        self.add_batch("TP-101", species="Test Pearl", status="colonizing",
                       chamber_id=1, colonization_chamber_id=INCUBATOR_ID)
        self.add_device("dev-air", INCUBATOR_ID, name="Test Room Air")
        self.add_device("dev-blk", INCUBATOR_ID, name="Test Block Surface")
        self.exec("UPDATE govee_devices SET role='block_surface' WHERE device_id='dev-blk'")

    def exec(self, sql, params=()):
        conn = sqlite3.connect(self.db)
        conn.execute(sql, params)
        conn.commit(); conn.close()

    def rule(self, kind, f, minutes=None):
        self.exec("INSERT OR REPLACE INTO app_settings (key, value) VALUES (?, ?)",
                  (f"extra_high_f:{INCUBATOR_ID}:{kind}", str(f)))
        if minutes is not None:
            self.exec("INSERT OR REPLACE INTO app_settings (key, value) VALUES (?, ?)",
                      (f"extra_high_min:{INCUBATOR_ID}:{kind}", str(minutes)))

    def trial(self):
        self.rule("air", 75, 120)
        self.rule("block", 76, 120)

    def extra_subjects(self, sent):
        return {m: [s for s, _ in msgs if "at or above" in s] for m, msgs in sent.items()
                if any("at or above" in s for s, _ in msgs)}


class TestRoomAir(ExtraHighBase):
    def setUp(self):
        super().setUp()
        self.readings["dev-blk"] = temps(73.0)

    def test_alerts_after_full_window_once(self):
        self.trial()
        self.readings["dev-air"] = temps(75.5)        # inside 68-77, above 75
        sent = self.poll_until(400)
        # 120-min window is full at minute 110 (readings 0..110); one alert only
        self.assertEqual(list(sent), [110])
        subject, body = sent[110][0]
        self.assertIn("Test Room Air", subject)
        self.assertIn("Temperature at or above 75°F", subject)
        self.assertIn("room air", body)
        self.assertIn("for 120 min", body)
        self.assertIn("TP-101", body)

    def test_below_threshold_no_alert(self):
        self.trial()
        self.readings["dev-air"] = temps(74.6)        # max 74.9
        self.assertEqual(self.poll_until(400), {})

    def test_one_cool_reading_holds_it_back(self):
        self.trial()
        self.readings["dev-air"] = temps(75.5, dip_at=60)
        sent = self.poll_until(400)
        # the dip at 60 is in every window until it ages out: first alert at 180
        self.assertEqual(list(sent), [180])

    def test_default_window_is_90_min(self):
        self.rule("air", 75)                          # no minutes set
        self.readings["dev-air"] = temps(75.5)
        self.assertEqual(list(self.poll_until(300)), [80])

    def test_off_means_no_alert_and_no_state(self):
        self.readings["dev-air"] = temps(75.5)
        self.assertEqual(self.poll_until(300), {})
        self.assertEqual(query(self.db, "SELECT COUNT(*) FROM env_alert_sensor_state "
                                        "WHERE parameter='extra_high:temp'")[0][0], 0)

    def test_turning_off_drops_state_row(self):
        self.trial()
        self.readings["dev-air"] = temps(75.5)
        self.poll_until(130)
        self.assertEqual(query(self.db, "SELECT alerted FROM env_alert_sensor_state WHERE "
                                        "sensor_key='dev-air' AND parameter='extra_high:temp'"),
                         [(1,)])
        self.exec("DELETE FROM app_settings WHERE key LIKE 'extra_high_%'")
        self.poll_until(150)
        self.assertEqual(query(self.db, "SELECT COUNT(*) FROM env_alert_sensor_state "
                                        "WHERE parameter='extra_high:temp'")[0][0], 0)

    def test_regular_range_alert_unchanged(self):
        self.trial()
        self.readings["dev-air"] = temps(78.0)        # above 77: range HIGH at 80 too
        sent = self.poll_until(200)
        self.assertEqual(list(sent), [80, 110])
        self.assertIn("Temperature HIGH", sent[80][0][0])
        self.assertIn("at or above 75", sent[110][0][0])

    def test_no_active_blocks_no_alert(self):
        self.exec("UPDATE batches SET status='done'")
        self.trial()
        self.readings["dev-air"] = temps(75.5)
        self.assertEqual(self.poll_until(300), {})

    def test_other_chamber_rule_does_not_apply(self):
        self.exec("INSERT INTO app_settings (key, value) VALUES ('extra_high_f:1:air', '70')")
        self.readings["dev-air"] = temps(75.5)
        self.assertEqual(self.poll_until(300), {})


class TestBlockSurface(ExtraHighBase):
    def setUp(self):
        super().setUp()
        self.readings["dev-air"] = temps(73.0)

    def test_block_sensor_uses_block_threshold(self):
        self.trial()
        self.readings["dev-blk"] = temps(75.5)        # >= air 75 but < block 76
        self.assertEqual(self.poll_until(300), {})

    def test_block_sensor_alerts_at_block_threshold(self):
        self.trial()
        self.readings["dev-blk"] = temps(76.4)
        sent = self.poll_until(300)
        self.assertEqual(list(sent), [110])
        subject, body = sent[110][0]
        self.assertIn("Test Block Surface", subject)
        self.assertIn("at or above 76°F", subject)
        self.assertIn("block surface", body)

    def test_unmarked_sensor_is_room_air(self):
        self.exec("UPDATE govee_devices SET role=NULL WHERE device_id='dev-blk'")
        self.trial()
        self.readings["dev-blk"] = temps(75.5)
        self.assertEqual(list(self.poll_until(300)), [110])


class TestParse(ExtraHighBase):
    def test_parse(self):
        p = mushroom_app._parse_extra_high
        self.assertEqual(p("", ""), (None, None, None))
        self.assertEqual(p(" ", "120"), (None, None, None))
        self.assertEqual(p("75", "120"), (75.0, 120, None))
        self.assertEqual(p("75.5", ""), (75.5, mushroom_app.ALERT_WINDOW_MIN, None))
        for f, m in (("abc", ""), ("200", ""), ("75", "10"), ("75", "2000"), ("75", "1.5")):
            with self.subTest(f=f, m=m):
                thr, mins, err = p(f, m)
                self.assertIsNone(thr)
                self.assertTrue(err)

    def test_bad_stored_value_is_off(self):
        self.exec("INSERT INTO app_settings (key, value) VALUES (?, 'warm')",
                  (f"extra_high_f:{INCUBATOR_ID}:air",))
        self.readings["dev-air"] = temps(75.5)
        self.readings["dev-blk"] = temps(73.0)
        self.assertEqual(self.poll_until(200), {})


class TestPages(ExtraHighBase):
    def settings(self):
        return dict(query(self.db, "SELECT key, value FROM app_settings "
                                   "WHERE key LIKE 'extra_high_%'"))

    def test_save_and_turn_off(self):
        html = self.client.get("/settings/alerts").get_data(as_text=True)
        self.assertIn("Extra high-temperature alerts", html)
        self.assertIn(f'name="extra_high_f:{INCUBATOR_ID}:block"', html)
        self.assertIn("Block surface: Test Block Surface", html)
        r = self.client.post("/settings/alerts", data={
            "action": "extra_high_save",
            f"extra_high_f:{INCUBATOR_ID}:air": "75", f"extra_high_min:{INCUBATOR_ID}:air": "120",
            f"extra_high_f:{INCUBATOR_ID}:block": "76", f"extra_high_min:{INCUBATOR_ID}:block": "120",
            "extra_high_f:1:air": "", "extra_high_min:1:air": ""})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(self.settings(), {
            f"extra_high_f:{INCUBATOR_ID}:air": "75", f"extra_high_min:{INCUBATOR_ID}:air": "120",
            f"extra_high_f:{INCUBATOR_ID}:block": "76",
            f"extra_high_min:{INCUBATOR_ID}:block": "120"})
        html = self.client.get("/settings/alerts").get_data(as_text=True)
        self.assertIn("Turn all off", html)
        # blank one field = that one off
        self.client.post("/settings/alerts", data={
            "action": "extra_high_save", f"extra_high_f:{INCUBATOR_ID}:air": "",
            f"extra_high_min:{INCUBATOR_ID}:air": "120"})
        self.assertNotIn(f"extra_high_f:{INCUBATOR_ID}:air", self.settings())
        self.assertIn(f"extra_high_f:{INCUBATOR_ID}:block", self.settings())
        self.client.post("/settings/alerts", data={"action": "extra_high_off"})
        self.assertEqual(self.settings(), {})

    def test_invalid_input_not_saved(self):
        self.client.post("/settings/alerts", data={
            "action": "extra_high_save", f"extra_high_f:{INCUBATOR_ID}:air": "hot",
            f"extra_high_min:{INCUBATOR_ID}:air": "120"})
        self.assertEqual(self.settings(), {})

    def test_govee_page_sets_placement_for_sensors_only(self):
        self.exec("INSERT INTO govee_devices (device_id, sku, device_name, device_type, role) "
                  "VALUES ('dev-light', 'H6008', 'Test Light', 'light', 'light')")
        html = self.client.get("/env/govee").get_data(as_text=True)
        self.assertIn('name="role_dev-air"', html)
        self.assertNotIn('name="role_dev-light"', html)
        self.client.post("/env/govee", data={
            "action": "save",
            "chamber_dev-air": str(INCUBATOR_ID), "enabled_dev-air": "1",
            "role_dev-air": "block_surface",
            "chamber_dev-blk": str(INCUBATOR_ID), "enabled_dev-blk": "1", "role_dev-blk": "",
            "chamber_dev-light": "", "role_dev-light": "block_surface"})
        roles = dict(query(self.db, "SELECT device_id, role FROM govee_devices"))
        self.assertEqual(roles, {"dev-air": "block_surface", "dev-blk": None,
                                 "dev-light": "light"})
