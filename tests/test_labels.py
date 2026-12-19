"""Tests for printable labels (B-026): qr_encode.py and labels.py on a temp DB.
All data here is made up; IP addresses are from the documentation ranges
(RFC 5737)."""
import io
import os
import re
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image, ImageDraw

from tests.helpers import query
from tests.test_quick_entry import INCUBATOR_ID, QuickEntryBase

import labels
import mushroom_app
import qr_encode

BASE = "http://192.0.2.10:5000"


# ── Independent QR decoder (test-only; shares no code with qr_encode) ─────────

_GF_EXP, _GF_LOG = [0] * 512, [0] * 256
_v = 1
for _k in range(255):
    _GF_EXP[_k], _GF_LOG[_v] = _v, _k
    _v = (_v << 1) ^ (0x11D if _v & 0x80 else 0)
for _k in range(255, 512):
    _GF_EXP[_k] = _GF_EXP[_k - 255]

# ISO/IEC 18004 table 9, level M: (EC codewords per block, [(blocks, data codewords)])
_M_BLOCKS = {1: (10, [(1, 16)]), 2: (16, [(1, 28)]), 3: (26, [(1, 44)]), 4: (18, [(2, 32)]),
             5: (24, [(2, 43)]), 6: (16, [(4, 27)]), 7: (18, [(4, 31)]),
             8: (22, [(2, 38), (2, 39)]), 9: (22, [(3, 36), (2, 37)]),
             10: (26, [(4, 43), (1, 44)])}
_ALIGN_POS = {1: [], 2: [6, 18], 3: [6, 22], 4: [6, 26], 5: [6, 30], 6: [6, 34],
              7: [6, 22, 38], 8: [6, 24, 42], 9: [6, 26, 46], 10: [6, 28, 50]}


def _gf_mul(a, b):
    return 0 if 0 in (a, b) else _GF_EXP[_GF_LOG[a] + _GF_LOG[b]]


def _bch_format(data5):
    v = data5 << 10
    for bit in range(14, 9, -1):
        if v & (1 << bit):
            v ^= 0b10100110111 << (bit - 10)
    return ((data5 << 10) | v) ^ 0b101010000010010


