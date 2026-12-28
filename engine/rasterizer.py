"""Zero-dependency pure-stdlib RGB BitmapCanvas & PNG encoder."""

from __future__ import annotations

import math
import random
import struct
import zlib

FONT_5X7: dict[str, list[str]] = {
    "A": ["01110", "10001", "10001", "11111", "10001", "10001", "10001"],
    "B": ["11110", "10001", "10001", "11110", "10001", "10001", "11110"],
    "C": ["01111", "10000", "10000", "10000", "10000", "10000", "01111"],
    "D": ["11110", "10001", "10001", "10001", "10001", "10001", "11110"],
    "E": ["11111", "10000", "10000", "11110", "10000", "10000", "11111"],
    "F": ["11111", "10000", "10000", "11110", "10000", "10000", "10000"],
    "G": ["01111", "10000", "10000", "10111", "10001", "10001", "01111"],
    "H": ["10001", "10001", "10001", "11111", "10001", "10001", "10001"],
    "I": ["11111", "00100", "00100", "00100", "00100", "00100", "11111"],
    "J": ["00111", "00010", "00010", "00010", "10010", "10010", "01100"],
    "K": ["10001", "10010", "10100", "11000", "10100", "10010", "10001"],
    "L": ["10000", "10000", "10000", "10000", "10000", "10000", "11111"],
    "M": ["10001", "11011", "10101", "10101", "10001", "10001", "10001"],
    "N": ["10001", "11001", "10101", "10011", "10001", "10001", "10001"],
    "O": ["01110", "10001", "10001", "10001", "10001", "10001", "01110"],
    "P": ["11110", "10001", "10001", "11110", "10000", "10000", "10000"],
    "Q": ["01110", "10001", "10001", "10001", "10101", "10010", "01101"],
    "R": ["11110", "10001", "10001", "11110", "10100", "10010", "10001"],
    "S": ["01111", "10000", "10000", "01110", "00001", "00001", "11110"],
    "T": ["11111", "00100", "00100", "00100", "00100", "00100", "00100"],
    "U": ["10001", "10001", "10001", "10001", "10001", "10001", "01110"],
    "V": ["10001", "10001", "10001", "10001", "01010", "01010", "00100"],
    "W": ["10001", "10001", "10001", "10101", "10101", "11011", "10001"],
    "X": ["10001", "10001", "01010", "00100", "01010", "10001", "10001"],
    "Y": ["10001", "10001", "01010", "00100", "00100", "00100", "00100"],
    "Z": ["11111", "00001", "00010", "00100", "01000", "10000", "11111"],
    "0": ["01110", "10011", "10101", "10101", "11001", "10001", "01110"],
    "1": ["00100", "01100", "00100", "00100", "00100", "00100", "01110"],
    "2": ["01110", "10001", "00001", "00110", "01000", "10000", "11111"],
    "3": ["11110", "00001", "00001", "01110", "00001", "00001", "11110"],
    "4": ["00010", "00110", "01010", "10010", "11111", "00010", "00010"],
    "5": ["11111", "10000", "11110", "00001", "00001", "10001", "01110"],
    "6": ["01110", "10000", "11110", "10001", "10001", "10001", "01110"],
    "7": ["11111", "00001", "00010", "00100", "01000", "01000", "01000"],
    "8": ["01110", "10001", "10001", "01110", "10001", "10001", "01110"],
    "9": ["01110", "10001", "10001", "01111", "00001", "00001", "01110"],
    ".": ["00000", "00000", "00000", "00000", "00000", "01100", "01100"],
    "%": ["11001", "11010", "00100", "00100", "01011", "10011", "00000"],
    "/": ["00001", "00010", "00100", "00100", "01000", "10000", "00000"],
    "\\": ["10000", "01000", "00100", "00100", "00010", "00001", "00000"],
    "-": ["00000", "00000", "00000", "11111", "00000", "00000", "00000"],
    ":": ["00000", "00100", "00100", "00000", "00100", "00100", "00000"],
    "(": ["00010", "00100", "01000", "01000", "01000", "00100", "00010"],
    ")": ["01000", "00100", "00010", "00010", "00010", "00100", "01000"],
    "[": ["01110", "01000", "01000", "01000", "01000", "01000", "01110"],
    "]": ["01110", "00010", "00010", "00010", "00010", "00010", "01110"],
    "+": ["00000", "00100", "00100", "11111", "00100", "00100", "00000"],
    "=": ["00000", "00000", "11111", "00000", "11111", "00000", "00000"],
    ">": ["00000", "01000", "00100", "00010", "00100", "01000", "00000"],
    "<": ["00000", "00010", "00100", "01000", "00100", "00010", "00000"],
    "!": ["00100", "00100", "00100", "00100", "00100", "00000", "00100"],
    ",": ["00000", "00000", "00000", "00000", "00100", "00100", "01000"],
    "_": ["00000", "00000", "00000", "00000", "00000", "00000", "11111"],
    " ": ["00000", "00000", "00000", "00000", "00000", "00000", "00000"],
}


