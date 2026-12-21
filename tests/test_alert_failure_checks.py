"""B-029: environment alerts catch a failed sensor or hardware, not control swings.

Every test drives the real Govee poll (govee_sync_all) on a temp DB with a fake
clock and a fake Govee API, one poll every 10 minutes, so the tests exercise
what the scheduler does. ntfy / email are always mocked. Species, chambers,
sensors and readings are made up.
"""
import math
import sqlite3
from datetime import datetime, timedelta
from unittest import mock

from species_targets import clear_species_db_cache
from tests.helpers import query
from tests.test_quick_entry import INCUBATOR_ID, QuickEntryBase, mushroom_app

START = datetime(2026, 1, 5, 6, 0, 0)
POLL = timedelta(minutes=10)


class Clock:
    now = START


class FakeDateTime(datetime):
    @classmethod
    def now(cls, tz=None):
        return Clock.now


def settings(key, default=None):
    return "1" if key == "alert_enabled" else default


def swing_rh(minutes, lo=70.0, hi=89.0, period=60.0, phase=0.0):
    """Closed-loop humidifier: RH cycles lo..hi once per period (minutes)."""
    mid, amp = (lo + hi) / 2, (hi - lo) / 2
    return round(mid + amp * math.cos(2 * math.pi * (minutes + phase) / period), 1)


def wobble_temp(minutes):
    """A healthy temperature: never the exact same value for long."""
    return round(70.0 + 0.6 * math.sin(2 * math.pi * minutes / 47.0), 1)