def decode_qr(m):
    """Decode a byte-mode QR matrix; asserts structure, format BCH and RS."""
    n = len(m)
    assert all(len(row) == n for row in m) and (n - 17) % 4 == 0
    ver = (n - 17) // 4
    finder = [[r in (0, 6) or c in (0, 6) or (2 <= r <= 4 and 2 <= c <= 4) for c in range(7)]
              for r in range(7)]
    for r0, c0 in ((0, 0), (0, n - 7), (n - 7, 0)):
        assert [[m[r0 + r][c0 + c] for c in range(7)] for r in range(7)] == finder, "finder"
    for i in range(8, n - 8):
        assert m[6][i] == (i % 2 == 0) and m[i][6] == (i % 2 == 0), "timing"
    assert m[n - 8][8], "dark module"

    # Format: copy 1 around the top-left finder, copy 2 split top-right / bottom-left.
    pos1 = [(r, 8) for r in (0, 1, 2, 3, 4, 5, 7, 8)] + [(8, c) for c in (7, 5, 4, 3, 2, 1, 0)]
    pos2 = [(8, n - 1 - i) for i in range(8)] + [(n - 7 + i, 8) for i in range(7)]
    read = lambda pos: sum(int(m[r][c]) << i for i, (r, c) in enumerate(pos))
    f1, f2 = read(pos1), read(pos2)
    assert f1 == f2, "format copies differ"
    matches = [d for d in range(32) if _bch_format(d) == f1]
    assert len(matches) == 1, "format BCH"
    ecl, mask = matches[0] >> 3, matches[0] & 7
    assert ecl == 0, "not level M"

    func = [[False] * n for _ in range(n)]

    def mark(r, c, h, w):
        for rr in range(max(r, 0), min(r + h, n)):
            for cc in range(max(c, 0), min(c + w, n)):
                func[rr][cc] = True
    mark(0, 0, 9, 9); mark(0, n - 8, 9, 8); mark(n - 8, 0, 8, 9)   # finders, separators, format
    mark(6, 0, 1, n); mark(0, 6, n, 1)
    p = _ALIGN_POS[ver]
    for r in p:
        for c in p:
            if not ((r == 6 and c == 6) or (r == 6 and c == p[-1]) or (r == p[-1] and c == 6)):
                mark(r - 2, c - 2, 5, 5)
    if ver >= 7:
        mark(0, n - 11, 6, 3); mark(n - 11, 0, 3, 6)

    masks = [lambda r, c: (r + c) % 2 == 0, lambda r, c: r % 2 == 0, lambda r, c: c % 3 == 0,
             lambda r, c: (r + c) % 3 == 0, lambda r, c: (r // 2 + c // 3) % 2 == 0,
             lambda r, c: r * c % 2 + r * c % 3 == 0,
             lambda r, c: (r * c % 2 + r * c % 3) % 2 == 0,
             lambda r, c: ((r + c) % 2 + r * c % 3) % 2 == 0]
    bits = []
    col, upward = n - 1, True
    while col > 0:
        if col == 6:
            col -= 1
        rows = range(n - 1, -1, -1) if upward else range(n)
        for r in rows:
            for c in (col, col - 1):
                if not func[r][c]:
                    bits.append(int(m[r][c] ^ masks[mask](r, c)))
        upward = not upward
        col -= 2
    words = [int("".join(map(str, bits[i:i + 8])), 2) for i in range(0, len(bits) - 7, 8)]

    ecc, groups = _M_BLOCKS[ver]
    sizes = [d for cnt, d in groups for _ in range(cnt)]
    data_blocks = [[] for _ in sizes]
    k = 0
    for i in range(max(sizes)):
        for b, size in enumerate(sizes):
            if i < size:
                data_blocks[b].append(words[k]); k += 1
    ec_blocks = [[] for _ in sizes]
    for i in range(ecc):
        for b in range(len(sizes)):
            ec_blocks[b].append(words[k]); k += 1
    for d, e in zip(data_blocks, ec_blocks):
        cw = d + e
        for i in range(ecc):                        # syndromes: c(a^i) == 0
            s = 0
            for byte in cw:
                s = _gf_mul(s, _GF_EXP[i]) ^ byte
            assert s == 0, "Reed-Solomon syndrome"

    data = [b for d in data_blocks for b in d]
    stream = "".join(f"{b:08b}" for b in data)
    assert stream[:4] == "0100", "not byte mode"
    nlen = 8 if ver < 10 else 16
    length = int(stream[4:4 + nlen], 2)
    start = 4 + nlen
    return bytes(int(stream[start + 8 * i:start + 8 * i + 8], 2) for i in range(length)).decode("utf-8")


def qr_from_label(img, dpi=labels.DPI):
    """Find and decode the QR on a rendered label (right edge, centred)."""
    w, h = img.size
    max_px = labels.mm_to_px(labels.QR_MAX_MM, dpi)
    q = labels.QR_QUIET_MODULES
    px = img.convert("L").load()
    for ver in range(1, qr_encode.MAX_VERSION + 1):
        mods = 17 + 4 * ver
        scale = max_px // (mods + 2 * q)
        size = (mods + 2 * q) * scale
        x0, y0 = w - size + q * scale, (h - size) // 2 + q * scale
        matrix = [[px[x0 + c * scale + scale // 2, y0 + r * scale + scale // 2] < 128
                   for c in range(mods)] for r in range(mods)]
        try:
            return decode_qr(matrix), (w - size, (h - size) // 2, size)
        except (AssertionError, ValueError, UnicodeDecodeError, IndexError):
            continue
    raise AssertionError("no QR code found on the label")


# ── QR encoder ────────────────────────────────────────────────────────────────

class TestQrEncoder(unittest.TestCase):
    def test_reed_solomon_reference_vector(self):
        # The well-known "HELLO WORLD" 1-M example: data codewords -> 10 EC codewords.
        data = [32, 91, 11, 120, 209, 114, 220, 77, 67, 64, 236, 17, 236, 17, 236, 17]
        self.assertEqual(qr_encode.rs_remainder(data, 10),
                         [196, 35, 39, 119, 235, 215, 231, 226, 93, 23])

    def test_format_and_version_bits_reference_values(self):
        self.assertEqual(format(qr_encode.format_bits(0), "015b"), "101010000010010")   # M, mask 0
        self.assertEqual(format(qr_encode.version_bits(7), "018b"), "000111110010010100")

    def test_capacities_level_m(self):
        self.assertEqual([qr_encode.byte_capacity(v) for v in range(1, 11)],
                         [14, 26, 42, 62, 84, 106, 122, 152, 180, 213])

    def test_round_trip_every_version_and_mask(self):
        for length in (1, 14, 15, 26, 40, 62, 84, 100, 122, 152, 180, 213):
            text = ("http://192.0.2.10:5000/batch/" + "7" * 300)[:length]
            for mask in (None, 0, 3, 7):
                with self.subTest(length=length, mask=mask):
                    self.assertEqual(decode_qr(qr_encode.encode(text, mask=mask)), text)

    def test_smallest_version_is_used(self):
        self.assertEqual(len(qr_encode.encode("x" * 14)), 21)        # version 1
        self.assertEqual(len(qr_encode.encode("x" * 15)), 25)        # version 2
        self.assertEqual(len(qr_encode.encode("x" * 213)), 57)       # version 10

    def test_too_long_is_refused(self):
        with self.assertRaises(ValueError):
            qr_encode.encode("x" * 214)

    def test_matches_reportlab_when_available(self):
        try:
            from reportlab.graphics.barcode import qrencoder as rq
        except ImportError:
            self.skipTest("reportlab not installed (optional cross-check)")
        for text in ("a", BASE + "/batch/99", BASE + "/grain-jars/1234/edit", "y" * 120, "w" * 200):
            for mask in range(8):
                ours = qr_encode.encode(text, mask=mask)
                ref = rq.QRCode((len(ours) - 17) // 4, rq.QRErrorCorrectLevel.M)
                ref.addData(rq.QR8bitByte(text))
                ref.makeImpl(False, mask)
                n = ref.getModuleCount()
                with self.subTest(text=text[:20], mask=mask):
                    self.assertEqual(ours, [[bool(ref.isDark(r, c)) for c in range(n)] for r in range(n)])


# ── Rendering ─────────────────────────────────────────────────────────────────

LONG_NAMES = ("Black Pearl King Oyster", "Lion's Mane Heat Tolerant",
              "Lion's Mane Heat Tolerant Black Pearl King Oyster Extra")


class TestRender(unittest.TestCase):
    def test_size_and_mode(self):
        img = labels.render_label("LP-007", "Lion's Pride", "2026-12-19", BASE + "/batch/99")
        self.assertEqual(img.size, (320, 240))       # 40 x 30 mm at 203 dpi
        self.assertEqual(img.mode, "1")
        self.assertEqual(set(img.convert("L").getdata()) <= {0, 255}, True)
        png = Image.open(io.BytesIO(labels.png_bytes(img)))
        self.assertEqual(png.mode, "1")
        self.assertEqual(round(png.info["dpi"][0]), labels.DPI)

    def test_300_dpi(self):
        img = labels.render_label("LP-007", "Lion's Pride", "2026-12-19", BASE + "/batch/99", dpi=300)
        self.assertEqual(img.size, (472, 354))
        self.assertEqual(qr_from_label(img, 300)[0], BASE + "/batch/99")

    def test_qr_on_label_decodes(self):
        for url in (BASE + "/batch/99", BASE + "/grain-jars/1234/edit", "http://198.51.100.7/slants/3"):
            img = labels.render_label("GJ-001", "Blue Oyster", "2026-12-19", url)
            text, (x, y, size) = qr_from_label(img)
            self.assertEqual(text, url)
            self.assertLessEqual(size, labels.mm_to_px(labels.QR_MAX_MM))
            self.assertGreaterEqual(size, labels.mm_to_px(15))

    def _assert_text_clear_of_qr(self, img, url):
        _, (x, y, size) = qr_from_label(img, labels.DPI)
        q = labels.QR_QUIET_MODULES * (size // (len(qr_encode.encode(url)) + 2 * labels.QR_QUIET_MODULES))
        px = img.convert("L").load()
        # Nothing dark in the QR's quiet zone (text never runs into it).
        for yy in range(y, y + size):
            for xx in list(range(x, x + q)) + list(range(x + size - q, x + size)):
                self.assertEqual(px[xx, yy], 255, (xx, yy))
        for xx in range(x, x + size):
            for yy in list(range(y, y + q)) + list(range(y + size - q, y + size)):
                self.assertEqual(px[xx, yy], 255, (xx, yy))
        # Nothing dark right of the text column above or below the QR either.
        for yy in list(range(0, y)) + list(range(y + size, img.height)):
            for xx in range(x, img.width):
                self.assertEqual(px[xx, yy], 255, (xx, yy))

    def test_long_species_names_fit(self):
        url = BASE + "/grain-jars/1234/edit"
        for name in LONG_NAMES:
            with self.subTest(name=name):
                img = labels.render_label("SHI0557-012", name, "2026-12-19", url)
                self._assert_text_clear_of_qr(img, url)

    def test_fit_species_wraps_within_box(self):
        draw = ImageDraw.Draw(Image.new("1", (320, 240), 1))
        load = labels._font_loader(labels.FONT_REGULAR)
        for name in LONG_NAMES:
            font, lines = labels.fit_species(draw, name, load, 150, 120, max_size=29)
            self.assertLessEqual(len(lines), 3)
            self.assertEqual(" ".join(lines), name)
            self.assertLessEqual(len(lines) * labels._line_h(font), 120)
            for line in lines:
                self.assertLessEqual(labels._text_w(draw, line, font), 150)

    def test_fallback_font_when_no_truetype_found(self):
        with tempfile.TemporaryDirectory() as empty, \
                mock.patch.object(labels, "FONT_DIR", Path(empty)), \
                mock.patch.object(labels, "FONT_REGULAR", ("no-such-font.ttf",)), \
                mock.patch.object(labels, "FONT_BOLD", ("no-such-font-bold.ttf",)):
            url = BASE + "/batch/1"
            img = labels.render_label("LP-007", LONG_NAMES[1], "2026-12-19", url)
            self.assertEqual(img.size, (320, 240))
            self.assertEqual(qr_from_label(img)[0], url)
            self._assert_text_clear_of_qr(img, url)


# ── Base URL ──────────────────────────────────────────────────────────────────

class TestBaseUrl(unittest.TestCase):
    LAN = staticmethod(lambda: "192.0.2.10")
    NONE = staticmethod(lambda: None)

    def test_env_wins(self):
        self.assertEqual(labels.label_base_url("http://198.51.100.7:5000/", "http://localhost:5000/",
                                               self.LAN), "http://198.51.100.7:5000")
        self.assertEqual(labels.label_base_url(" https://labels.example.test ", "http://localhost:5000/",
                                               self.LAN), "https://labels.example.test")

    def test_bad_env_is_ignored(self):
        for bad in ("", "   ", "198.51.100.7:5000", "ftp://x", "javascript:alert(1)"):
            self.assertEqual(labels.label_base_url(bad, "http://198.51.100.7:5000/", self.LAN),
                             "http://198.51.100.7:5000")

    def test_request_host_used_when_not_loopback(self):
        self.assertEqual(labels.label_base_url(None, "http://198.51.100.7:5000/", self.LAN),
                         "http://198.51.100.7:5000")
        self.assertEqual(labels.label_base_url(None, "http://tracker.example.test/", self.LAN),
                         "http://tracker.example.test")

    def test_loopback_becomes_lan_ip(self):
        for host in ("http://localhost:5000/", "http://127.0.0.1:5000/", "http://[::1]:5000/",
                     "http://127.0.1.1:5000/"):
            self.assertEqual(labels.label_base_url(None, host, self.LAN), "http://192.0.2.10:5000")
        self.assertEqual(labels.label_base_url(None, "http://localhost/", self.LAN), "http://192.0.2.10")

    def test_loopback_kept_when_no_lan_ip(self):
        self.assertEqual(labels.label_base_url(None, "http://localhost:5000/", self.NONE),
                         "http://localhost:5000")

    def test_lan_ip_never_loopback_and_survives_errors(self):
        class Sock:
            def __init__(self, ip=None, fail=False):
                self.ip, self.fail = ip, fail
            def connect(self, addr):
                if self.fail:
                    raise OSError("no route")
            def getsockname(self):
                return (self.ip, 50000)
            def close(self):
                pass
        with mock.patch.object(labels.socket, "socket", lambda *a: Sock("127.0.0.1")):
            self.assertIsNone(labels.lan_ip())
        with mock.patch.object(labels.socket, "socket", lambda *a: Sock(fail=True)):
            self.assertIsNone(labels.lan_ip())
        with mock.patch.object(labels.socket, "socket", lambda *a: Sock("192.0.2.33")):
            self.assertEqual(labels.lan_ip(), "192.0.2.33")


# ── Routes and buttons ────────────────────────────────────────────────────────

class LabelRouteBase(QuickEntryBase):
    WITH_INCUBATOR = True

    def setUp(self):
        super().setUp()
        patcher = mock.patch.dict(os.environ, {labels.BASE_URL_ENV: BASE})
        patcher.start()
        self.addCleanup(patcher.stop)
        conn = sqlite3.connect(self.db)
        self.ids = {
            "batch": self.add_batch("LP-007", species="Lion's Pride", inoculation_date="2026-12-19"),
            "grain-jar": conn.execute("INSERT INTO grain_jars (species, inoculation_date) "
                                      "VALUES ('Black Pearl King Oyster', '2026-12-18')").lastrowid,
            "lc-jar": conn.execute("INSERT INTO lc_jars (source_type, species, prepared_date) "
                                   "VALUES ('agar_plate', 'Lion''s Mane Heat Tolerant', '2026-12-17')").lastrowid,
            "slant": conn.execute("INSERT INTO slants (label, species, made_date) "
                                  "VALUES ('BO-S01', 'Blue Oyster', '2026-12-16')").lastrowid,
        }
        self.bare_lc = conn.execute("INSERT INTO lc_jars (source_type, created_at) "
                                    "VALUES ('agar_plate', '2026-12-15 08:00:00')").lastrowid
        conn.commit()
        conn.close()

    def get_png(self, kind, obj_id, **params):
        r = self.client.get(f"/label/{kind}/{obj_id}.png", query_string=params)
        self.assertEqual(r.status_code, 200, r.data[:200])
        self.assertEqual(r.mimetype, "image/png")
        return r, Image.open(io.BytesIO(r.data))


class TestLabelRoute(LabelRouteBase):
    PAGES = {"batch": "/batch/{id}", "grain-jar": "/grain-jars/{id}/edit",
             "lc-jar": "/lc-jars/{id}/edit", "slant": "/slants/{id}"}

    def test_every_kind_renders_with_its_page_url(self):
        for kind, obj_id in self.ids.items():
            with self.subTest(kind=kind):
                r, img = self.get_png(kind, obj_id)
                self.assertEqual(img.size, (320, 240))
                self.assertEqual(img.mode, "1")
                self.assertEqual(qr_from_label(img)[0], BASE + self.PAGES[kind].format(id=obj_id))
                self.assertIn("inline", r.headers["Content-Disposition"])

    def test_label_data_per_kind(self):
        conn = sqlite3.connect(f"file:{self.db.as_posix()}?mode=ro", uri=True)
        try:
            got = {k: labels.label_data(conn, k, i) for k, i in self.ids.items()}
            bare = labels.label_data(conn, "lc-jar", self.bare_lc)
        finally:
            conn.close()
        self.assertEqual(got["batch"], {"code": "LP-007", "species": "Lion's Pride",
                                        "date": "2026-12-19", "path": f"/batch/{self.ids['batch']}"})
        self.assertEqual(got["grain-jar"]["code"], f"GJ-{self.ids['grain-jar']:03d}")
        self.assertEqual(got["grain-jar"]["date"], "2026-12-18")
        self.assertEqual(got["lc-jar"]["code"], f"LCJ-{self.ids['lc-jar']:03d}")
        self.assertEqual(got["lc-jar"]["date"], "2026-12-17")
        self.assertEqual(got["slant"]["code"], "BO-S01")
        self.assertEqual(got["slant"]["date"], "2026-12-16")
        # No species and no date column value: placeholder and created_at's date.
        self.assertEqual((bare["species"], bare["date"]), ("Species not set", "2026-12-15"))

    def test_missing_ids_and_kinds_are_404(self):
        for kind in labels.KINDS:
            self.assertEqual(self.client.get(f"/label/{kind}/99999.png").status_code, 404)
        self.assertEqual(self.client.get(f"/label/agar-plate/1.png").status_code, 404)
        self.assertEqual(self.client.get(f"/label/batch/abc.png").status_code, 404)

    def test_dpi_param(self):
        _, img = self.get_png("batch", self.ids["batch"], dpi=300)
        self.assertEqual(img.size, (472, 354))
        _, img = self.get_png("batch", self.ids["batch"], dpi=9999)    # unknown -> default
        self.assertEqual(img.size, (320, 240))

    def test_base_url_from_request_host_without_env(self):
        os.environ.pop(labels.BASE_URL_ENV, None)
        r = self.client.get(f"/label/batch/{self.ids['batch']}.png",
                            base_url="http://198.51.100.7:5000")
        url, _ = qr_from_label(Image.open(io.BytesIO(r.data)))
        self.assertEqual(url, f"http://198.51.100.7:5000/batch/{self.ids['batch']}")
        with mock.patch.object(labels, "lan_ip", lambda: "192.0.2.44"):
            r = self.client.get(f"/label/batch/{self.ids['batch']}.png", base_url="http://localhost:5000")
        url, _ = qr_from_label(Image.open(io.BytesIO(r.data)))
        self.assertEqual(url, f"http://192.0.2.44:5000/batch/{self.ids['batch']}")

    def test_route_never_writes_the_db(self):
        before = self.db.stat().st_mtime_ns, query(self.db, "SELECT COUNT(*) FROM batches")
        for kind, obj_id in self.ids.items():
            self.get_png(kind, obj_id)
        self.assertEqual((self.db.stat().st_mtime_ns, query(self.db, "SELECT COUNT(*) FROM batches")),
                         before)


class TestLabelButtons(LabelRouteBase):
    def link(self, kind, obj_id):
        return f'href="/label/{kind}/{obj_id}.png" target="_blank"'

    def test_detail_and_edit_pages_have_label_button(self):
        pages = [("batch", f"/batch/{self.ids['batch']}"), ("batch", f"/batch/{self.ids['batch']}/edit"),
                 ("grain-jar", f"/grain-jars/{self.ids['grain-jar']}/edit"),
                 ("lc-jar", f"/lc-jars/{self.ids['lc-jar']}/edit"),
                 ("slant", f"/slants/{self.ids['slant']}"), ("slant", f"/slants/{self.ids['slant']}/edit")]
        for kind, page in pages:
            with self.subTest(page=page):
                r = self.client.get(page)
                self.assertEqual(r.status_code, 200)
                self.assertIn(self.link(kind, self.ids[kind]), r.get_data(as_text=True))

    def test_add_forms_have_no_label_button(self):
        for page in ("/grain-jars/add", "/lc-jars/add", "/slants/add"):
            with self.subTest(page=page):
                self.assertNotIn("/label/", self.client.get(page).get_data(as_text=True))

    def test_quick_new_block_shows_label_buttons_once(self):
        r = self.post("block", {"code": "BO", "sourcing": "own", "wet_weight_g": "1400", "count": "2",
                                "colonization_chamber_id": str(INCUBATOR_ID)}, follow_redirects=True)
        html = r.get_data(as_text=True)
        self.assertEqual(r.status_code, 200)
        new = query(self.db, "SELECT id, label FROM batches WHERE label LIKE 'BO-%' ORDER BY id")
        self.assertEqual(len(new), 2)
        for bid, lab in new:
            self.assertIn(self.link("batch", bid), html)
            self.assertIn(f">{lab}</a>", html)
        # Shown once: a fresh visit has no label buttons.
        self.assertNotIn('id="q-new-labels"', self.client.get("/quick").get_data(as_text=True))
        # The entry log links them.
        log = self.client.get("/quick/log").get_data(as_text=True)
        for bid, lab in new:
            self.assertIn(self.link("batch", bid), log)

    def test_other_quick_actions_show_no_label_buttons(self):
        bid = self.add_batch("BO-050", species="Blue Oyster", status="fruiting")
        r = self.post("harvest", {"batch_id": str(bid), "weight_g": "300"}, follow_redirects=True)
        self.assertEqual(r.status_code, 200)
        self.assertNotIn('id="q-new-labels"', r.get_data(as_text=True))


if __name__ == "__main__":
    unittest.main()