class BitmapCanvas:
    """Pure-Python RGB pixel canvas supporting shapes, text, grain, and PNG encoding."""

    def __init__(self, width: int, height: int, bg_rgb: tuple[int, int, int] = (7, 11, 20)) -> None:
        self.width = int(width)
        self.height = int(height)
        self.buf = bytearray(self.width * self.height * 3)
        self.fill_rect(0, 0, self.width, self.height, bg_rgb)

    def set_px(self, x: int, y: int, rgb: tuple[int, int, int], alpha: float = 1.0) -> None:
        if 0 <= x < self.width and 0 <= y < self.height:
            idx = (y * self.width + x) * 3
            if alpha >= 0.999:
                self.buf[idx], self.buf[idx + 1], self.buf[idx + 2] = rgb[0], rgb[1], rgb[2]
            else:
                ia = 1.0 - alpha
                self.buf[idx] = int(self.buf[idx] * ia + rgb[0] * alpha)
                self.buf[idx + 1] = int(self.buf[idx + 1] * ia + rgb[1] * alpha)
                self.buf[idx + 2] = int(self.buf[idx + 2] * ia + rgb[2] * alpha)

    def fill_rect(
        self, x0: int, y0: int, rw: int, rh: int, rgb: tuple[int, int, int], alpha: float = 1.0
    ) -> None:
        x_start, x_end = max(0, int(x0)), min(self.width, int(x0 + rw))
        y_start, y_end = max(0, int(y0)), min(self.height, int(y0 + rh))
        if alpha >= 0.999:
            row_bytes = bytes(rgb) * max(0, x_end - x_start)
            if not row_bytes:
                return
            for yy in range(y_start, y_end):
                off = (yy * self.width + x_start) * 3
                self.buf[off : off + len(row_bytes)] = row_bytes
        else:
            for yy in range(y_start, y_end):
                for xx in range(x_start, x_end):
                    self.set_px(xx, yy, rgb, alpha)

    def stroke_rect(
        self, x0: int, y0: int, rw: int, rh: int, rgb: tuple[int, int, int], thick: int = 1
    ) -> None:
        t = max(1, int(thick))
        self.fill_rect(x0, y0, rw, t, rgb)
        self.fill_rect(x0, y0 + rh - t, rw, t, rgb)
        self.fill_rect(x0, y0, t, rh, rgb)
        self.fill_rect(x0 + rw - t, y0, t, rh, rgb)

    def fill_circle(
        self, cx: float, cy: float, r: float, rgb: tuple[int, int, int], alpha: float = 1.0
    ) -> None:
        ri = int(math.ceil(r)) + 1
        icx, icy = int(round(cx)), int(round(cy))
        for dy in range(-ri, ri + 1):
            for dx in range(-ri, ri + 1):
                d = math.hypot((icx + dx) - cx, (icy + dy) - cy)
                if d <= r + 0.5:
                    aa = min(1.0, max(0.0, r + 0.5 - d)) * alpha
                    if aa > 0.02:
                        self.set_px(icx + dx, icy + dy, rgb, aa)

    def stroke_circle(
        self, cx: float, cy: float, r: float, rgb: tuple[int, int, int], thick: float = 2.0
    ) -> None:
        ri = int(math.ceil(r + thick)) + 1
        icx, icy = int(round(cx)), int(round(cy))
        half_t = max(0.5, thick * 0.5)
        for dy in range(-ri, ri + 1):
            for dx in range(-ri, ri + 1):
                d = abs(math.hypot((icx + dx) - cx, (icy + dy) - cy) - r)
                if d <= half_t + 0.5:
                    aa = min(1.0, max(0.0, half_t + 0.5 - d))
                    if aa > 0.02:
                        self.set_px(icx + dx, icy + dy, rgb, aa)

    def draw_line(
        self,
        x1: float,
        y1: float,
        x2: float,
        y2: float,
        rgb: tuple[int, int, int],
        thick: float = 1.5,
        dashed: bool = False,
    ) -> None:
        steps = int(max(abs(x2 - x1), abs(y2 - y1)) * 2) + 1
        rad = max(0, int(math.ceil(thick)))
        for s in range(steps + 1):
            if dashed and (s // 8) % 2 == 1:
                continue
            t = s / steps
            px = x1 + t * (x2 - x1)
            py = y1 + t * (y2 - y1)
            ix, iy = int(round(px)), int(round(py))
            for dy in range(-rad, rad + 1):
                for dx in range(-rad, rad + 1):
                    dist = math.hypot(dx, dy)
                    if dist <= thick:
                        self.set_px(ix + dx, iy + dy, rgb, 0.85 if dist > thick - 0.5 else 1.0)

    def fill_poly(
        self, pts: list[tuple[float, float]], rgb: tuple[int, int, int], alpha: float = 1.0
    ) -> None:
        if len(pts) < 3:
            return
        min_y = max(0, int(min(p[1] for p in pts)))
        max_y = min(self.height - 1, int(max(p[1] for p in pts)))
        n = len(pts)
        for yy in range(min_y, max_y + 1):
            xs = []
            for i in range(n):
                x1, y1 = pts[i]
                x2, y2 = pts[(i + 1) % n]
                if (y1 <= yy < y2) or (y2 <= yy < y1):
                    xs.append(x1 + (yy - y1) * (x2 - x1) / (y2 - y1))
            xs.sort()
            for k in range(0, len(xs) - 1, 2):
                for xx in range(max(0, int(xs[k])), min(self.width, int(xs[k + 1]) + 1)):
                    self.set_px(xx, yy, rgb, alpha)

    def draw_text(
        self,
        x: int,
        y: int,
        text: str,
        rgb: tuple[int, int, int],
        scale: int = 2,
        center: bool = False,
    ) -> None:
        up = text.upper()
        tot_w = len(up) * (6 * scale) - scale
        sx = x - tot_w // 2 if center else x
        for ch_i, ch in enumerate(up):
            glyph = FONT_5X7.get(ch, FONT_5X7[" "])
            gx = sx + ch_i * 6 * scale
            for r_i, row_bits in enumerate(glyph):
                for c_i, bit in enumerate(row_bits):
                    if bit == "1":
                        self.fill_rect(gx + c_i * scale, y + r_i * scale, scale, scale, rgb)

    def add_visual_grain(self, seed: int, amplitude: int = 3) -> None:
        """Apply subtle deterministic sensor scanline/grain noise to thwart rigid pixel scraping.

        Accepts full 32/64-bit integer seeds (e.g. HMAC-derived per-frame digests).
        """
        seed_u64 = int(seed) & 0xFFFFFFFFFFFFFFFF
        amp = max(0, int(amplitude))
        rng = random.Random(seed_u64)
        scan_phase = seed_u64 & 3
        # Apply subtle horizontal scanline modulation + sparse pixel grain
        for y in range(self.height):
            line_delta = -1 if (y % 4 == scan_phase) else 0
            row_off = y * self.width * 3
            if line_delta != 0:
                for i in range(row_off, row_off + self.width * 3):
                    v = self.buf[i] + line_delta
                    self.buf[i] = 0 if v < 0 else (255 if v > 255 else v)
            # Sparse salt-pepper dither on ~8% of pixels
            if amp > 0:
                for _ in range(self.width // 12):
                    x = rng.randrange(self.width)
                    d = rng.randint(-amp, amp)
                    off = row_off + x * 3
                    for c in range(3):
                        v = self.buf[off + c] + d
                        self.buf[off + c] = 0 if v < 0 else (255 if v > 255 else v)

    def to_png_bytes(self) -> bytes:
        raw_rows = bytearray()
        stride = self.width * 3
        for y in range(self.height):
            raw_rows.append(0)
            raw_rows.extend(self.buf[y * stride : (y + 1) * stride])

        def png_chunk(tag: bytes, data: bytes) -> bytes:
            crc = zlib.crc32(tag + data) & 0xFFFFFFFF
            return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

        ihdr = struct.pack(">IIBBBBB", self.width, self.height, 8, 2, 0, 0, 0)
        idat = zlib.compress(bytes(raw_rows), level=6)
        return b"\x89PNG\r\n\x1a\n" + png_chunk(b"IHDR", ihdr) + png_chunk(b"IDAT", idat) + png_chunk(b"IEND", b"")
