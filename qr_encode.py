"""Small pure-Python QR code encoder (backlog B-026): byte mode, error
correction level M, versions 1 to 10 (up to 213 bytes, far more than a
label URL needs). No dependencies.

Written for this repo from the QR code standard (ISO/IEC 18004): Reed-Solomon
over GF(256) with polynomial 0x11D, block interleaving, function patterns,
BCH-coded format and version information, the eight data masks and the four
penalty rules for picking a mask. No code was copied from another project.

    matrix = encode("http://example.test:5000/batch/7")
    matrix[row][col] is True for a dark module; there is no quiet zone in
    the matrix, so leave 4 light modules around it when drawing.

tests/test_labels.py checks the output with an independent decoder (format
BCH, Reed-Solomon syndromes, payload) and, when reportlab happens to be
installed, module-for-module against reportlab's encoder.
"""

MAX_VERSION = 10

# Level M per version: (EC codewords per block, number of blocks).
_ECC_M = {1: (10, 1), 2: (16, 1), 3: (26, 1), 4: (18, 2), 5: (24, 2),
          6: (16, 4), 7: (18, 4), 8: (22, 4), 9: (22, 5), 10: (26, 5)}
_FORMAT_BITS_M = 0b00            # level M in the format information

_ALIGN = {1: [], 2: [6, 18], 3: [6, 22], 4: [6, 26], 5: [6, 30], 6: [6, 34],
          7: [6, 22, 38], 8: [6, 24, 42], 9: [6, 26, 46], 10: [6, 28, 50]}

# ── GF(256) and Reed-Solomon ──────────────────────────────────────────────────

_EXP = [0] * 512
_LOG = [0] * 256
_x = 1
for _i in range(255):
    _EXP[_i] = _x
    _LOG[_x] = _i
    _x <<= 1
    if _x & 0x100:
        _x ^= 0x11D
for _i in range(255, 512):
    _EXP[_i] = _EXP[_i - 255]
del _x, _i


def gf_mul(a, b):
    if a == 0 or b == 0:
        return 0
    return _EXP[_LOG[a] + _LOG[b]]


def rs_generator(degree):
    """Coefficients (highest power first, leading 1) of prod (x - a^i), i < degree."""
    poly = [1]
    for i in range(degree):
        nxt = [0] * (len(poly) + 1)
        for j, coef in enumerate(poly):
            nxt[j] ^= coef
            nxt[j + 1] ^= gf_mul(coef, _EXP[i])
        poly = nxt
    return poly


def rs_remainder(data, degree):
    """The degree EC codewords for the data codewords."""
    gen = rs_generator(degree)
    rem = [0] * degree
    for byte in data:
        factor = byte ^ rem[0]
        rem = rem[1:] + [0]
        for j in range(degree):
            rem[j] ^= gf_mul(gen[j + 1], factor)
    return rem


# ── Capacity ──────────────────────────────────────────────────────────────────

def size_for(version):
    return 17 + 4 * version


def raw_data_modules(version):
    """Modules left for data and EC after the function patterns."""
    n = (16 * version + 128) * version + 64
    if version >= 2:
        align = version // 7 + 2
        n -= (25 * align - 10) * align - 55
        if version >= 7:
            n -= 36
    return n


def total_codewords(version):
    return raw_data_modules(version) // 8


def data_codewords(version):
    ecc, blocks = _ECC_M[version]
    return total_codewords(version) - ecc * blocks


def byte_capacity(version):
    """Bytes that fit in byte mode at level M."""
    header = 4 + (8 if version < 10 else 16)
    return (data_codewords(version) * 8 - header) // 8


# ── Data codewords ────────────────────────────────────────────────────────────