class PollBase(QuickEntryBase):
    WITH_INCUBATOR = True

    def setUp(self):
        super().setUp()
        clear_species_db_cache()
        self.addCleanup(clear_species_db_cache)
        conn = sqlite3.connect(self.db)
        # fruiting 60-80 F / 85-95 %; colonizing 70-75 F
        conn.execute(
            "INSERT INTO species_db (id, common_name, fruiting_temp_lo_f, fruiting_temp_hi_f, "
            "humidity_lo_rh, humidity_hi_rh, colonization_temp_lo_f, colonization_temp_hi_f) "
            "VALUES (1, 'Test Pearl', 60, 80, 85, 95, 70, 75)")
        conn.commit(); conn.close()
        Clock.now = START
        if hasattr(mushroom_app, "_reset_poll_clock"):
            mushroom_app._reset_poll_clock()
        self.readings = {}          # device_id -> fn(minutes) -> dict, or raises
        for p in (mock.patch.object(mushroom_app, "_get_app_setting", side_effect=settings),
                  mock.patch.object(mushroom_app, "_send_ntfy_alert", return_value=True),
                  mock.patch.object(mushroom_app, "_send_alert_email", return_value=True),
                  mock.patch.object(mushroom_app, "datetime", FakeDateTime),
                  mock.patch.object(mushroom_app, "_get_govee_key", lambda: "test-key"),
                  mock.patch.object(mushroom_app, "_govee_get_state", side_effect=self._state)):
            p.start()
            self.addCleanup(p.stop)

    def _state(self, key, device_id, sku):
        minutes = (Clock.now - START).total_seconds() / 60
        return dict(self.readings[device_id](minutes))

    def add_device(self, device_id, chamber_id, name=None, enabled=1, is_ambient=0,
                   last_synced=None):
        conn = sqlite3.connect(self.db)
        conn.execute("INSERT INTO govee_devices (device_id, sku, device_name, chamber_id, "
                     "is_ambient, enabled, last_synced) VALUES (?, 'H5179', ?, ?, ?, ?, ?)",
                     (device_id, name or f"Test {device_id}", chamber_id, is_ambient, enabled,
                      last_synced))
        conn.commit(); conn.close()

    def fruiting_block(self, chamber_id=1):
        return self.add_batch(f"TP-{chamber_id:03d}", species="Test Pearl", status="fruiting",
                              chamber_id=chamber_id)

    def poll_until(self, minutes, gap_before=None):
        """Poll every 10 min until START + minutes; returns {minute: [sent subjects]}."""
        sent = {}
        if gap_before is not None:
            Clock.now += gap_before
        while (Clock.now - START) <= timedelta(minutes=minutes):
            before = mushroom_app._send_ntfy_alert.call_count
            mushroom_app.govee_sync_all()
            if hasattr(mushroom_app, "_watchdog_tick"):
                mushroom_app._watchdog_tick(Clock.now)    # the watchdog thread, every poll
            calls = mushroom_app._send_ntfy_alert.call_args_list[before:]
            if calls:
                sent[int((Clock.now - START).total_seconds() // 60)] = [c[0] for c in calls]
            Clock.now += POLL
        return sent

    def elapsed(self):
        return int((Clock.now - START).total_seconds() // 60)

    def sent_count(self):
        return mushroom_app._send_ntfy_alert.call_count


class TestMT1ControlSwing(PollBase):
    """The live MT-1 case: a working humidifier cycles RH 70-89 % hourly
    against 85-95 %. That is control, not a failure: no alert."""

    def setUp(self):
        super().setUp()
        self.fruiting_block(1)
        self.add_device("dev-h", 1, name="Test Hygrometer")

    def test_hourly_swing_never_alerts(self):
        for phase in (0, 5, 15, 30, 45):
            with self.subTest(phase=phase):
                self.readings["dev-h"] = lambda m, ph=phase: {
                    "temp_f": wobble_temp(m), "humidity_rh": swing_rh(m, phase=ph)}
                sent = self.poll_until(self.elapsed() + 6 * 60)
                self.assertEqual(sent, {}, f"control swing alerted: {sent}")

    def test_humidifier_failure_alerts_within_100_min(self):
        fail_at = 180          # minutes after START: humidifier dies, RH sinks to ~60 %

        def rh(m):
            if m < fail_at:
                return swing_rh(m)
            floor = 60.0 + 0.4 * math.sin(m / 7.0)          # a live sensor still wobbles
            return round(max(floor, swing_rh(fail_at) - 1.0 * (m - fail_at)), 1)

        self.readings["dev-h"] = lambda m: {"temp_f": wobble_temp(m), "humidity_rh": rh(m)}
        sent = self.poll_until(fail_at + 150)
        self.assertEqual(len(sent), 1, sent)
        (minute, subjects), = sent.items()
        self.assertGreater(minute, fail_at)
        self.assertLessEqual(minute, fail_at + 100)
        text = " ".join(str(a) for a in subjects[0])
        for word in ("Test Tent A", "Test Hygrometer", "umidity"):
            self.assertIn(word, text)



def healthy(m):
    return {"temp_f": wobble_temp(m), "humidity_rh": swing_rh(m)}


def dry(m):
    """Humidifier dead from the first reading: ~60 %, still wobbling."""
    return {"temp_f": wobble_temp(m), "humidity_rh": round(60.0 + 0.4 * math.sin(m / 7.0), 1)}


class TestWindowCheck(PollBase):
    """Check 1: out of range for the whole ALERT_WINDOW_MIN window."""

    def setUp(self):
        super().setUp()
        self.fruiting_block(1)
        self.add_device("dev-h", 1, name="Test Hygrometer")

    def test_constants(self):
        self.assertEqual(mushroom_app.ALERT_WINDOW_MIN, 90)
        self.assertEqual(mushroom_app.SENSOR_QUIET_MIN, 30)
        self.assertEqual(mushroom_app.SENSOR_STUCK_MIN, 120)

    def test_window_not_full_no_alert(self):
        # a new sensor reads 60 % from its first poll: nothing until the window
        # is covered (9 readings, oldest 80 min old), then exactly one alert
        self.readings["dev-h"] = dry
        self.assertEqual(self.poll_until(70), {})
        row = query(self.db, "SELECT streak, alerted, detail FROM env_alert_sensor_state "
                             "WHERE sensor_key='dev-h' AND parameter='humidity'")[0]
        self.assertEqual(row[:2], (0, 0))
        self.assertTrue(row[2].startswith("waiting"), row[2])
        sent = self.poll_until(200)
        self.assertEqual(list(sent), [80])
        self.assertIn("Humidity LOW", sent[80][0][0])
        self.assertIn("out of range for the whole window", sent[80][0][1])

    def test_sparse_window_no_alert(self):
        # every other poll fails: 4-5 readings per window is not enough to judge
        self.readings["dev-h"] = lambda m: dry(m) if int(m) % 20 == 0 else (_ for _ in ()).throw(
            OSError("timeout"))
        self.assertEqual(self.poll_until(300), {})

    def test_high_alert_when_window_minimum_above_range(self):
        self.readings["dev-h"] = lambda m: {"temp_f": round(84.0 + 0.3 * math.sin(m / 5), 1),
                                            "humidity_rh": swing_rh(m)}
        sent = self.poll_until(150)
        self.assertEqual(list(sent), [80])
        self.assertIn("Temperature HIGH", sent[80][0][0])
        self.assertIn("above 60-80", sent[80][0][1])

    def test_alerts_once_resets_and_alerts_again(self):
        self.readings["dev-h"] = dry
        self.assertEqual(list(self.poll_until(240)), [80])
        self.readings["dev-h"] = healthy                # fixed: first >= 85 % at 300,
        self.assertEqual(self.poll_until(340), {})      # then clear past the 30-min hold
        self.assertEqual(query(self.db, "SELECT streak, alerted FROM env_alert_sensor_state "
                                        "WHERE sensor_key='dev-h' AND parameter='humidity'"),
                         [(0, 0)])
        self.readings["dev-h"] = dry                    # fails again: one new alert
        sent = self.poll_until(500)
        self.assertEqual(len(sent), 1, sent)

    def test_other_sensor_in_chamber_judged_on_its_own(self):
        self.add_device("dev-g", 1, name="Test Good Sensor")
        self.readings.update({"dev-h": dry, "dev-g": healthy})
        sent = self.poll_until(200)
        self.assertEqual(len(sent), 1)
        self.assertIn("Test Hygrometer", sent[80][0][0])
        self.assertEqual(query(self.db, "SELECT COUNT(*) FROM environment_logs "
                                        "WHERE sensor_key='dev-g'")[0][0], 21)

    def test_manual_reading_does_not_enter_sensor_window(self):
        # a handheld reading in range (no sensor_key) must not hide a dead humidifier
        self.readings["dev-h"] = dry
        self.poll_until(40)
        conn = sqlite3.connect(self.db)
        conn.execute("INSERT INTO environment_logs (chamber_id, logged_at, temp_f, humidity_rh) "
                     "VALUES (1, ?, 70.0, 90.0)", ((START + timedelta(minutes=45)).strftime(
                         "%Y-%m-%d %H:%M:%S"),))
        conn.commit(); conn.close()
        self.assertEqual(list(self.poll_until(200)), [80])

    def test_no_active_blocks_no_alert(self):
        self.sql_exec("UPDATE batches SET status='done'")
        self.readings["dev-h"] = dry
        self.assertEqual(self.poll_until(300), {})

    def sql_exec(self, statement):
        conn = sqlite3.connect(self.db)
        conn.execute(statement)
        conn.commit(); conn.close()


class TestIncubatorMargin(PollBase):
    """B-023 rule kept: incubation uses colonizing 70-75 F widened by 2 F."""

    def setUp(self):
        super().setUp()
        self.add_batch("TP-009", species="Test Pearl", status="colonizing",
                       chamber_id=1, colonization_chamber_id=INCUBATOR_ID)
        self.add_device("dev-i", INCUBATOR_ID, name="Test Incubator Probe")

    def temps(self, base):
        return lambda m: {"temp_f": round(base + 0.3 * math.sin(m / 6), 1), "humidity_rh": 40.0 +
                          (int(m) // 10) % 3}

    def test_inside_margin_no_alert(self):
        self.readings["dev-i"] = self.temps(68.5)   # below 70, above 68
        self.assertEqual(self.poll_until(300), {})

    def test_outside_margin_alerts(self):
        self.readings["dev-i"] = self.temps(67.0)   # below 68 the whole window
        sent = self.poll_until(200)
        self.assertEqual(list(sent), [80])
        self.assertIn("Temperature LOW", sent[80][0][0])
        self.assertIn("below 68-77", sent[80][0][1])

    def test_incubator_humidity_not_range_checked(self):
        self.readings["dev-i"] = lambda m: {"temp_f": wobble_temp(m) + 1.5,
                                            "humidity_rh": 40.0 + (int(m) // 10) % 3}
        self.assertEqual(self.poll_until(300), {})


class TestQuietSensor(PollBase):
    """Check 2: no reading for SENSOR_QUIET_MIN while the poller is running.
    A second, healthy sensor keeps the poll succeeding (else see TestOutage)."""

    def setUp(self):
        super().setUp()
        self.fruiting_block(1)
        self.add_device("dev-h", 1, name="Test Hygrometer")
        self.add_device("dev-g", 1, name="Test Good Sensor")
        self.readings["dev-g"] = healthy
        self.alive = True
        self.readings["dev-h"] = lambda m: healthy(m) if self.alive else (_ for _ in ()).throw(
            OSError("device offline"))

    def test_quiet_alerts_once_per_outage(self):
        self.poll_until(60)
        self.alive = False                             # last reading at 60
        sent = self.poll_until(240)
        self.assertEqual(list(sent), [90])
        self.assertIn("sensor quiet", sent[90][0][0])
        self.assertIn("Test Tent A (Test Hygrometer)", sent[90][0][0])
        self.assertIn("no reading for 30 min", sent[90][0][1])
        self.alive = True                              # back: resets, no note
        self.assertEqual(self.poll_until(300), {})
        self.assertEqual(query(self.db, "SELECT streak, alerted FROM env_alert_sensor_state "
                                        "WHERE sensor_key='dev-h' AND parameter='quiet'"), [(0, 0)])
        self.alive = False                             # a second outage alerts again
        self.assertEqual(list(self.poll_until(400)), [330])

    def test_not_while_app_was_down(self):
        self.poll_until(60)
        # app stopped for 3 hours, sensor fine: restart polls see an old
        # last_synced only until the first new reading
        self.assertEqual(self.poll_until(60 + 180 + 60, gap_before=timedelta(hours=3)), {})

    def test_after_restart_quiet_counts_from_restart(self):
        self.poll_until(60)
        self.alive = False
        Clock.now += timedelta(hours=3)                # app down, then sensor still dead
        restart = self.elapsed()
        sent = self.poll_until(restart + 120)
        self.assertEqual(list(sent), [restart + 30])

    def test_whole_poll_down_one_summary_no_quiet(self):
        # no API key: the poller does not run, no sensor is judged quiet; the
        # watchdog sends one "no sensors reporting" summary
        self.poll_until(60)
        with mock.patch.object(mushroom_app, "_get_govee_key", lambda: None):
            sent = self.poll_until(300)
        self.assertEqual(list(sent), [90])
        self.assertEqual(sent[90][0][0], "Alert: no sensors reporting")

    def test_disabled_ambient_unmapped_stay_quiet(self):
        old = "2026-01-01 00:00:00"
        self.add_device("dev-off", 1, enabled=0, last_synced=old)
        self.add_device("dev-amb", None, is_ambient=1, last_synced=old)
        self.add_device("dev-loose", None, last_synced=old)
        self.add_device("dev-new", 1, last_synced=None)    # never reported: not a climate sensor
        self.readings.update({"dev-amb": lambda m: (_ for _ in ()).throw(OSError("x")),
                              "dev-loose": lambda m: (_ for _ in ()).throw(OSError("x")),
                              "dev-new": lambda m: {}})
        self.assertEqual(self.poll_until(300), {})
        self.assertEqual(query(self.db, "SELECT DISTINCT sensor_key FROM env_alert_sensor_state "
                                        "WHERE parameter='quiet' ORDER BY sensor_key"),
                         [("dev-g",), ("dev-h",)])


class TestStuckAndImpossible(PollBase):
    """Check 3: the exact same value for SENSOR_STUCK_MIN, or an impossible value."""

    def setUp(self):
        super().setUp()
        self.fruiting_block(1)
        self.add_device("dev-h", 1, name="Test Hygrometer")

    def test_stuck_value_alerts(self):
        self.readings["dev-h"] = lambda m: {"temp_f": wobble_temp(m), "humidity_rh": 88.0}
        sent = self.poll_until(300)
        self.assertEqual(list(sent), [110])            # 12 readings, 110 min apart
        self.assertIn("Humidity sensor stuck", sent[110][0][0])
        self.assertIn("exactly 88.0%", sent[110][0][1])

    def test_value_changing_once_is_not_stuck(self):
        self.readings["dev-h"] = lambda m: {"temp_f": wobble_temp(m),
                                            "humidity_rh": 88.0 if m < 100 else 88.1}
        self.assertEqual(self.poll_until(200), {})

    def test_zero_humidity_is_stored_and_alerts_at_once(self):
        self.readings["dev-h"] = lambda m: {"temp_f": wobble_temp(m),
                                            "humidity_rh": 0.0 if m >= 30 else swing_rh(m)}
        sent = self.poll_until(120)
        self.assertEqual(list(sent), [30])
        self.assertIn("Humidity impossible reading", sent[30][0][0])
        self.assertIn("read 0.0%", sent[30][0][1])
        self.assertIn("Check: impossible value", sent[30][0][1])
        # stored, not dropped: a row per poll, humidity NULL, raw value in notes
        rows = query(self.db, "SELECT humidity_rh, notes FROM environment_logs "
                              "WHERE sensor_key='dev-h' AND logged_at >= ? ORDER BY logged_at",
                     ((START + timedelta(minutes=30)).strftime("%Y-%m-%d %H:%M:%S"),))
        self.assertEqual(len(rows), 10)
        self.assertTrue(all(r[0] is None and "humidity_rh=0.0" in r[1] for r in rows), rows)
        # no stuck or range alert from the zeros, and the pages still render
        self.assertEqual(self.sent_count(), 1)
        self.assertEqual(self.client.get("/?chamber_id=1").status_code, 200)
        self.assertEqual(self.client.get("/env/history?chamber_id=1").status_code, 200)

    def test_single_100_percent_does_not_alert(self):
        self.readings["dev-h"] = lambda m: {"temp_f": wobble_temp(m),
                                            "humidity_rh": 100.0 if m == 30 else swing_rh(m)}
        self.assertEqual(self.poll_until(150), {})

    def test_two_100_percent_in_a_row_alert(self):
        self.assertEqual(mushroom_app.HUMIDITY_SATURATED_MIN, 20)
        self.readings["dev-h"] = lambda m: {"temp_f": wobble_temp(m),
                                            "humidity_rh": 100.0 if m >= 30 else swing_rh(m)}
        sent = self.poll_until(150)
        self.assertEqual(list(sent), [40])
        self.assertIn("Humidity impossible reading", sent[40][0][0])
        self.assertIn("100.0% for 20 min", sent[40][0][1])

    def test_impossible_temperature_alerts(self):
        for bad in (150.0, 10.0):
            with self.subTest(bad=bad):
                self.readings["dev-h"] = lambda m, b=bad: {"temp_f": b, "humidity_rh": swing_rh(m)}
                before = self.sent_count()
                self.poll_until(self.elapsed() + 20)
                self.assertEqual(self.sent_count() - before, 1)
                self.assertIn("Temperature impossible",
                              mushroom_app._send_ntfy_alert.call_args[0][0])
                self.readings["dev-h"] = healthy       # clear past the hold before the next case
                self.poll_until(self.elapsed() + mushroom_app.ALERT_CLEAR_HOLD_MIN + 10)

    def test_frozen_sensor_three_checks_one_message(self):
        # 110 min of one frozen reading already logged (no check ran on them), then
        # the next poll: stuck temp, stuck humidity and humidity LOW fire together
        conn = sqlite3.connect(self.db)
        conn.executemany(
            "INSERT INTO environment_logs (chamber_id, logged_at, temp_f, humidity_rh, sensor_key) "
            "VALUES (1, ?, 70.0, 70.0, 'dev-h')",
            [((START - timedelta(minutes=m)).strftime("%Y-%m-%d %H:%M:%S"),) for m in range(110, 9, -10)])
        conn.execute("UPDATE govee_devices SET last_synced=? WHERE device_id='dev-h'",
                     ((START - timedelta(minutes=10)).strftime("%Y-%m-%d %H:%M:%S"),))
        conn.commit(); conn.close()
        self.readings["dev-h"] = lambda m: {"temp_f": 70.0, "humidity_rh": 70.0}
        sent = self.poll_until(60)
        self.assertEqual(list(sent), [0])
        self.assertEqual(len(sent[0]), 1)                 # one message
        subject, body = sent[0][0]
        self.assertIn("3 problems", subject)
        for text in ("Humidity LOW", "Temperature sensor stuck", "Humidity sensor stuck"):
            self.assertIn(text, subject)
        self.assertEqual(body.count("Check:"), 3)
        self.assertEqual(query(self.db, "SELECT parameter FROM env_alert_sensor_state "
                                        "WHERE alerted=1 ORDER BY parameter"),
                         [("humidity",), ("stuck:humidity",), ("stuck:temp",)])

    def test_flapping_value_alerts_once_within_hold(self):
        self.assertEqual(mushroom_app.ALERT_CLEAR_HOLD_MIN, 30)
        # impossible temperature every other poll for 3 hours: one alert
        self.readings["dev-h"] = lambda m: {"temp_f": 150.0 if int(m) % 20 == 0 else wobble_temp(m),
                                            "humidity_rh": swing_rh(m)}
        sent = self.poll_until(180)
        self.assertEqual(list(sent), [0])
        # clear for longer than the hold, then it fails again: a new alert
        self.readings["dev-h"] = healthy
        self.poll_until(230)
        self.readings["dev-h"] = lambda m: {"temp_f": 150.0, "humidity_rh": swing_rh(m)}
        self.assertEqual(list(self.poll_until(260)), [240])

    def test_plausible_limits(self):
        p = mushroom_app._plausible
        self.assertFalse(p("humidity", 0.0)); self.assertFalse(p("humidity", 100.0))
        self.assertTrue(p("humidity", 0.1)); self.assertTrue(p("humidity", 99.9))
        self.assertTrue(p("temp", 20.0)); self.assertTrue(p("temp", 120.0))
        self.assertFalse(p("temp", 19.9)); self.assertFalse(p("temp", 120.1))


class TestRetry(PollBase):
    """B-023 kept: an undelivered alert is retried on the next poll, once per poll."""

    def setUp(self):
        super().setUp()
        self.fruiting_block(1)
        self.add_device("dev-h", 1, name="Test Hygrometer")
        self.readings["dev-h"] = dry

    def test_failed_send_retries_until_delivered(self):
        mushroom_app._send_ntfy_alert.side_effect = RuntimeError("network down")
        mushroom_app._send_alert_email.return_value = False
        with self.assertLogs("mushroom_app", level="ERROR") as logs:
            self.poll_until(100)                        # due at 80: tries at 80, 90, 100
        self.assertTrue(any("not delivered" in m for m in logs.output), logs.output)
        self.assertEqual(mushroom_app._send_ntfy_alert.call_count, 3)
        self.assertEqual(query(self.db, "SELECT alerted FROM env_alert_sensor_state "
                                        "WHERE sensor_key='dev-h' AND parameter='humidity'"),
                         [(0,)])
        mushroom_app._send_ntfy_alert.side_effect = None
        mushroom_app._send_ntfy_alert.return_value = True
        self.poll_until(200)
        self.assertEqual(mushroom_app._send_ntfy_alert.call_count, 4)
        self.assertEqual(query(self.db, "SELECT alerted FROM env_alert_sensor_state "
                                        "WHERE sensor_key='dev-h' AND parameter='humidity'"),
                         [(1,)])

    def test_quiet_alert_retries_too(self):
        self.add_device("dev-g", 1, name="Test Good Sensor")
        self.readings["dev-g"] = healthy
        self.readings["dev-h"] = healthy
        self.poll_until(20)
        self.readings["dev-h"] = lambda m: (_ for _ in ()).throw(OSError("offline"))
        mushroom_app._send_ntfy_alert.return_value = False
        mushroom_app._send_alert_email.return_value = False
        with self.assertLogs("mushroom_app", level="ERROR"):
            self.poll_until(60)                         # due at 50: tries at 50, 60
        self.assertEqual(mushroom_app._send_ntfy_alert.call_count, 2)
        mushroom_app._send_alert_email.return_value = True
        self.poll_until(100)
        self.assertEqual(mushroom_app._send_alert_email.call_count, 3)
        self.assertEqual(mushroom_app._send_ntfy_alert.call_count, 3)   # then quiet


class TestSettingsPage(PollBase):
    def test_page_shows_checks_per_sensor(self):
        self.fruiting_block(1)
        self.add_device("dev-h", 1, name="Test Hygrometer")
        self.readings["dev-h"] = dry
        self.poll_until(90)
        with mock.patch.object(mushroom_app, "_get_app_setting", side_effect=settings):
            html = self.client.get("/settings/alerts").get_data(as_text=True)
        for text in ("Test Hygrometer", "Out of range (window)", "Sensor stuck",
                     "Impossible value", "Sensor quiet", "alert sent", "waiting for data"):
            self.assertIn(text, html)



class TestOutage(PollBase):
    """Govee or network down: one summary, no per-sensor quiet alerts."""

    def setUp(self):
        super().setUp()
        self.fruiting_block(1)
        self.fruiting_block(2)
        self.cloud_up = True
        for did, ch in (("dev-a", 1), ("dev-b", 1), ("dev-c", 2)):
            self.add_device(did, ch, name=f"Test Sensor {did[-1].upper()}")
            self.readings[did] = lambda m: healthy(m) if self.cloud_up else (_ for _ in ()).throw(
                OSError("cloud unreachable"))

    def test_three_sensors_silent_send_one_summary(self):
        self.poll_until(60)
        self.cloud_up = False                          # last readings at 60
        sent = self.poll_until(300)
        self.assertEqual(list(sent), [90])
        self.assertEqual(len(sent[90]), 1)
        subject, body = sent[90][0]
        self.assertEqual(subject, "Alert: no sensors reporting")
        self.assertIn("Govee, the network or the app's poller may be down", body)
        for name in ("Test Sensor A", "Test Sensor B", "Test Sensor C"):
            self.assertIn(name, body)
        self.assertEqual(query(self.db, "SELECT COUNT(*) FROM env_alert_sensor_state "
                                        "WHERE parameter='quiet' AND alerted=1")[0][0], 0)
        self.cloud_up = True                           # back: nothing more is sent
        self.assertEqual(self.poll_until(400), {})

    def test_api_error_for_whole_poll_sends_summary(self):
        self.poll_until(30)
        with mock.patch.object(mushroom_app, "_govee_get_state",
                               side_effect=RuntimeError("HTTP 500")):
            sent = self.poll_until(200)
        self.assertEqual([s[0][0] for s in sent.values()], ["Alert: no sensors reporting"])

    def test_one_sensor_down_others_up_is_per_sensor(self):
        self.poll_until(30)
        self.readings["dev-c"] = lambda m: (_ for _ in ()).throw(OSError("battery"))
        sent = self.poll_until(200)
        self.assertEqual(len(sent), 1)
        self.assertIn("Test Sensor C) sensor quiet", list(sent.values())[0][0][0])


class TestWatchdog(PollBase):
    """Dead poller: the watchdog alerts on its own when no poll succeeds."""

    def setUp(self):
        super().setUp()
        self.fruiting_block(1)
        self.add_device("dev-h", 1, name="Test Hygrometer")
        self.readings["dev-h"] = healthy
        # has reported before (a climate sensor), then the app starts
        conn = sqlite3.connect(self.db)
        conn.execute("UPDATE govee_devices SET last_synced='2026-01-04 23:00:00'")
        conn.commit(); conn.close()
        mushroom_app._reset_poll_health(started=START)  # app start-up

    def tick_until(self, minutes):
        """The watchdog thread looking once a minute, no poll running."""
        sent = {}
        while self.elapsed() <= minutes:
            if mushroom_app._watchdog_tick(Clock.now):
                sent[self.elapsed()] = mushroom_app._send_ntfy_alert.call_args[0]
            Clock.now += timedelta(minutes=1)
        return sent

    def test_poll_thread_dead_from_start(self):
        sent = self.tick_until(120)
        self.assertEqual(list(sent), [30])             # never in the first 30 min
        self.assertEqual(sent[30][0], "Alert: no sensors reporting")
        self.assertIn("no successful poll since the app started", sent[30][1])

    def test_poll_thread_dies_while_app_up(self):
        self.poll_until(60)                            # polls at 0..60 succeed
        self.assertEqual(self.sent_count(), 0)
        sent = self.tick_until(240)                    # poll thread gone
        self.assertEqual(list(sent), [90])
        self.assertIn("last successful poll", sent[90][1])
        self.assertEqual(self.sent_count(), 1)

    def test_resets_when_polls_succeed_again(self):
        self.tick_until(40)
        self.assertEqual(self.sent_count(), 1)
        self.poll_until(self.elapsed() + 40)           # polls back, past the hold
        self.assertFalse(mushroom_app._POLL_HEALTH["alerted"])
        start = self.elapsed()
        sent = self.tick_until(start + 60)             # dies again
        self.assertEqual(len(sent), 1)

    def test_no_alert_after_pc_sleep(self):
        self.poll_until(60)
        Clock.now += timedelta(hours=5)                # watchdog frozen with the PC
        self.assertEqual(self.tick_until(self.elapsed() + 20), {})

    def test_failed_send_retried_once_per_poll_interval(self):
        mushroom_app._send_ntfy_alert.return_value = False
        mushroom_app._send_alert_email.return_value = False
        self.tick_until(55)                            # due at 30: tries at 30, 40, 50
        self.assertEqual(mushroom_app._send_ntfy_alert.call_count, 3)

    def test_alerts_disabled_sends_nothing(self):
        with mock.patch.object(mushroom_app, "_get_app_setting", return_value="0"):
            self.assertEqual(self.tick_until(120), {})

    def test_thread_starts_once_and_never_at_import(self):
        self.assertIsNone(mushroom_app._WATCHDOG["thread"])   # importing started nothing
        with mock.patch.object(mushroom_app, "WATCHDOG_INTERVAL_SEC", 3600):
            first = mushroom_app.start_poll_watchdog()
            self.addCleanup(lambda: (mushroom_app._WATCHDOG["stop"].set(), first.join(5),
                                     mushroom_app._WATCHDOG.update(thread=None, stop=None)))
            second = mushroom_app.start_poll_watchdog()
        self.assertIs(first, second)
        self.assertTrue(first.is_alive())
        self.assertEqual([t.name for t in __import__("threading").enumerate()].count("poll-watchdog"), 1)

    def test_start_background_jobs_starts_watchdog(self):
        import sys
        import types
        fake = types.ModuleType("mushroom_agent")
        fake.init_scheduler = lambda app: None
        started = []
        with mock.patch.dict(sys.modules, {"mushroom_agent": fake}), \
             mock.patch.object(mushroom_app, "start_poll_watchdog", lambda: started.append(1)):
            mushroom_app.start_background_jobs()
            mushroom_app.start_background_jobs()
        self.assertEqual(started, [1, 1])              # start_poll_watchdog itself is idempotent


if __name__ == "__main__":
    import unittest
    unittest.main()
