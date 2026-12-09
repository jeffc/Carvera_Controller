"""Pure-Python QR Code matrix generator (ISO/IEC 18004, Byte mode, ECC-L, V1-V10).

This module has zero third-party or Kivy dependencies so it can be unit-tested
standalone and packaged across all Carvera Controller platforms without adding
external dependencies.
"""

from __future__ import annotations

# GF(256) primitive polynomial 0x11D (x^8 + x^4 + x^3 + x^2 + 1) tables
_GF_EXP = [0] * 512
_GF_LOG = [0] * 256


def _init_gf_tables() -> None:
    """Populate Galois Field GF(256) exponentiation and logarithm lookup tables."""
    val = 1
    for i in range(255):
        _GF_EXP[i] = val
        _GF_LOG[val] = i
        val <<= 1
        if val & 0x100:
            val ^= 0x11D
    for i in range(255, 512):
        _GF_EXP[i] = _GF_EXP[i - 255]


_init_gf_tables()


def _gf_mul(a: int, b: int) -> int:
    """Multiply two elements in GF(256)."""
    if a == 0 or b == 0:
        return 0
    return _GF_EXP[_GF_LOG[a] + _GF_LOG[b]]


def _rs_generator_poly(ecc_count: int) -> list[int]:
    """Compute the Reed-Solomon generator polynomial coefficients of degree ecc_count."""
    poly = [1]
    for i in range(ecc_count):
        # Multiply poly by (x - alpha^i); in GF(256), subtraction equals addition (XOR)
        next_poly = [0] * (len(poly) + 1)
        alpha_i = _GF_EXP[i]
        for j, coeff in enumerate(poly):
            next_poly[j] ^= coeff
            next_poly[j + 1] ^= _gf_mul(coeff, alpha_i)
        poly = next_poly
    return poly


def _rs_encode(data: list[int], ecc_count: int) -> list[int]:
    """Return ecc_count Reed-Solomon error correction bytes for the given data bytes."""
    gen = _rs_generator_poly(ecc_count)
    buffer = list(data) + [0] * ecc_count
    for i in range(len(data)):
        factor = buffer[i]
        if factor != 0:
            for j in range(1, len(gen)):
                buffer[i + j] ^= _gf_mul(gen[j], factor)
    return buffer[len(data) :]


# ISO/IEC 18004 ECC Level L specification table for versions 1..10:
# version -> (total_data_codewords, ecc_per_block, blocks_spec, remainder_bits, alignment_centers)
# blocks_spec is a tuple of (block_count, data_codewords_per_block).
_VERSION_SPECS: dict[int, tuple[int, int, tuple[tuple[int, int], ...], int, tuple[int, ...]]] = {
    1: (19, 7, ((1, 19),), 0, ()),
    2: (34, 10, ((1, 34),), 7, (6, 18)),
    3: (55, 15, ((1, 55),), 7, (6, 22)),
    4: (80, 20, ((1, 80),), 7, (6, 26)),
    5: (108, 26, ((1, 108),), 7, (6, 30)),
    6: (136, 18, ((2, 68),), 7, (6, 34)),
    7: (156, 20, ((2, 78),), 0, (6, 22, 38)),
    8: (194, 24, ((2, 97),), 0, (6, 24, 42)),
    9: (232, 30, ((2, 116),), 0, (6, 26, 46)),
    10: (274, 18, ((2, 68), (2, 69)), 0, (6, 28, 50)),
}


def _select_version(byte_len: int) -> int:
    """Choose the smallest QR version (1..10) that fits byte_len UTF-8 bytes at ECC-L."""
    for ver in range(1, 11):
        total_codewords = _VERSION_SPECS[ver][0]
        count_bits = 8 if ver <= 9 else 16
        # Overhead: 4-bit mode indicator (0100) + character count bits
        available_bytes = (total_codewords * 8 - 4 - count_bits) // 8
        if byte_len <= available_bytes:
            return ver
    raise ValueError(f"QR payload too long ({byte_len} bytes; max 271 bytes supported)")