def _data_bytes(payload, version):
    bits = []

    def put(value, length):
        bits.extend((value >> i) & 1 for i in range(length - 1, -1, -1))

    put(0b0100, 4)                                   # byte mode
    put(len(payload), 8 if version < 10 else 16)
    for b in payload:
        put(b, 8)
    capacity = data_codewords(version) * 8
    put(0, min(4, capacity - len(bits)))             # terminator
    put(0, (-len(bits)) % 8)
    out = [int("".join(map(str, bits[i:i + 8])), 2) for i in range(0, len(bits), 8)]
    pad = 0xEC
    while len(out) < data_codewords(version):
        out.append(pad)
        pad ^= 0xEC ^ 0x11
    return out


def _codewords(payload, version):
    """Data plus EC codewords, split into blocks and interleaved."""
    data = _data_bytes(payload, version)
    ecc, nblocks = _ECC_M[version]
    total = total_codewords(version)
    short_blocks = nblocks - total % nblocks
    short_len = total // nblocks                      # data + EC of a short block
    blocks, pos = [], 0
    for i in range(nblocks):
        n = short_len - ecc + (0 if i < short_blocks else 1)
        blocks.append((data[pos:pos + n], rs_remainder(data[pos:pos + n], ecc)))
        pos += n
    out = []
    for i in range(short_len - ecc + 1):
        for d, _ in blocks:
            if i < len(d):
                out.append(d[i])
    for i in range(ecc):
        for _, e in blocks:
            out.append(e[i])
    assert len(out) == total
    return out


# ── Matrix ────────────────────────────────────────────────────────────────────

def format_bits(mask):
    """15-bit format information for level M and mask (BCH(15,5), masked)."""
    data = (_FORMAT_BITS_M << 3) | mask
    rem = data
    for _ in range(10):
        rem = (rem << 1) ^ ((rem >> 9) * 0x537)
    return ((data << 10) | (rem & 0x3FF)) ^ 0x5412


def version_bits(version):
    """18-bit version information (BCH(18,6)), used from version 7."""
    rem = version
    for _ in range(12):
        rem = (rem << 1) ^ ((rem >> 11) * 0x1F25)
    return (version << 12) | (rem & 0xFFF)


