"""Matter 1.2 onboarding payloads (11-digit Verhoeff manual code, MT:... QR & SVG)."""

from __future__ import annotations

import secrets
from html import escape

from octapihub.core.errors import MatterCommissioningError

MATTER_PASSCODE_KEY = "MATTER_PASSCODE"
_BASE38 = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ-."
_QR_ALNUM = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ $%*+-./:"
_INVALID_PASSCODES = frozenset(
    {
        0,
        11111111,
        22222222,
        33333333,
        44444444,
        55555555,
        66666666,
        77777777,
        88888888,
        99999999,
        12345678,
        87654321,
    }
)

# Verhoeff tables for the Matter 1.2 manual pairing code check digit.
_V_D = (
    (0, 1, 2, 3, 4, 5, 6, 7, 8, 9),
    (1, 2, 3, 4, 0, 6, 7, 8, 9, 5),
    (2, 3, 4, 0, 1, 7, 8, 9, 5, 6),
    (3, 4, 0, 1, 2, 8, 9, 5, 6, 7),
    (4, 0, 1, 2, 3, 9, 5, 6, 7, 8),
    (5, 9, 8, 7, 6, 0, 4, 3, 2, 1),
    (6, 5, 9, 8, 7, 1, 0, 4, 3, 2),
    (7, 6, 5, 9, 8, 2, 1, 0, 4, 3),
    (8, 7, 6, 5, 9, 3, 2, 1, 0, 4),
    (9, 8, 7, 6, 5, 4, 3, 2, 1, 0),
)
_V_P = (
    (0, 1, 2, 3, 4, 5, 6, 7, 8, 9),
    (1, 5, 7, 6, 2, 8, 3, 0, 9, 4),
    (5, 8, 0, 3, 7, 9, 6, 1, 4, 2),
    (8, 9, 1, 6, 0, 4, 3, 5, 2, 7),
    (9, 4, 5, 3, 1, 2, 6, 8, 7, 0),
    (4, 2, 8, 6, 5, 7, 3, 9, 0, 1),
    (2, 7, 9, 3, 8, 0, 6, 4, 1, 5),
    (7, 0, 4, 6, 9, 1, 3, 2, 5, 8),
)
_V_INV = (0, 4, 3, 2, 1, 5, 6, 7, 8, 9)


def is_valid_passcode(passcode: int) -> bool:
    """Matter 1.2 section 5.1.1.6 passcode validity."""
    return 1 <= passcode <= 99_999_998 and passcode not in _INVALID_PASSCODES


def parse_passcode(raw: str) -> int:
    """Parse and validate a stored Matter setup passcode."""
    text = raw.strip()
    if not text.isdigit():
        raise MatterCommissioningError("Matter passcode must be numeric")
    value = int(text)
    if not is_valid_passcode(value):
        raise MatterCommissioningError("Matter passcode is outside the allowed Matter range")
    return value


def generate_passcode() -> int:
    """Generate a random valid 8-digit Matter setup passcode."""
    while True:
        candidate = secrets.randbelow(99_999_998) + 1
        if is_valid_passcode(candidate):
            return candidate


def _verhoeff_check_digit(digits: str) -> str:
    c = 0
    for index, ch in enumerate(reversed(digits), start=1):
        c = _V_D[c][_V_P[index % 8][int(ch)]]
    return str(_V_INV[c])


def format_manual_pairing_code(discriminator: int, passcode: int) -> str:
    """Return the Matter 1.2 11-digit manual pairing code formatted as ``XXXX-XXX-XXXX``."""
    if not 0 <= discriminator <= 4095:
        raise MatterCommissioningError("Matter discriminator must be 0..4095")
    if not is_valid_passcode(passcode):
        raise MatterCommissioningError("Matter passcode is invalid")
    short_disc = (discriminator >> 8) & 0xF
    chunk1 = (short_disc >> 2) & 0x3  # vid/pid flag = 0 (standard), 2 MSBs of short disc
    chunk2 = ((short_disc & 0x3) << 14) | (passcode & 0x3FFF)
    chunk3 = (passcode >> 14) & 0x1FFF
    raw10 = f"{chunk1:01d}{chunk2:05d}{chunk3:04d}"
    full11 = raw10 + _verhoeff_check_digit(raw10)
    return f"{full11[:4]}-{full11[4:7]}-{full11[7:]}"