def _encode_codewords(payload: bytes, version: int) -> list[int]:
    """Encode raw payload bytes into padded + interleaved data and ECC codewords."""
    total_data_cw, ecc_per_block, block_groups, _rem, _align = _VERSION_SPECS[version]
    count_bits = 8 if version <= 9 else 16

    bits: list[int] = []

    def _append_bits(value: int, width: int) -> None:
        for shift in range(width - 1, -1, -1):
            bits.append((value >> shift) & 1)

    # Byte mode indicator = 0100, then payload length, then raw byte values
    _append_bits(0b0100, 4)
    _append_bits(len(payload), count_bits)
    for b in payload:
        _append_bits(b, 8)

    # Append up to 4 terminator zero bits without exceeding capacity
    capacity_bits = total_data_cw * 8
    terminator_len = min(4, capacity_bits - len(bits))
    bits.extend([0] * terminator_len)

    # Pad to a whole byte boundary
    while len(bits) % 8 != 0:
        bits.append(0)

    # Convert bitstream to bytes
    data_cw: list[int] = []
    for i in range(0, len(bits), 8):
        byte_val = 0
        for j in range(8):
            byte_val = (byte_val << 1) | bits[i + j]
        data_cw.append(byte_val)

    # Pad alternating 0xEC, 0x11 codewords up to total_data_cw
    pad_bytes = (0xEC, 0x11)
    pad_idx = 0
    while len(data_cw) < total_data_cw:
        data_cw.append(pad_bytes[pad_idx])
        pad_idx ^= 1

    # Split data codewords into RS blocks and generate ECC codewords per block
    data_blocks: list[list[int]] = []
    ecc_blocks: list[list[int]] = []
    cursor = 0
    for block_count, block_len in block_groups:
        for _ in range(block_count):
            blk = data_cw[cursor : cursor + block_len]
            cursor += block_len
            data_blocks.append(blk)
            ecc_blocks.append(_rs_encode(blk, ecc_per_block))

    # Interleave data codewords column-by-column across all blocks, then ECC codewords
    interleaved: list[int] = []
    max_data_len = max(len(b) for b in data_blocks)
    for col in range(max_data_len):
        for blk in data_blocks:
            if col < len(blk):
                interleaved.append(blk[col])

    for col in range(ecc_per_block):
        for ecc in ecc_blocks:
            interleaved.append(ecc[col])

    return interleaved


def _format_bits_ecc_l(mask_id: int) -> int:
    """Compute the 15-bit masked BCH format information word for ECC-L (01) and mask_id."""
    # ECC L indicator is 01 (2 bits) followed by 3-bit mask_id
    data = (0b01 << 3) | (mask_id & 0x07)
    rem = data << 10
    # Generator polynomial G(x) = x^10 + x^8 + x^5 + x^4 + x^2 + x + 1 -> 0b10100110111
    gen = 0b10100110111
    for bit in range(14, 9, -1):
        if (rem >> bit) & 1:
            rem ^= gen << (bit - 10)
    raw = (data << 10) | rem
    return raw ^ 0b101010000010010


def _version_bits(version: int) -> int:
    """Compute the 18-bit Golay(18,6) version information word for versions >= 7."""
    rem = version << 12
    # Generator polynomial = x^12 + x^11 + x^10 + x^9 + x^8 + x^5 + x^2 + 1 -> 0x1F25
    gen = 0x1F25
    for bit in range(17, 11, -1):
        if (rem >> bit) & 1:
            rem ^= gen << (bit - 12)
    return (version << 12) | rem


