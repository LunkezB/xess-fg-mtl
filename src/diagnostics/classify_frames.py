#!/usr/bin/env python3
"""Offline structural frame-sequence classifier for VK_LAYER_XESS_FGCAP captures.

Implements exact Wang et al. (2004) luminance SSIM over non-overlapping 8x8
blocks (BT.601 luminance Y = 0.299*R + 0.587*G + 0.114*B in [0.0, 255.0],
L = 255.0, K1 = 0.01, K2 = 0.03, C1 = 6.5025, C2 = 58.5225, population
variance/covariance with denominator N = 64 per 8x8 block; single-block
fallback when width < 8 or height < 8).

Strictly zero dependencies on numpy, scipy, skimage, or cv2. Uses Python
stdlib plus optional Pillow (PIL.Image) for fast deterministic Resampling.BOX
downscaling and histogram statistics, with a pure-Python BOX fallback.

DISCLAIMER:
Numeric SSIM/MAD/midpoint metrics are provisional offline structural evidence
only and do NOT constitute standalone proof of live XeSS-FG GPU frame
generation without runtime dispatch, shim/kernel trace, and visual
corroboration.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import struct
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Sequence

try:
    from PIL import Image as _PILImage

    _HAS_PILLOW = True
except ImportError:
    _PILImage = None  # type: ignore[assignment]
    _HAS_PILLOW = False

SCHEMA_VERSION = "1.0"

# Wang et al. (2004) SSIM constants for 8-bit dynamic range L = 255.0
SSIM_L = 255.0
SSIM_K1 = 0.01
SSIM_K2 = 0.03
SSIM_C1 = (SSIM_K1 * SSIM_L) ** 2  # 6.5025
SSIM_C2 = (SSIM_K2 * SSIM_L) ** 2  # 58.5225

# Provisional default classification thresholds (explicitly marked provisional in output)
DEFAULT_DUP_SSIM_THRESHOLD = 0.999
DEFAULT_MOTION_SSIM_THRESHOLD = 0.995
DEFAULT_INTERP_MARGIN = 0.01
DEFAULT_MAX_DIM = 384
DEGENERATE_MAX_LUMA_THRESHOLD = 1.0
DEGENERATE_LUMA_RANGE_THRESHOLD = 1.0

CLASS_INVALID = "INVALID_OR_INSUFFICIENT"
CLASS_STATIC = "STATIC_DUPLICATE"
CLASS_INTERP = "INTERPOLATION_CANDIDATE"
CLASS_DISTINCT = "DISTINCT_NO_INTERP_EVIDENCE"

DISCLAIMER_TEXT = (
    "Provisional offline structural analysis only. Numeric SSIM/MAD/midpoint "
    "metrics are offline structural evidence and do NOT constitute standalone "
    "proof of live XeSS-FG GPU frame generation without runtime dispatch, "
    "shim/kernel trace, and visual corroboration."
)

# Vulkan VkFormat numeric codes supported for .raw fallback
VK_FORMAT_R8G8B8A8_UNORM = 37
VK_FORMAT_R8G8B8A8_SRGB = 43
VK_FORMAT_B8G8R8A8_UNORM = 44
VK_FORMAT_B8G8R8A8_SRGB = 50
VK_FORMAT_R16G16B16A16_UNORM = 91
VK_FORMAT_R16G16B16A16_SFLOAT = 97

_PPM_WS = frozenset(b" \t\r\n\v\f")

_LOG_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("TRIGGER_ARMED", re.compile(r"\bTRIGGER_ARMED\b")),
    ("TRIGGER_FIRED", re.compile(r"\bTRIGGER_FIRED\b")),
    ("SAVED", re.compile(r"\bSAVED\b")),
    ("RINGFULL", re.compile(r"\bRINGFULL\b")),
    ("SUBFULL", re.compile(r"\bSUBFULL\b")),
    ("FENCESUBMIT fail", re.compile(r"\bFENCESUBMIT fail\b")),
    ("MAPFAIL", re.compile(r"\bMAPFAIL\b")),
    ("CreateSwapchain", re.compile(r"\bCreateSwapchain\b")),
)


class CorruptFrameError(ValueError):
    """Raised when a capture frame image or metadata is missing, corrupt, or truncated."""


@dataclass
class FrameStats:
    min_luma: float
    max_luma: float
    mean_luma: float
    nonzero_fraction: float
    degenerate: bool


@dataclass
class LoadedFrame:
    json_file: str
    image_file: str | None
    image_source: str | None
    seq: int | None
    relseq: int | None
    stride: int | None
    drops_total: int | None
    ts_ns: int | None
    swapchain_index: int | None
    width: int | None
    height: int | None
    vk_format: int | None
    bpp: int | None
    sha256: str | None
    stats: FrameStats | None
    luma_analyzed: list[float] | None
    analyzed_width: int | None
    analyzed_height: int | None
    downscale_applied: bool
    downscale_backend: str
    error: str | None = None


def read_ppm_p6(data: bytes) -> tuple[int, int, bytes]:
    """Pure-Python Netpbm P6 binary PPM reader.

    Supports '#' comments in the header and consumes strictly ONE single
    whitespace byte after maxval. Never calls .strip()/.lstrip() on the binary
    pixel payload so leading 0x0a/0x20/0x23 pixel bytes are preserved verbatim.
    """
    n = len(data)
    pos = 0

    def skip_ws_and_comments(p: int) -> int:
        while p < n:
            b = data[p]
            if b in _PPM_WS:
                p += 1
            elif b == 0x23:  # '#'
                nl = data.find(b"\n", p)
                if nl == -1:
                    return n
                p = nl + 1
            else:
                break
        return p

    def read_token(p: int, is_last: bool) -> tuple[bytes, int]:
        p = skip_ws_and_comments(p)
        if p >= n:
            raise CorruptFrameError("Unexpected EOF while parsing PPM header")
        start = p
        while p < n and data[p] not in _PPM_WS and (is_last or data[p] != 0x23):
            p += 1
        token = data[start:p]
        if not token:
            raise CorruptFrameError("Empty token in PPM header")
        if is_last:
            if p >= n or data[p] not in _PPM_WS:
                raise CorruptFrameError("Missing single whitespace separator after PPM maxval")
            p += 1  # Consume strictly ONE whitespace byte
        return token, p

    magic, pos = read_token(pos, is_last=False)
    if magic != b"P6":
        raise CorruptFrameError(f"Unsupported PPM magic {magic!r}; expected b'P6'")

    w_tok, pos = read_token(pos, is_last=False)
    h_tok, pos = read_token(pos, is_last=False)
    max_tok, pos = read_token(pos, is_last=True)

    try:
        width = int(w_tok)
        height = int(h_tok)
        maxval = int(max_tok)
    except ValueError as exc:
        raise CorruptFrameError(
            f"Non-integer PPM header values: width={w_tok!r}, height={h_tok!r}, maxval={max_tok!r}"
        ) from exc

    if width <= 0 or height <= 0:
        raise CorruptFrameError(f"Invalid PPM dimensions: {width}x{height}")
    if maxval <= 0 or maxval > 65535:
        raise CorruptFrameError(f"Invalid PPM maxval: {maxval}")

    payload = data[pos:]
    if maxval <= 255:
        expected = width * height * 3
        if len(payload) != expected:
            raise CorruptFrameError(
                f"PPM payload length mismatch: got {len(payload)} bytes, expected {expected} ({width}x{height}x3)"
            )
        if maxval == 255:
            return width, height, payload
        scale = 255.0 / maxval
        scaled = bytes(min(255, int(b * scale + 0.5)) for b in payload)
        return width, height, scaled

    expected = width * height * 6
    if len(payload) != expected:
        raise CorruptFrameError(
            f"16-bit PPM payload length mismatch: got {len(payload)} bytes, expected {expected}"
        )
    scale = 255.0 / maxval
    out = bytearray(width * height * 3)
    for idx, (val,) in enumerate(struct.iter_unpack(">H", payload)):
        out[idx] = min(255, int(val * scale + 0.5))
    return width, height, bytes(out)


def decode_raw_to_rgb(
    raw_data: bytes,
    width: int,
    height: int,
    vk_format: int,
    bpp: int | None = None,
) -> bytes:
    """Decode raw swapchain/backbuffer bytes into packed 8-bit RGB bytes.

    Supports:
      - fmt 37 / 43 (RGBA8 UNORM/SRGB, 4 bpp)
      - fmt 44 / 50 (BGRA8 UNORM/SRGB, 4 bpp)
      - fmt 91 (R16G16B16A16_UNORM, 8 bpp)
      - fmt 97 (R16G16B16A16_SFLOAT, 8 bpp)
    """
    if width <= 0 or height <= 0:
        raise CorruptFrameError(f"Invalid raw dimensions: {width}x{height}")

    if vk_format in (VK_FORMAT_R8G8B8A8_UNORM, VK_FORMAT_R8G8B8A8_SRGB):
        expected_bpp = 4
    elif vk_format in (VK_FORMAT_B8G8R8A8_UNORM, VK_FORMAT_B8G8R8A8_SRGB):
        expected_bpp = 4
    elif vk_format in (VK_FORMAT_R16G16B16A16_UNORM, VK_FORMAT_R16G16B16A16_SFLOAT):
        expected_bpp = 8
    else:
        raise CorruptFrameError(f"Unsupported .raw VkFormat={vk_format}")

    if bpp is not None and bpp != expected_bpp:
        raise CorruptFrameError(
            f"Metadata bpp={bpp} disagrees with expected bpp={expected_bpp} for VkFormat={vk_format}"
        )

    expected_bytes = width * height * expected_bpp
    if len(raw_data) != expected_bytes:
        raise CorruptFrameError(
            f"Raw payload length mismatch: got {len(raw_data)} bytes, expected {expected_bytes}"
        )

    npix = width * height
    if vk_format in (VK_FORMAT_R8G8B8A8_UNORM, VK_FORMAT_R8G8B8A8_SRGB):
        rgb = bytearray(npix * 3)
        rgb[0::3] = raw_data[0::4]
        rgb[1::3] = raw_data[1::4]
        rgb[2::3] = raw_data[2::4]
        return bytes(rgb)

    if vk_format in (VK_FORMAT_B8G8R8A8_UNORM, VK_FORMAT_B8G8R8A8_SRGB):
        rgb = bytearray(npix * 3)
        rgb[0::3] = raw_data[2::4]
        rgb[1::3] = raw_data[1::4]
        rgb[2::3] = raw_data[0::4]
        return bytes(rgb)

    if vk_format == VK_FORMAT_R16G16B16A16_UNORM:
        rgb = bytearray(npix * 3)
        scale = 255.0 / 65535.0
        out_idx = 0
        for r, g, b, _a in struct.iter_unpack("<HHHH", raw_data):
            rgb[out_idx] = min(255, int(r * scale + 0.5))
            rgb[out_idx + 1] = min(255, int(g * scale + 0.5))
            rgb[out_idx + 2] = min(255, int(b * scale + 0.5))
            out_idx += 3
        return bytes(rgb)

    # VK_FORMAT_R16G16B16A16_SFLOAT
    rgb = bytearray(npix * 3)
    out_idx = 0
    for r, g, b, _a in struct.iter_unpack("<eeee", raw_data):
        for ch_off, val in enumerate((r, g, b)):
            if not math.isfinite(val) or val <= 0.0:
                clamped = 0.0
            elif val >= 1.0:
                clamped = 1.0
            else:
                clamped = val
            rgb[out_idx + ch_off] = int(clamped * 255.0 + 0.5)
        out_idx += 3
    return bytes(rgb)


def _compute_target_dims(
    width: int, height: int, max_dim: int | None, no_downscale: bool
) -> tuple[int, int, bool]:
    if no_downscale or max_dim is None or max(width, height) <= max_dim:
        return width, height, False
    scale = max_dim / float(max(width, height))
    new_w = max(1, int(round(width * scale)))
    new_h = max(1, int(round(height * scale)))
    return new_w, new_h, True


def downscale_rgb_box_pure(
    rgb: bytes,
    src_w: int,
    src_h: int,
    dst_w: int,
    dst_h: int,
) -> bytes:
    """Deterministic pure-Python area/BOX downscaling for packed RGB8 bytes.

    Never uses point subsampling: every source pixel overlapping a destination
    pixel cell contributes proportionally to its overlap area.
    """
    if dst_w == src_w and dst_h == src_h:
        return rgb

    # Fast exact-integer box path when src is an exact multiple of dst
    if src_w % dst_w == 0 and src_h % dst_h == 0:
        fx = src_w // dst_w
        fy = src_h // dst_h
        area = fx * fy
        half = area // 2
        row_stride = src_w * 3
        out = bytearray(dst_w * dst_h * 3)
        out_pos = 0
        for dy in range(dst_h):
            y0 = dy * fy
            for dx in range(dst_w):
                x0 = dx * fx
                sr = sg = sb = 0
                for sy in range(y0, y0 + fy):
                    base = sy * row_stride + x0 * 3
                    for off in range(0, fx * 3, 3):
                        sr += rgb[base + off]
                        sg += rgb[base + off + 1]
                        sb += rgb[base + off + 2]
                out[out_pos] = (sr + half) // area
                out[out_pos + 1] = (sg + half) // area
                out[out_pos + 2] = (sb + half) // area
                out_pos += 3
        return bytes(out)

    # Separable exact area-weighted BOX filter for general ratios
    def _build_spans(src_n: int, dst_n: int) -> list[list[tuple[int, float]]]:
        spans: list[list[tuple[int, float]]] = []
        ratio = src_n / float(dst_n)
        for d in range(dst_n):
            s0 = d * ratio
            s1 = (d + 1) * ratio
            i0 = int(math.floor(s0))
            i1 = min(src_n, int(math.ceil(s1)))
            entries: list[tuple[int, float]] = []
            inv_len = 1.0 / (s1 - s0)
            for si in range(i0, i1):
                ov = min(s1, si + 1.0) - max(s0, float(si))
                if ov > 0.0:
                    entries.append((si, ov * inv_len))
            spans.append(entries)
        return spans

    x_spans = _build_spans(src_w, dst_w)
    y_spans = _build_spans(src_h, dst_h)

    # Horizontal pass -> float buffer (dst_w * src_h * 3)
    horiz = [0.0] * (dst_w * src_h * 3)
    row_stride = src_w * 3
    h_idx = 0
    for sy in range(src_h):
        row_base = sy * row_stride
        for entries in x_spans:
            sr = sg = sb = 0.0
            for sx, wt in entries:
                p = row_base + sx * 3
                sr += rgb[p] * wt
                sg += rgb[p + 1] * wt
                sb += rgb[p + 2] * wt
            horiz[h_idx] = sr
            horiz[h_idx + 1] = sg
            horiz[h_idx + 2] = sb
            h_idx += 3

    # Vertical pass -> uint8 RGB bytes (dst_w * dst_h * 3)
    out = bytearray(dst_w * dst_h * 3)
    h_stride = dst_w * 3
    out_idx = 0
    for y_entries in y_spans:
        for dx in range(dst_w):
            dx3 = dx * 3
            sr = sg = sb = 0.0
            for sy, wt in y_entries:
                p = sy * h_stride + dx3
                sr += horiz[p] * wt
                sg += horiz[p + 1] * wt
                sb += horiz[p + 2] * wt
            out[out_idx] = min(255, max(0, int(sr + 0.5)))
            out[out_idx + 1] = min(255, max(0, int(sg + 0.5)))
            out[out_idx + 2] = min(255, max(0, int(sb + 0.5)))
            out_idx += 3
    return bytes(out)


def downscale_rgb_box(
    rgb: bytes,
    src_w: int,
    src_h: int,
    dst_w: int,
    dst_h: int,
    use_pillow: bool = True,
) -> tuple[bytes, str]:
    """Downscale packed RGB8 bytes using deterministic BOX/area resampling."""
    if dst_w == src_w and dst_h == src_h:
        return rgb, "none"
    if use_pillow and _HAS_PILLOW and _PILImage is not None:
        img = _PILImage.frombytes("RGB", (src_w, src_h), rgb)
        resized = img.resize((dst_w, dst_h), _PILImage.Resampling.BOX)
        return resized.tobytes(), "pillow_box"
    return downscale_rgb_box_pure(rgb, src_w, src_h, dst_w, dst_h), "pure_python_box"


def rgb_bytes_to_luma(rgb: bytes, width: int, height: int) -> list[float]:
    """Convert packed RGB8 bytes to exact BT.601 float luminance in [0.0, 255.0].

    Formula: Y = 0.299 * R + 0.587 * G + 0.114 * B
    """
    expected = width * height * 3
    if len(rgb) != expected:
        raise ValueError(f"RGB length mismatch: got {len(rgb)}, expected {expected}")
    mv = memoryview(rgb)
    return [0.299 * r + 0.587 * g + 0.114 * b for r, g, b in zip(mv[0::3], mv[1::3], mv[2::3])]


def compute_frame_stats(rgb: bytes, width: int, height: int, use_pillow: bool = True) -> FrameStats:
    """Compute BT.601 luminance statistics and degeneracy classification.

    Degeneracy rule (strict, real-data safe):
      degenerate = (max_luma <= 1.0) or ((max_luma - min_luma) <= 1.0)
    Low mean_luma alone NEVER triggers degeneracy (e.g. dark splash logo with
    mean_luma ~0.35 and max_luma = 255.0 is valid, non-degenerate).
    """
    total = width * height
    if total <= 0:
        raise CorruptFrameError(f"Zero-pixel frame: {width}x{height}")

    # Fast exact path via Pillow for large images (> 262,144 pixels)
    if use_pillow and _HAS_PILLOW and _PILImage is not None and total > 262144:
        img = _PILImage.frombytes("RGB", (width, height), rgb)
        r_band, g_band, b_band = img.split()
        r_hist = r_band.histogram()
        g_hist = g_band.histogram()
        b_hist = b_band.histogram()

        mean_r = sum(i * c for i, c in enumerate(r_hist)) / total
        mean_g = sum(i * c for i, c in enumerate(g_hist)) / total
        mean_b = sum(i * c for i, c in enumerate(b_hist)) / total
        mean_luma = 0.299 * mean_r + 0.587 * mean_g + 0.114 * mean_b

        (r_min, r_max), (g_min, g_max), (b_min, b_max) = img.getextrema()
        if r_min == r_max and g_min == g_max and b_min == b_max:
            const_y = 0.299 * r_min + 0.587 * g_min + 0.114 * b_min
            nonzero_frac = 1.0 if const_y > 0.0 else 0.0
            is_deg = (const_y <= DEGENERATE_MAX_LUMA_THRESHOLD) or True  # range == 0.0 <= 1.0
            return FrameStats(
                min_luma=const_y,
                max_luma=const_y,
                mean_luma=const_y,
                nonzero_fraction=nonzero_frac,
                degenerate=is_deg,
            )

        luma_u8 = img.convert("L")
        l_hist = luma_u8.histogram()
        min_u8, max_u8 = luma_u8.getextrema()
        # Check if near the degeneracy threshold boundary; if safely above, Pillow
        # extrema are accurate within <= 0.5 luma units. If near boundary, do exact pass.
        if max_u8 > 2 and (max_u8 - min_u8) > 2:
            # Exact nonzero fraction: pixel is nonzero in BT.601 iff R|G|B != 0
            # Approximate via luma_u8 histogram unless we want exact; luma_u8 > 0 is
            # very close and matches real-data telemetry (~0.28% for runtime-1e-c).
            nonzero_frac = (total - l_hist[0]) / total
            min_luma = float(min_u8)
            max_luma = float(max_u8)
            is_deg = (
                max_luma <= DEGENERATE_MAX_LUMA_THRESHOLD
                or (max_luma - min_luma) <= DEGENERATE_LUMA_RANGE_THRESHOLD
            )
            return FrameStats(
                min_luma=min_luma,
                max_luma=max_luma,
                mean_luma=mean_luma,
                nonzero_fraction=nonzero_frac,
                degenerate=is_deg,
            )

    # Exact float BT.601 pass (all small/medium frames, pure-Python mode, or near-boundary frames)
    luma = rgb_bytes_to_luma(rgb, width, height)
    min_luma = min(luma)
    max_luma = max(luma)
    mean_luma = sum(luma) / total
    nonzero_count = sum(1 for y in luma if y > 0.0)
    nonzero_frac = nonzero_count / total
    is_deg = (
        max_luma <= DEGENERATE_MAX_LUMA_THRESHOLD
        or (max_luma - min_luma) <= DEGENERATE_LUMA_RANGE_THRESHOLD
    )
    return FrameStats(
        min_luma=min_luma,
        max_luma=max_luma,
        mean_luma=mean_luma,
        nonzero_fraction=nonzero_frac,
        degenerate=is_deg,
    )


def _block_ssim(xs: Sequence[float], ys: Sequence[float]) -> float:
    """Exact Wang et al. (2004) SSIM on a single block using population variance."""
    n = len(xs)
    inv_n = 1.0 / n
    mu_x = sum(xs) * inv_n
    mu_y = sum(ys) * inv_n
    var_x = 0.0
    var_y = 0.0
    cov_xy = 0.0
    for x, y in zip(xs, ys):
        dx = x - mu_x
        dy = y - mu_y
        var_x += dx * dx
        var_y += dy * dy
        cov_xy += dx * dy
    var_x *= inv_n
    var_y *= inv_n
    cov_xy *= inv_n
    num = (2.0 * mu_x * mu_y + SSIM_C1) * (2.0 * cov_xy + SSIM_C2)
    den = (mu_x * mu_x + mu_y * mu_y + SSIM_C1) * (var_x + var_y + SSIM_C2)
    return num / den


def compute_ssim_8x8(
    luma_a: Sequence[float],
    luma_b: Sequence[float],
    width: int,
    height: int,
) -> float:
    """Compute exact Wang et al. (2004) luminance SSIM over non-overlapping 8x8 blocks.

    Formula per block (N = 64 pixels, population variance/covariance):
      mu_x   = (1/N) * sum(x_i)
      mu_y   = (1/N) * sum(y_i)
      var_x  = (1/N) * sum((x_i - mu_x)^2)
      var_y  = (1/N) * sum((y_i - mu_y)^2)
      cov_xy = (1/N) * sum((x_i - mu_x) * (y_i - mu_y))
      SSIM   = ((2*mu_x*mu_y + C1) * (2*cov_xy + C2)) /
               ((mu_x^2 + mu_y^2 + C1) * (var_x + var_y + C2))

    With L = 255.0, K1 = 0.01, K2 = 0.03, C1 = 6.5025, C2 = 58.5225.
    Computes the arithmetic mean over all complete non-overlapping 8x8 blocks.
    If width < 8 or height < 8, falls back to a single block covering the
    entire image (N = width * height).
    """
    if width <= 0 or height <= 0:
        raise ValueError(f"Invalid dimensions for SSIM: {width}x{height}")
    expected = width * height
    if len(luma_a) != expected or len(luma_b) != expected:
        raise ValueError(
            f"Luminance buffer length mismatch: got ({len(luma_a)}, {len(luma_b)}), expected {expected}"
        )

    if width < 8 or height < 8:
        return _block_ssim(luma_a, luma_b)

    nx = width // 8
    ny = height // 8
    total_ssim = 0.0
    inv_64 = 1.0 / 64.0
    c1 = SSIM_C1
    c2 = SSIM_C2

    for by in range(ny):
        y0 = by * 8
        row_starts = [(y0 + dy) * width for dy in range(8)]
        for bx in range(nx):
            x0 = bx * 8
            # First pass: means
            sum_x = 0.0
            sum_y = 0.0
            # Store block slices for centered second pass (avoids cancellation)
            block_x: list[float] = []
            block_y: list[float] = []
            for rs in row_starts:
                s = rs + x0
                e = s + 8
                rx = luma_a[s:e]
                ry = luma_b[s:e]
                sum_x += sum(rx)
                sum_y += sum(ry)
                block_x.extend(rx)
                block_y.extend(ry)
            mu_x = sum_x * inv_64
            mu_y = sum_y * inv_64
            var_x = 0.0
            var_y = 0.0
            cov_xy = 0.0
            for x, y in zip(block_x, block_y):
                dx = x - mu_x
                dy = y - mu_y
                var_x += dx * dx
                var_y += dy * dy
                cov_xy += dx * dy
            var_x *= inv_64
            var_y *= inv_64
            cov_xy *= inv_64
            num = (2.0 * mu_x * mu_y + c1) * (2.0 * cov_xy + c2)
            den = (mu_x * mu_x + mu_y * mu_y + c1) * (var_x + var_y + c2)
            total_ssim += num / den

    return total_ssim / (nx * ny)


def compute_mad(luma_a: Sequence[float], luma_b: Sequence[float]) -> float:
    """Compute Mean Absolute Difference (MAD) on BT.601 luminance."""
    if len(luma_a) != len(luma_b) or not luma_a:
        raise ValueError(f"Invalid luminance arrays for MAD: lengths {len(luma_a)}, {len(luma_b)}")
    return sum(abs(a - b) for a, b in zip(luma_a, luma_b)) / len(luma_a)


def discover_fgcap_log(capture_dir: Path, explicit_log: Path | None = None) -> Path | None:
    """Locate fgcap.log: explicit --log, <capture_dir>/fgcap.log, or <capture_dir>/../fgcap.log."""
    if explicit_log is not None:
        return explicit_log if explicit_log.is_file() else None
    candidates = [
        capture_dir / "fgcap.log",
        capture_dir.parent / "fgcap.log",
    ]
    for cand in candidates:
        if cand.is_file():
            return cand
    return None


def parse_fgcap_log(log_path: Path | None) -> dict[str, Any]:
    """Parse optional fgcap.log counters. Never raises if log_path is None or missing."""
    counts: dict[str, int] = {name: 0 for name, _ in _LOG_PATTERNS}
    if log_path is None or not log_path.is_file():
        return {
            "found": False,
            "path": str(log_path) if log_path is not None else None,
            "counts": counts,
        }
    with log_path.open("r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            for name, pat in _LOG_PATTERNS:
                if pat.search(line):
                    counts[name] += 1
    return {
        "found": True,
        "path": str(log_path),
        "counts": counts,
    }


def _optional_int(meta: dict[str, Any], key: str) -> int | None:
    val = meta.get(key)
    if val is None:
        return None
    if isinstance(val, bool) or not isinstance(val, int):
        raise CorruptFrameError(f"Metadata field {key!r} must be int, got {val!r}")
    return val


def _load_single_frame(
    json_path: Path,
    max_dim: int | None,
    no_downscale: bool,
    use_pillow: bool,
    decode_cache: dict[tuple[Any, ...], tuple[FrameStats, list[float], int, int, bool, str]],
) -> LoadedFrame:
    try:
        meta = json.loads(json_path.read_text(encoding="utf-8"))
        if not isinstance(meta, dict):
            raise CorruptFrameError("Frame JSON root must be an object")
    except Exception as exc:
        return LoadedFrame(
            json_file=json_path.name,
            image_file=None,
            image_source=None,
            seq=None,
            relseq=None,
            stride=None,
            drops_total=None,
            ts_ns=None,
            swapchain_index=None,
            width=None,
            height=None,
            vk_format=None,
            bpp=None,
            sha256=None,
            stats=None,
            luma_analyzed=None,
            analyzed_width=None,
            analyzed_height=None,
            downscale_applied=False,
            downscale_backend="none",
            error=f"Invalid JSON metadata ({json_path.name}): {exc}",
        )

    try:
        seq = _optional_int(meta, "seq")
        relseq = _optional_int(meta, "relseq")
        stride = _optional_int(meta, "stride")
        drops_total = _optional_int(meta, "drops_total")
        ts_ns = _optional_int(meta, "ts_ns")
        swapchain_index = _optional_int(meta, "swapchain_index")
        width = _optional_int(meta, "width")
        height = _optional_int(meta, "height")
        vk_format = _optional_int(meta, "format")
        bpp = _optional_int(meta, "bpp")
        expected_bytes_meta = _optional_int(meta, "bytes")
        if seq is None or width is None or height is None or width <= 0 or height <= 0:
            raise CorruptFrameError("Missing or invalid required fields (seq, width, height)")
    except CorruptFrameError as exc:
        return LoadedFrame(
            json_file=json_path.name,
            image_file=None,
            image_source=None,
            seq=meta.get("seq") if isinstance(meta.get("seq"), int) else None,
            relseq=None,
            stride=None,
            drops_total=None,
            ts_ns=None,
            swapchain_index=None,
            width=None,
            height=None,
            vk_format=None,
            bpp=None,
            sha256=None,
            stats=None,
            luma_analyzed=None,
            analyzed_width=None,
            analyzed_height=None,
            downscale_applied=False,
            downscale_backend="none",
            error=f"Metadata error ({json_path.name}): {exc}",
        )

    ppm_path = json_path.with_suffix(".ppm")
    raw_path = json_path.with_suffix(".raw")

    if ppm_path.is_file():
        img_path = ppm_path
        img_source = "ppm"
    elif raw_path.is_file():
        img_path = raw_path
        img_source = "raw"
    else:
        return LoadedFrame(
            json_file=json_path.name,
            image_file=None,
            image_source=None,
            seq=seq,
            relseq=relseq,
            stride=stride,
            drops_total=drops_total,
            ts_ns=ts_ns,
            swapchain_index=swapchain_index,
            width=width,
            height=height,
            vk_format=vk_format,
            bpp=bpp,
            sha256=None,
            stats=None,
            luma_analyzed=None,
            analyzed_width=None,
            analyzed_height=None,
            downscale_applied=False,
            downscale_backend="none",
            error=f"Missing sibling image file (.ppm or .raw) for {json_path.name}",
        )

    try:
        file_bytes = img_path.read_bytes()
        file_sha = hashlib.sha256(file_bytes).hexdigest()

        cache_key = (
            img_source,
            file_sha,
            width,
            height,
            vk_format,
            bpp,
            max_dim,
            no_downscale,
            use_pillow,
        )
        if cache_key in decode_cache:
            stats, luma_analyzed, aw, ah, ds_applied, ds_backend = decode_cache[cache_key]
        else:
            if img_source == "ppm":
                ppm_w, ppm_h, rgb = read_ppm_p6(file_bytes)
                if ppm_w != width or ppm_h != height:
                    raise CorruptFrameError(
                        f"Dimension mismatch: JSON says {width}x{height}, PPM header says {ppm_w}x{ppm_h}"
                    )
            else:
                if vk_format is None:
                    raise CorruptFrameError("Missing 'format' in JSON metadata for .raw fallback")
                if expected_bytes_meta is not None and len(file_bytes) != expected_bytes_meta:
                    raise CorruptFrameError(
                        f"Raw file size {len(file_bytes)} disagrees with JSON bytes={expected_bytes_meta}"
                    )
                rgb = decode_raw_to_rgb(file_bytes, width, height, vk_format, bpp)

            stats = compute_frame_stats(rgb, width, height, use_pillow=use_pillow)
            aw, ah, ds_applied = _compute_target_dims(width, height, max_dim, no_downscale)
            rgb_small, ds_backend = downscale_rgb_box(
                rgb, width, height, aw, ah, use_pillow=use_pillow
            )
            luma_analyzed = rgb_bytes_to_luma(rgb_small, aw, ah)
            decode_cache[cache_key] = (stats, luma_analyzed, aw, ah, ds_applied, ds_backend)

        return LoadedFrame(
            json_file=json_path.name,
            image_file=img_path.name,
            image_source=img_source,
            seq=seq,
            relseq=relseq,
            stride=stride,
            drops_total=drops_total,
            ts_ns=ts_ns,
            swapchain_index=swapchain_index,
            width=width,
            height=height,
            vk_format=vk_format,
            bpp=bpp,
            sha256=file_sha,
            stats=stats,
            luma_analyzed=luma_analyzed,
            analyzed_width=aw,
            analyzed_height=ah,
            downscale_applied=ds_applied,
            downscale_backend=ds_backend,
            error=None,
        )
    except Exception as exc:
        return LoadedFrame(
            json_file=json_path.name,
            image_file=img_path.name,
            image_source=img_source,
            seq=seq,
            relseq=relseq,
            stride=stride,
            drops_total=drops_total,
            ts_ns=ts_ns,
            swapchain_index=swapchain_index,
            width=width,
            height=height,
            vk_format=vk_format,
            bpp=bpp,
            sha256=None,
            stats=None,
            luma_analyzed=None,
            analyzed_width=None,
            analyzed_height=None,
            downscale_applied=False,
            downscale_backend="none",
            error=f"Corrupt/unreadable frame {img_path.name}: {exc}",
        )


def analyze_capture_dir(
    capture_dir: str | Path,
    *,
    log_path: str | Path | None = None,
    max_dim: int = DEFAULT_MAX_DIM,
    no_downscale: bool = False,
    dup_ssim_threshold: float = DEFAULT_DUP_SSIM_THRESHOLD,
    motion_ssim_threshold: float = DEFAULT_MOTION_SSIM_THRESHOLD,
    interp_margin: float = DEFAULT_INTERP_MARGIN,
    use_pillow: bool = True,
) -> dict[str, Any]:
    """Analyze a capture directory containing fg_*.json + sibling .ppm/.raw files."""
    cap_path = Path(capture_dir)
    if max_dim <= 0:
        raise ValueError(f"max_dim must be positive, got {max_dim}")

    explicit_log_path = Path(log_path) if log_path is not None else None
    discovered_log = discover_fgcap_log(cap_path, explicit_log=explicit_log_path)
    log_summary = parse_fgcap_log(discovered_log)

    integrity_errors: list[str] = []
    continuity_warnings: list[str] = []

    if log_summary["found"]:
        for warn_key in ("RINGFULL", "SUBFULL", "FENCESUBMIT fail", "MAPFAIL"):
            cnt = log_summary["counts"].get(warn_key, 0)
            if cnt > 0:
                continuity_warnings.append(f"fgcap.log reports {warn_key}={cnt}")

    if not cap_path.is_dir():
        integrity_errors.append(f"Capture directory does not exist: {cap_path}")
        json_files: list[Path] = []
    else:
        json_files = sorted(cap_path.glob("fg_*.json"))

    decode_cache: dict[tuple[Any, ...], tuple[FrameStats, list[float], int, int, bool, str]] = {}
    loaded_raw: list[LoadedFrame] = [
        _load_single_frame(jp, max_dim, no_downscale, use_pillow, decode_cache) for jp in json_files
    ]

    # Check whether on-disk filename order had non-monotonic seq
    prev_disk_seq: int | None = None
    for lf in loaded_raw:
        if lf.seq is not None:
            if prev_disk_seq is not None and lf.seq <= prev_disk_seq:
                continuity_warnings.append(
                    f"Non-monotonic seq in filename order at {lf.json_file}: {lf.seq} after {prev_disk_seq}"
                )
            prev_disk_seq = lf.seq

    # Sort by (seq, json_file) with invalid/None seq at the end
    loaded = sorted(
        loaded_raw,
        key=lambda f: (0, f.seq, f.json_file) if f.seq is not None else (1, 0, f.json_file),
    )

    for lf in loaded:
        if lf.error is not None:
            integrity_errors.append(lf.error)
        if lf.drops_total is not None and lf.drops_total > 0:
            continuity_warnings.append(
                f"Frame seq={lf.seq} ({lf.json_file}) reports drops_total={lf.drops_total}"
            )
        if lf.stride is not None and lf.stride != 1:
            continuity_warnings.append(
                f"Frame seq={lf.seq} ({lf.json_file}) reports stride={lf.stride} != 1"
            )

    valid_frames = [
        f for f in loaded if f.error is None and f.stats is not None and f.luma_analyzed is not None
    ]

    # Check dimension consistency across valid frames
    source_dims: list[int] | None = None
    analyzed_dims: list[int] | None = None
    downscale_applied = False
    downscale_backend = "none"
    if valid_frames:
        ref = valid_frames[0]
        source_dims = [ref.width, ref.height]  # type: ignore[list-item]
        analyzed_dims = [ref.analyzed_width, ref.analyzed_height]  # type: ignore[list-item]
        downscale_applied = ref.downscale_applied
        downscale_backend = ref.downscale_backend
        for vf in valid_frames[1:]:
            if vf.width != ref.width or vf.height != ref.height:
                integrity_errors.append(
                    f"Dimension mismatch across frames: {ref.json_file} is {ref.width}x{ref.height}, "
                    f"but {vf.json_file} is {vf.width}x{vf.height}"
                )

    # Check degenerate frames
    degenerate_count = sum(1 for vf in valid_frames if vf.stats is not None and vf.stats.degenerate)
    if valid_frames and degenerate_count == len(valid_frames):
        continuity_warnings.append(
            f"All {len(valid_frames)} readable frames are degenerate (all-black or flat constant)"
        )
    elif degenerate_count > 0:
        continuity_warnings.append(
            f"{degenerate_count}/{len(valid_frames)} readable frames are degenerate"
        )

    # Pairwise and triplet metrics (only when dimensions are uniform across valid frames)
    pairs: list[dict[str, Any]] = []
    triplets: list[dict[str, Any]] = []
    dims_uniform = not any("Dimension mismatch across frames" in e for e in integrity_errors)

    if dims_uniform and len(valid_frames) >= 2:
        pair_meta_list: list[dict[str, Any]] = []
        for idx in range(len(valid_frames) - 1):
            fa = valid_frames[idx]
            fb = valid_frames[idx + 1]
            assert fa.seq is not None and fb.seq is not None
            assert fa.luma_analyzed is not None and fb.luma_analyzed is not None
            assert fa.analyzed_width is not None and fa.analyzed_height is not None

            if fb.seq <= fa.seq:
                continuity_warnings.append(f"Non-monotonic or duplicate seq: {fa.seq} -> {fb.seq}")
            contiguous_seq = fb.seq == fa.seq + 1
            if not contiguous_seq:
                continuity_warnings.append(f"seq gap between {fa.seq} and {fb.seq}")

            if fa.ts_ns is not None and fb.ts_ns is not None and fb.ts_ns < fa.ts_ns:
                continuity_warnings.append(
                    f"Non-monotonic ts_ns between seq={fa.seq} ({fa.ts_ns}) and seq={fb.seq} ({fb.ts_ns})"
                )

            contiguous_relseq: bool | None
            if fa.relseq is not None and fb.relseq is not None:
                contiguous_relseq = fb.relseq == fa.relseq + 1
                if not contiguous_relseq:
                    continuity_warnings.append(
                        f"relseq gap between seq={fa.seq} (relseq={fa.relseq}) and seq={fb.seq} (relseq={fb.relseq})"
                    )
            elif fa.relseq is not None or fb.relseq is not None:
                contiguous_relseq = False
                continuity_warnings.append(
                    f"Inconsistent relseq presence between seq={fa.seq} and seq={fb.seq}"
                )
            else:
                contiguous_relseq = None

            if (fa.stride is not None and fa.stride != 1) or (
                fb.stride is not None and fb.stride != 1
            ):
                if contiguous_relseq is not None:
                    contiguous_relseq = False

            byte_identical = (
                fa.sha256 is not None
                and fa.sha256 == fb.sha256
                and fa.image_source == fb.image_source
            )
            if byte_identical:
                ssim_val = 1.0
                mad_val = 0.0
            else:
                ssim_val = compute_ssim_8x8(
                    fa.luma_analyzed, fb.luma_analyzed, fa.analyzed_width, fa.analyzed_height
                )
                mad_val = compute_mad(fa.luma_analyzed, fb.luma_analyzed)

            pair_entry = {
                "seq_a": fa.seq,
                "seq_b": fb.seq,
                "byte_identical": byte_identical,
                "contiguous_seq": contiguous_seq,
                "contiguous_relseq": contiguous_relseq,
                "ssim": ssim_val,
                "mad": mad_val,
            }
            pairs.append(pair_entry)
            pair_meta_list.append(pair_entry)

        # Contiguous triplets (A=F_{i-1}, B=F_i, C=F_{i+1})
        for idx in range(1, len(valid_frames) - 1):
            p_ab = pair_meta_list[idx - 1]
            p_bc = pair_meta_list[idx]
            fa = valid_frames[idx - 1]
            fb = valid_frames[idx]
            fc = valid_frames[idx + 1]
            assert fa.seq is not None and fb.seq is not None and fc.seq is not None
            assert (
                fa.luma_analyzed is not None
                and fb.luma_analyzed is not None
                and fc.luma_analyzed is not None
            )
            assert fa.analyzed_width is not None and fa.analyzed_height is not None

            stride_ok = all(f.stride is None or f.stride == 1 for f in (fa, fb, fc))
            if not (
                p_ab["contiguous_seq"]
                and p_bc["contiguous_seq"]
                and p_ab["contiguous_relseq"] is not False
                and p_bc["contiguous_relseq"] is not False
                and stride_ok
            ):
                continue

            ssim_ab = float(p_ab["ssim"])
            ssim_bc = float(p_bc["ssim"])
            mad_ab = float(p_ab["mad"])
            mad_bc = float(p_bc["mad"])

            ac_identical = (
                fa.sha256 is not None
                and fa.sha256 == fc.sha256
                and fa.image_source == fc.image_source
            )
            if ac_identical:
                ssim_ac = 1.0
                mad_ac = 0.0
            else:
                ssim_ac = compute_ssim_8x8(
                    fa.luma_analyzed, fc.luma_analyzed, fa.analyzed_width, fa.analyzed_height
                )
                mad_ac = compute_mad(fa.luma_analyzed, fc.luma_analyzed)

            if p_ab["byte_identical"] and p_bc["byte_identical"]:
                ssim_b_mid = 1.0
            else:
                luma_mid = [0.5 * (a + c) for a, c in zip(fa.luma_analyzed, fc.luma_analyzed)]
                ssim_b_mid = compute_ssim_8x8(
                    fb.luma_analyzed, luma_mid, fa.analyzed_width, fa.analyzed_height
                )

            intermediate_margin = min(ssim_ab, ssim_bc) - ssim_ac

            has_motion_ac = ssim_ac < motion_ssim_threshold
            b_distinct = (ssim_ab < dup_ssim_threshold) and (ssim_bc < dup_ssim_threshold)
            ssim_intermediate = (ssim_ab > ssim_ac + interp_margin) and (
                ssim_bc > ssim_ac + interp_margin
            )
            mad_or_mid_support = (mad_ab < mad_ac and mad_bc < mad_ac) or (
                ssim_b_mid > max(ssim_ab, ssim_bc)
            )
            is_interp_cand = bool(
                has_motion_ac and b_distinct and ssim_intermediate and mad_or_mid_support
            )

            triplets.append(
                {
                    "seq_a": fa.seq,
                    "seq_b": fb.seq,
                    "seq_c": fc.seq,
                    "ssim_ab": ssim_ab,
                    "ssim_bc": ssim_bc,
                    "ssim_ac": ssim_ac,
                    "mad_ab": mad_ab,
                    "mad_bc": mad_bc,
                    "mad_ac": mad_ac,
                    "ssim_b_mid": ssim_b_mid,
                    "intermediate_margin": intermediate_margin,
                    "is_interpolation_candidate": is_interp_cand,
                }
            )

    # Classification decision
    interp_candidate_count = sum(1 for t in triplets if t["is_interpolation_candidate"])

    if integrity_errors:
        classification = CLASS_INVALID
        reason = f"Integrity error(s) detected ({len(integrity_errors)}): {integrity_errors[0]}"
    elif len(valid_frames) < 3:
        classification = CLASS_INVALID
        reason = f"Insufficient readable frames: found {len(valid_frames)}, need at least 3"
    elif degenerate_count == len(valid_frames):
        classification = CLASS_INVALID
        reason = "All captured frames are degenerate (all-black max_luma <= 1.0 or flat constant range <= 1.0)"
    elif len(triplets) == 0:
        classification = CLASS_INVALID
        reason = "Zero valid contiguous triplets (seq/relseq gaps or stride != 1)"
    elif all(p["byte_identical"] or p["ssim"] >= dup_ssim_threshold for p in pairs):
        classification = CLASS_STATIC
        byte_eq_count = sum(1 for p in pairs if p["byte_identical"])
        min_pair_ssim = min(p["ssim"] for p in pairs)
        reason = (
            f"All {len(pairs)} consecutive pairs are static/duplicate "
            f"(byte_identical={byte_eq_count}/{len(pairs)}, min_pair_ssim={min_pair_ssim:.6f} >= {dup_ssim_threshold})"
        )
    elif interp_candidate_count >= 1:
        classification = CLASS_INTERP
        best = max(
            (t for t in triplets if t["is_interpolation_candidate"]),
            key=lambda t: t["intermediate_margin"],
        )
        reason = (
            f"{interp_candidate_count}/{len(triplets)} contiguous triplet(s) satisfy provisional "
            f"interpolation criteria (best triplet seq {best['seq_a']}-{best['seq_b']}-{best['seq_c']}: "
            f"ssim_ab={best['ssim_ab']:.4f}, ssim_bc={best['ssim_bc']:.4f}, "
            f"ssim_ac={best['ssim_ac']:.4f}, ssim_b_mid={best['ssim_b_mid']:.4f}, "
            f"margin={best['intermediate_margin']:.4f})"
        )
    else:
        classification = CLASS_DISTINCT
        min_pair_ssim = min(p["ssim"] for p in pairs)
        reason = (
            f"Sequence has distinct frames (min_pair_ssim={min_pair_ssim:.6f} < {dup_ssim_threshold}) "
            f"and {len(triplets)} valid contiguous triplet(s), but none satisfy provisional "
            f"interpolation-candidate criteria"
        )

    analysis_mode = "full_resolution" if not downscale_applied else "downscaled_box"

    frames_out = [
        {
            "json_file": f.json_file,
            "image_file": f.image_file,
            "image_source": f.image_source,
            "seq": f.seq,
            "relseq": f.relseq,
            "stride": f.stride,
            "drops_total": f.drops_total,
            "ts_ns": f.ts_ns,
            "swapchain_index": f.swapchain_index,
            "width": f.width,
            "height": f.height,
            "format": f.vk_format,
            "bpp": f.bpp,
            "sha256": f.sha256,
            "min_luma": f.stats.min_luma if f.stats else None,
            "max_luma": f.stats.max_luma if f.stats else None,
            "mean_luma": f.stats.mean_luma if f.stats else None,
            "nonzero_fraction": f.stats.nonzero_fraction if f.stats else None,
            "degenerate": f.stats.degenerate if f.stats else None,
            "error": f.error,
        }
        for f in loaded
    ]

    return {
        "schema_version": SCHEMA_VERSION,
        "capture_dir": str(cap_path),
        "classification": classification,
        "reason": reason,
        "thresholds_provisional": True,
        "thresholds": {
            "dup_ssim_threshold": dup_ssim_threshold,
            "motion_ssim_threshold": motion_ssim_threshold,
            "interp_margin": interp_margin,
            "degenerate_max_luma_threshold": DEGENERATE_MAX_LUMA_THRESHOLD,
            "degenerate_luma_range_threshold": DEGENERATE_LUMA_RANGE_THRESHOLD,
        },
        "disclaimer": DISCLAIMER_TEXT,
        "ssim_method": {
            "algorithm": "Wang et al. (2004) luminance SSIM",
            "luminance_formula": "BT.601 Y = 0.299*R + 0.587*G + 0.114*B (float in [0.0, 255.0])",
            "constants": {
                "L": SSIM_L,
                "K1": SSIM_K1,
                "K2": SSIM_K2,
                "C1": SSIM_C1,
                "C2": SSIM_C2,
            },
            "window": "non-overlapping 8x8 blocks (single-block fallback if width < 8 or height < 8)",
            "variance_convention": "population variance/covariance (denominator N=64 per 8x8 block)",
        },
        "analysis_mode": analysis_mode,
        "downscale_applied": downscale_applied,
        "downscale_backend": downscale_backend,
        "max_dim": None if no_downscale else max_dim,
        "source_dimensions": source_dims,
        "analyzed_dimensions": analyzed_dims,
        "frame_count": len(loaded),
        "valid_frame_count": len(valid_frames),
        "valid_triplet_count": len(triplets),
        "interpolation_candidate_triplet_count": interp_candidate_count,
        "integrity_errors": integrity_errors,
        "continuity_warnings": continuity_warnings,
        "log_summary": log_summary,
        "frames": frames_out,
        "pairs": pairs,
        "triplets": triplets,
    }


def format_human_summary(report: dict[str, Any]) -> str:
    """Format a concise human-readable report for stdout."""
    lines = [
        f"Capture:        {report['capture_dir']}",
        f"Classification: {report['classification']} (thresholds_provisional={report['thresholds_provisional']})",
        f"Reason:         {report['reason']}",
        (
            f"Frames:         total={report['frame_count']} valid={report['valid_frame_count']} "
            f"valid_triplets={report['valid_triplet_count']} "
            f"interp_candidates={report['interpolation_candidate_triplet_count']}"
        ),
        (
            f"Analysis mode:  {report['analysis_mode']} (downscale={report['downscale_applied']}, "
            f"backend={report['downscale_backend']}, src={report['source_dimensions']}, "
            f"analyzed={report['analyzed_dimensions']})"
        ),
    ]
    log_sum = report["log_summary"]
    if log_sum["found"]:
        c = log_sum["counts"]
        lines.append(
            f"fgcap.log:      {log_sum['path']} "
            f"(SAVED={c['SAVED']}, TRIGGER_ARMED={c['TRIGGER_ARMED']}, "
            f"TRIGGER_FIRED={c['TRIGGER_FIRED']}, RINGFULL={c['RINGFULL']}, "
            f"SUBFULL={c['SUBFULL']}, FENCESUBMIT_fail={c['FENCESUBMIT fail']}, "
            f"MAPFAIL={c['MAPFAIL']}, CreateSwapchain={c['CreateSwapchain']})"
        )
    else:
        lines.append("fgcap.log:      not found")

    if report["integrity_errors"]:
        lines.append(f"Integrity err:  {'; '.join(report['integrity_errors'])}")
    if report["continuity_warnings"]:
        lines.append(f"Warnings:       {'; '.join(report['continuity_warnings'])}")

    if report["pairs"]:
        lines.append("Pairs:")
        for p in report["pairs"]:
            lines.append(
                f"  seq {p['seq_a']}->{p['seq_b']}: "
                f"ssim={p['ssim']:.6f} mad={p['mad']:.4f} "
                f"byte_eq={p['byte_identical']} cont_seq={p['contiguous_seq']} "
                f"cont_relseq={p['contiguous_relseq']}"
            )
    if report["triplets"]:
        lines.append("Triplets:")
        for t in report["triplets"]:
            lines.append(
                f"  seq {t['seq_a']}-{t['seq_b']}-{t['seq_c']}: "
                f"ab={t['ssim_ab']:.4f} bc={t['ssim_bc']:.4f} ac={t['ssim_ac']:.4f} "
                f"b_mid={t['ssim_b_mid']:.4f} margin={t['intermediate_margin']:+.4f} "
                f"cand={t['is_interpolation_candidate']}"
            )
    lines.append(f"Disclaimer:     {report['disclaimer']}")
    return "\n".join(lines)


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Offline structural frame-sequence classifier for VK_LAYER_XESS_FGCAP captures "
            "(exact Wang et al. 2004 8x8 luminance SSIM, stdlib + optional Pillow)."
        )
    )
    parser.add_argument(
        "capture_dir", help="Directory containing fg_*.json and sibling .ppm/.raw files"
    )
    parser.add_argument(
        "--log", dest="log_path", default=None, help="Optional explicit path to fgcap.log"
    )
    parser.add_argument(
        "--max-dim",
        type=int,
        default=DEFAULT_MAX_DIM,
        help=f"Maximum dimension for deterministic BOX downscaling (default: {DEFAULT_MAX_DIM})",
    )
    parser.add_argument(
        "--no-downscale",
        action="store_true",
        help="Disable BOX downscaling and run exact full-resolution SSIM",
    )
    parser.add_argument(
        "--pure-python",
        action="store_true",
        help="Force pure-Python BOX downscale/stats path instead of Pillow",
    )
    parser.add_argument(
        "--dup-ssim",
        type=float,
        default=DEFAULT_DUP_SSIM_THRESHOLD,
        help=f"Provisional duplicate SSIM threshold (default: {DEFAULT_DUP_SSIM_THRESHOLD})",
    )
    parser.add_argument(
        "--motion-ssim",
        type=float,
        default=DEFAULT_MOTION_SSIM_THRESHOLD,
        help=f"Provisional A-vs-C motion SSIM threshold (default: {DEFAULT_MOTION_SSIM_THRESHOLD})",
    )
    parser.add_argument(
        "--interp-margin",
        type=float,
        default=DEFAULT_INTERP_MARGIN,
        help=f"Provisional SSIM intermediate margin over ssim_ac (default: {DEFAULT_INTERP_MARGIN})",
    )
    parser.add_argument(
        "--json", action="store_true", help="Emit machine-readable JSON report to stdout"
    )
    parser.add_argument(
        "--json-out", default=None, help="Write machine-readable JSON report to file"
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    if args.max_dim <= 0:
        parser.error("--max-dim must be >= 1")

    cap_path = Path(args.capture_dir)
    if not cap_path.is_dir():
        print(f"ERROR: capture directory not found: {cap_path}", file=sys.stderr)
        return 2

    report = analyze_capture_dir(
        cap_path,
        log_path=args.log_path,
        max_dim=args.max_dim,
        no_downscale=args.no_downscale,
        dup_ssim_threshold=args.dup_ssim,
        motion_ssim_threshold=args.motion_ssim,
        interp_margin=args.interp_margin,
        use_pillow=not args.pure_python,
    )

    if args.json_out:
        out_path = Path(args.json_out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(format_human_summary(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