def format_qr_payload(
    vendor_id: int,
    product_id: int,
    discriminator: int,
    passcode: int,
    *,
    discovery_mask: int = 4,
) -> str:
    """Return the Matter 1.2 ``MT:...`` Base-38 QR code payload (On-Network IP by default)."""
    if not 0 <= discriminator <= 4095:
        raise MatterCommissioningError("Matter discriminator must be 0..4095")
    if not is_valid_passcode(passcode):
        raise MatterCommissioningError("Matter passcode is invalid")
    bits = 0
    offset = 0

    def push(value: int, width: int) -> None:
        nonlocal bits, offset
        bits |= (value & ((1 << width) - 1)) << offset
        offset += width

    push(0, 3)  # version
    push(vendor_id, 16)
    push(product_id, 16)
    push(0, 2)  # commissioning flow = standard
    push(discovery_mask, 8)  # 4 = On-Network (mDNS/IP)
    push(discriminator, 12)
    push(passcode, 27)
    push(0, 4)  # padding to 88 bits (11 bytes)

    raw = bits.to_bytes(11, "little")
    chars: list[str] = ["M", "T", ":"]
    for pos in range(0, len(raw), 3):
        chunk = raw[pos : pos + 3]
        val = int.from_bytes(chunk, "little")
        digits = {3: 5, 2: 4, 1: 2}[len(chunk)]
        for _ in range(digits):
            chars.append(_BASE38[val % 38])
            val //= 38
    return "".join(chars)


# Minimal pure-Python QR Version 2-L (25x25) Alphanumeric encoder for 19-char MT:... payloads.
_GF_EXP = [1] * 512
_GF_LOG = [0] * 256
for _i in range(1, 256):
    _x = _GF_EXP[_i - 1] << 1
    if _x & 0x100:
        _x ^= 0x11D
    _GF_EXP[_i] = _x
    _GF_LOG[_x] = _i
for _i in range(255, 512):
    _GF_EXP[_i] = _GF_EXP[_i - 255]


def _rs_encode(data: list[int], ec_count: int) -> list[int]:
    gen = [1]
    for i in range(ec_count):
        nxt = [0] * (len(gen) + 1)
        root = _GF_EXP[i]
        for j, coef in enumerate(gen):
            nxt[j] ^= coef
            if coef:
                nxt[j + 1] ^= _GF_EXP[_GF_LOG[coef] + _GF_LOG[root]]
        gen = nxt
    rem = list(data) + [0] * ec_count
    for i in range(len(data)):
        lead = rem[i]
        if lead:
            log_lead = _GF_LOG[lead]
            for j, g in enumerate(gen):
                if g:
                    rem[i + j] ^= _GF_EXP[log_lead + _GF_LOG[g]]
    return rem[len(data) :]