def _mask_condition(mask_id: int, r: int, c: int) -> bool:
    """Return True if data module at (row r, col c) should be inverted for mask_id."""
    if mask_id == 0:
        return (r + c) % 2 == 0
    if mask_id == 1:
        return r % 2 == 0
    if mask_id == 2:
        return c % 3 == 0
    if mask_id == 3:
        return (r + c) % 3 == 0
    if mask_id == 4:
        return ((r // 2) + (c // 3)) % 2 == 0
    if mask_id == 5:
        return ((r * c) % 2 + (r * c) % 3) == 0
    if mask_id == 6:
        return (((r * c) % 2) + ((r * c) % 3)) % 2 == 0
    if mask_id == 7:
        return (((r + c) % 2) + ((r * c) % 3)) % 2 == 0
    raise ValueError(f"Unsupported mask id: {mask_id}")


def _build_base_matrix(version: int) -> tuple[list[list[bool]], list[list[bool]]]:
    """Create the initial QR matrix with all fixed function patterns and occupancy mask."""
    size = 17 + 4 * version
    modules = [[False] * size for _ in range(size)]
    is_function = [[False] * size for _ in range(size)]

    def _set_func(row: int, col: int, dark: bool) -> None:
        if 0 <= row < size and 0 <= col < size:
            modules[row][col] = dark
            is_function[row][col] = True

    def _draw_finder(top: int, left: int) -> None:
        # Draw 7x7 finder plus 1-module white separator ring around the outside
        for dr in range(-1, 8):
            for dc in range(-1, 8):
                r, c = top + dr, left + dc
                if not (0 <= r < size and 0 <= c < size):
                    continue
                if dr in (-1, 7) or dc in (-1, 7):
                    _set_func(r, c, False)
                else:
                    dark = dr in (0, 6) or dc in (0, 6) or (2 <= dr <= 4 and 2 <= dc <= 4)
                    _set_func(r, c, dark)

    _draw_finder(0, 0)
    _draw_finder(0, size - 7)
    _draw_finder(size - 7, 0)

    # Alignment patterns (skip corners overlapping finder patterns)
    align_centers = _VERSION_SPECS[version][4]
    if align_centers:
        for cr in align_centers:
            for cc in align_centers:
                # Finder zones occupy [0..7] or [size-8..size-1]
                in_tl = cr <= 7 and cc <= 7
                in_tr = cr <= 7 and cc >= size - 8
                in_bl = cr >= size - 8 and cc <= 7
                if in_tl or in_tr or in_bl:
                    continue
                for dr in range(-2, 3):
                    for dc in range(-2, 3):
                        dark = abs(dr) == 2 or abs(dc) == 2 or (dr == 0 and dc == 0)
                        _set_func(cr + dr, cc + dc, dark)

    # Timing patterns along row 6 and col 6 between finder patterns
    for i in range(8, size - 8):
        dark = (i % 2) == 0
        if not is_function[6][i]:
            _set_func(6, i, dark)
        if not is_function[i][6]:
            _set_func(i, 6, dark)

    # Mandatory always-dark module at (4*version + 9, 8)
    _set_func(4 * version + 9, 8, True)

    # Reserve format information strips (filled after mask evaluation)
    for i in range(9):
        if i != 6:
            _set_func(8, i, False)
            _set_func(i, 8, False)
    for i in range(8):
        _set_func(8, size - 1 - i, False)
    for i in range(7):
        _set_func(size - 1 - i, 8, False)

    # Version information blocks for version >= 7
    if version >= 7:
        vbits = _version_bits(version)
        for i in range(18):
            bit = bool((vbits >> i) & 1)
            a = i // 3
            b = i % 3
            _set_func(a, size - 11 + b, bit)
            _set_func(size - 11 + b, a, bit)

    return modules, is_function


def _place_codewords(
    modules: list[list[bool]],
    is_function: list[list[bool]],
    codewords: list[int],
    remainder_bits: int,
) -> None:
    """Place interleaved data/ECC bits onto non-function modules in zigzag scan order."""
    size = len(modules)
    all_bits: list[bool] = []
    for cw in codewords:
        for shift in range(7, -1, -1):
            all_bits.append(bool((cw >> shift) & 1))
    all_bits.extend([False] * remainder_bits)

    bit_idx = 0
    upward = True
    col = size - 1
    while col > 0:
        if col == 6:
            # Column 6 is reserved for the vertical timing strip; skip it
            col -= 1
        rows = range(size - 1, -1, -1) if upward else range(size)
        for row in rows:
            for dc in (0, -1):
                c = col + dc
                if not is_function[row][c]:
                    if bit_idx < len(all_bits):
                        modules[row][c] = all_bits[bit_idx]
                        bit_idx += 1
                    else:
                        modules[row][c] = False
        upward = not upward
        col -= 2


def _apply_format_info(modules: list[list[bool]], mask_id: int) -> None:
    """Write the 15-bit format info word for ECC-L and mask_id into both format regions."""
    size = len(modules)
    fbits = _format_bits_ecc_l(mask_id)

    for i in range(15):
        bit = bool((fbits >> i) & 1)
        # First copy around top-left finder
        if i < 6:
            modules[8][i] = bit
        elif i < 8:
            modules[8][i + 1] = bit
        elif i == 8:
            modules[7][8] = bit
        else:
            modules[14 - i][8] = bit

        # Second copy split between bottom-left and top-right finders
        if i < 8:
            modules[size - 1 - i][8] = bit if i < 7 else modules[size - 1 - i][8]
            if i < 7:
                modules[size - 1 - i][8] = bit
            else:
                modules[8][size - 8] = bit
        else:
            modules[8][size - 15 + i] = bit


def _penalty_score(modules: list[list[bool]]) -> int:
    """Evaluate ISO/IEC 18004 mask penalty (Rules 1-4) — lower score is better."""
    size = len(modules)
    score = 0

    # Rule 1: 5+ consecutive same-color modules in rows or columns
    for r in range(size):
        run_color = modules[r][0]
        run_len = 1
        for c in range(1, size):
            if modules[r][c] == run_color:
                run_len += 1
            else:
                if run_len >= 5:
                    score += 3 + (run_len - 5)
                run_color = modules[r][c]
                run_len = 1
        if run_len >= 5:
            score += 3 + (run_len - 5)

    for c in range(size):
        run_color = modules[0][c]
        run_len = 1
        for r in range(1, size):
            if modules[r][c] == run_color:
                run_len += 1
            else:
                if run_len >= 5:
                    score += 3 + (run_len - 5)
                run_color = modules[r][c]
                run_len = 1
        if run_len >= 5:
            score += 3 + (run_len - 5)

    # Rule 2: 2x2 blocks of identical color
    for r in range(size - 1):
        row0 = modules[r]
        row1 = modules[r + 1]
        for c in range(size - 1):
            v = row0[c]
            if v == row0[c + 1] == row1[c] == row1[c + 1]:
                score += 3

    # Rule 3: 1:1:3:1:1 finder-like patterns in rows or columns
    pat1 = (True, False, True, True, True, False, True, False, False, False, False)
    pat2 = (False, False, False, False, True, False, True, True, True, False, True)
    for r in range(size):
        row = modules[r]
        for c in range(size - 10):
            seg = tuple(row[c : c + 11])
            if seg in (pat1, pat2):
                score += 40
    for c in range(size):
        for r in range(size - 10):
            seg = tuple(modules[r + k][c] for k in range(11))
            if seg in (pat1, pat2):
                score += 40

    # Rule 4: Deviation from 50% dark module ratio
    dark_count = sum(1 for row in modules for val in row if val)
    total = size * size
    pct = (dark_count * 100) // total
    prev_mult5 = (pct // 5) * 5
    next_mult5 = prev_mult5 + 5
    k = min(abs(prev_mult5 - 50) // 5, abs(next_mult5 - 50) // 5)
    score += k * 10

    return score


def generate_qr_matrix(data: str) -> list[list[bool]]:
    """Encode a UTF-8 string as a square QR Code boolean matrix (True = dark module)."""
    payload = data.encode("utf-8")
    version = _select_version(len(payload))
    codewords = _encode_codewords(payload, version)
    remainder_bits = _VERSION_SPECS[version][3]

    base_modules, is_function = _build_base_matrix(version)
    _place_codewords(base_modules, is_function, codewords, remainder_bits)

    size = len(base_modules)
    best_matrix: list[list[bool]] | None = None
    best_score = 1 << 30

    # Evaluate all 8 standard data masks and keep the lowest-penalty pattern
    for mask_id in range(8):
        candidate = [list(row) for row in base_modules]
        for r in range(size):
            for c in range(size):
                if not is_function[r][c] and _mask_condition(mask_id, r, c):
                    candidate[r][c] = not candidate[r][c]
        _apply_format_info(candidate, mask_id)
        score = _penalty_score(candidate)
        if score < best_score:
            best_score = score
            best_matrix = candidate

    assert best_matrix is not None
    return best_matrix


def qr_matrix_to_luminance_bytes(matrix: list[list[bool]], quiet_zone: int = 4) -> tuple[int, bytes]:
    """Convert a QR matrix into bottom-up 8-bit luminance pixels with white quiet zone.

    Kivy/OpenGL textures store row 0 at the bottom, so rows are reversed vertically.
    Returns (dimension_px, raw_luminance_bytes).
    """
    n = len(matrix)
    total = n + 2 * quiet_zone
    out = bytearray([0xFF] * (total * total))
    # Reverse rows so top of QR code maps to the top edge of an OpenGL texture
    for r_idx, row in enumerate(reversed(matrix)):
        y = quiet_zone + r_idx
        row_offset = y * total + quiet_zone
        for c_idx, dark in enumerate(row):
            if dark:
                out[row_offset + c_idx] = 0x00
    return total, bytes(out)