MASKS = [
    lambda r, c: (r + c) % 2 == 0,
    lambda r, c: r % 2 == 0,
    lambda r, c: c % 3 == 0,
    lambda r, c: (r + c) % 3 == 0,
    lambda r, c: (r // 2 + c // 3) % 2 == 0,
    lambda r, c: (r * c) % 2 + (r * c) % 3 == 0,
    lambda r, c: ((r * c) % 2 + (r * c) % 3) % 2 == 0,
    lambda r, c: ((r + c) % 2 + (r * c) % 3) % 2 == 0,
]


class _Grid:
    def __init__(self, version):
        self.version = version
        self.n = size_for(version)
        self.dark = [[False] * self.n for _ in range(self.n)]
        self.func = [[False] * self.n for _ in range(self.n)]
        self._function_patterns()

    def set(self, r, c, dark):
        self.dark[r][c] = bool(dark)
        self.func[r][c] = True

    def _function_patterns(self):
        n = self.n
        for i in range(n):                             # timing
            self.set(6, i, i % 2 == 0)
            self.set(i, 6, i % 2 == 0)
        for r0, c0 in ((3, 3), (3, n - 4), (n - 4, 3)):   # finders + separators
            for dr in range(-4, 5):
                for dc in range(-4, 5):
                    r, c = r0 + dr, c0 + dc
                    if 0 <= r < n and 0 <= c < n:
                        d = max(abs(dr), abs(dc))
                        self.set(r, c, d not in (2, 4))
        pos = _ALIGN[self.version]
        last = len(pos) - 1
        for i, r0 in enumerate(pos):                   # alignment patterns
            for j, c0 in enumerate(pos):
                if (i, j) in ((0, 0), (0, last), (last, 0)):
                    continue
                for dr in range(-2, 3):
                    for dc in range(-2, 3):
                        self.set(r0 + dr, c0 + dc, max(abs(dr), abs(dc)) != 1)
        self.draw_format(0)                            # reserve; redrawn per mask
        if self.version >= 7:
            bits = version_bits(self.version)
            for i in range(18):
                bit = (bits >> i) & 1
                a, b = n - 11 + i % 3, i // 3
                self.set(b, a, bit)
                self.set(a, b, bit)

    def draw_format(self, mask):
        n, bits = self.n, format_bits(mask)
        bit = lambda i: (bits >> i) & 1
        for i in range(6):
            self.set(i, 8, bit(i))
        self.set(7, 8, bit(6))
        self.set(8, 8, bit(7))
        self.set(8, 7, bit(8))
        for i in range(9, 15):
            self.set(8, 14 - i, bit(i))
        for i in range(8):
            self.set(8, n - 1 - i, bit(i))
        for i in range(8, 15):
            self.set(n - 15 + i, 8, bit(i))
        self.set(n - 8, 8, True)                       # the dark module

    def place(self, codewords):
        n, i, total = self.n, 0, len(codewords) * 8
        right = n - 1
        while right >= 1:
            if right == 6:
                right = 5
            upward = ((right + 1) & 2) == 0
            for vert in range(n):
                r = n - 1 - vert if upward else vert
                for j in range(2):
                    c = right - j
                    if not self.func[r][c]:
                        if i < total:
                            self.dark[r][c] = bool((codewords[i >> 3] >> (7 - (i & 7))) & 1)
                            i += 1
                        # else: remainder bit, stays light
            right -= 2

    def apply_mask(self, mask):
        fn = MASKS[mask]
        for r in range(self.n):
            for c in range(self.n):
                if not self.func[r][c] and fn(r, c):
                    self.dark[r][c] = not self.dark[r][c]


def penalty(m):
    """Mask penalty score (rules 1 to 4 of the standard)."""
    n = len(m)
    score = 0
    lines = [row for row in m] + [[m[r][c] for r in range(n)] for c in range(n)]
    for line in lines:                                 # rule 1: runs of 5+
        run, prev = 0, None
        for v in line:
            if v == prev:
                run += 1
            else:
                if run >= 5:
                    score += 3 + run - 5
                run, prev = 1, v
        if run >= 5:
            score += 3 + run - 5
    for r in range(n - 1):                             # rule 2: 2x2 blocks
        for c in range(n - 1):
            v = m[r][c]
            if v == m[r][c + 1] == m[r + 1][c] == m[r + 1][c + 1]:
                score += 3
    pat_a = [1, 0, 1, 1, 1, 0, 1, 0, 0, 0, 0]          # rule 3: finder-like
    pat_b = pat_a[::-1]
    for line in lines:
        padded = [0] * 4 + [int(v) for v in line] + [0] * 4   # quiet zone is light
        for i in range(len(padded) - 10):
            window = padded[i:i + 11]
            if window == pat_a or window == pat_b:
                score += 40
    dark = sum(v for row in m for v in row)            # rule 4: balance
    total = n * n
    k = (abs(dark * 20 - total * 10) + total - 1) // total - 1
    score += k * 10
    return score


def encode(text, min_version=1, mask=None):
    """QR matrix (list of rows of bools) for text (str is UTF-8 encoded).

    Uses the smallest version >= min_version that fits; mask None picks the
    lowest-penalty mask. Raises ValueError when the text is too long."""
    payload = text.encode("utf-8") if isinstance(text, str) else bytes(text)
    for version in range(max(1, min_version), MAX_VERSION + 1):
        if len(payload) <= byte_capacity(version):
            break
    else:
        raise ValueError(f"Too long for a version {MAX_VERSION} QR code: {len(payload)} bytes "
                         f"(max {byte_capacity(MAX_VERSION)}).")
    codewords = _codewords(payload, version)
    best = None
    for msk in ([mask] if mask is not None else range(8)):
        g = _Grid(version)
        g.place(codewords)
        g.apply_mask(msk)
        g.draw_format(msk)
        score = penalty(g.dark) if mask is None else 0
        if best is None or score < best[0]:
            best = (score, g.dark)
    return best[1]