def _qr_matrix_v2l(payload: str) -> list[list[bool]]:
    # Version 2-L: 25x25, 34 data codewords, 10 EC codewords; Alphanumeric <= 47 chars.
    if len(payload) > 47 or any(ch not in _QR_ALNUM for ch in payload):
        raise MatterCommissioningError("Unsupported Matter QR payload characters")
    bits: list[int] = []

    def put_bits(val: int, width: int) -> None:
        for shift in range(width - 1, -1, -1):
            bits.append((val >> shift) & 1)

    put_bits(0b0010, 4)  # Alphanumeric mode
    put_bits(len(payload), 9)  # char count (v1-9)
    idx = 0
    while idx + 1 < len(payload):
        pair = _QR_ALNUM.index(payload[idx]) * 45 + _QR_ALNUM.index(payload[idx + 1])
        put_bits(pair, 11)
        idx += 2
    if idx < len(payload):
        put_bits(_QR_ALNUM.index(payload[idx]), 6)
    max_bits = 34 * 8
    put_bits(0, min(4, max_bits - len(bits)))
    while len(bits) % 8:
        bits.append(0)
    data = [int("".join(str(b) for b in bits[k : k + 8]), 2) for k in range(0, len(bits), 8)]
    pad_bytes = (0xEC, 0x11)
    p_idx = 0
    while len(data) < 34:
        data.append(pad_bytes[p_idx % 2])
        p_idx += 1
    codewords = data + _rs_encode(data, 10)
    stream: list[int] = []
    for cw in codewords:
        for shift in range(7, -1, -1):
            stream.append((cw >> shift) & 1)
    stream.extend([0] * 7)  # Version 2 remainder bits

    size = 25
    grid: list[list[bool | None]] = [[None] * size for _ in range(size)]
    reserved: list[list[bool]] = [[False] * size for _ in range(size)]

    def place_finder(r0: int, c0: int) -> None:
        for dr in range(-1, 8):
            for dc in range(-1, 8):
                r, c = r0 + dr, c0 + dc
                if 0 <= r < size and 0 <= c < size:
                    reserved[r][c] = True
                    if 0 <= dr <= 6 and 0 <= dc <= 6:
                        on = dr in (0, 6) or dc in (0, 6) or (2 <= dr <= 4 and 2 <= dc <= 4)
                        grid[r][c] = on
                    else:
                        grid[r][c] = False

    place_finder(0, 0)
    place_finder(0, size - 7)
    place_finder(size - 7, 0)

    # Alignment pattern at (18, 18) for Version 2
    for dr in range(-2, 3):
        for dc in range(-2, 3):
            r, c = 18 + dr, 18 + dc
            reserved[r][c] = True
            grid[r][c] = abs(dr) == 2 or abs(dc) == 2 or (dr == 0 and dc == 0)

    # Timing patterns
    for i in range(8, size - 8):
        reserved[6][i] = reserved[i][6] = True
        grid[6][i] = grid[i][6] = i % 2 == 0

    # Dark module & reserved format info
    reserved[size - 8][8] = True
    grid[size - 8][8] = True
    for i in range(9):
        if i != 6:
            reserved[8][i] = reserved[i][8] = True
    for i in range(8):
        reserved[8][size - 1 - i] = True
        reserved[size - 1 - i][8] = True

    # Place data bits (mask 0: (r + c) % 2 == 0)
    bit_pos = 0
    col = size - 1
    up = True
    while col > 0:
        if col == 6:
            col -= 1
        rows = range(size - 1, -1, -1) if up else range(size)
        for r in rows:
            for c in (col, col - 1):
                if not reserved[r][c]:
                    val = stream[bit_pos] if bit_pos < len(stream) else 0
                    bit_pos += 1
                    grid[r][c] = bool(val ^ (1 if (r + c) % 2 == 0 else 0))
        col -= 2
        up = not up

    # Format info for EC level L (01) + Mask 0 (000) -> 0x77C4 (15 bits MSB first)
    fmt = 0x77C4
    for i in range(6):
        bit = bool((fmt >> (14 - i)) & 1)
        grid[8][i] = bit
        grid[size - 1 - i][8] = bit
    grid[8][7] = bool((fmt >> 8) & 1)
    grid[8][8] = bool((fmt >> 7) & 1)
    grid[7][8] = bool((fmt >> 6) & 1)
    for i in range(6):
        bit = bool((fmt >> (5 - i)) & 1)
        grid[5 - i][8] = bit
        grid[8][size - 6 + i] = bit
    grid[size - 7][8] = bool((fmt >> 8) & 1)
    grid[8][size - 8] = bool((fmt >> 7) & 1)
    grid[8][size - 7] = bool((fmt >> 6) & 1)

    return [[bool(cell) for cell in row] for row in grid]


def render_qr_svg(payload: str) -> str:
    """Render ``payload`` as a self-contained accessible inline SVG QR code."""
    matrix = _qr_matrix_v2l(payload)
    size = len(matrix)
    quiet = 2
    total = size + quiet * 2
    rects = [
        f'<rect x="{c + quiet}" y="{r + quiet}" width="1" height="1"/>'
        for r, row in enumerate(matrix)
        for c, dark in enumerate(row)
        if dark
    ]
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {total} {total}" '
        f'width="180" height="180" role="img" '
        f'aria-label="Matter QR-Code {escape(payload)}" shape-rendering="crispEdges">'
        f'<rect width="{total}" height="{total}" fill="#ffffff"/>'
        f'<g fill="#000000">{"".join(rects)}</g>'
        f"</svg>"
    )
