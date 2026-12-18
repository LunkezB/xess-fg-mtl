"""Offline pytest suite for tools/analyze-frames/classify_frames.py."""

from __future__ import annotations

import ast
import json
import math
import struct
import subprocess
import sys
from pathlib import Path

import pytest

THIS_DIR = Path(__file__).resolve().parents[1] / "src/diagnostics"
if str(THIS_DIR) not in sys.path:
    sys.path.insert(0, str(THIS_DIR))

import classify_frames as cf  # noqa: E402

# ---------------------------------------------------------------------------
# Helpers for synthetic fixtures
# ---------------------------------------------------------------------------


def _make_ppm_bytes(width: int, height: int, rgb: bytes, comment: str | None = None) -> bytes:
    header = "P6\n"
    if comment is not None:
        header += f"# {comment}\n"
    header += f"{width} {height}\n255\n"
    return header.encode("ascii") + rgb


def _write_frame(
    out_dir: Path,
    seq: int,
    width: int,
    height: int,
    rgb: bytes,
    *,
    ts_ns: int | None = None,
    relseq: int | None = None,
    stride: int | None = None,
    drops_total: int | None = None,
    vk_format: int = 37,
    bpp: int = 4,
    write_ppm: bool = True,
    write_raw: bool = False,
    ppm_override: bytes | None = None,
    json_width: int | None = None,
    json_height: int | None = None,
) -> Path:
    stem = f"fg_{seq:06d}_{width}x{height}_fmt{vk_format}_sc{seq % 3}"
    meta: dict[str, object] = {
        "seq": seq,
        "ts_ns": ts_ns if ts_ns is not None else 1_000_000_000 + seq * 16_666_667,
        "width": json_width if json_width is not None else width,
        "height": json_height if json_height is not None else height,
        "format": vk_format,
        "bpp": bpp,
        "bytes": width * height * bpp,
        "swapchain_index": seq % 3,
    }
    if relseq is not None:
        meta["relseq"] = relseq
    if stride is not None:
        meta["stride"] = stride
    if drops_total is not None:
        meta["drops_total"] = drops_total

    json_path = out_dir / f"{stem}.json"
    json_path.write_text(json.dumps(meta) + "\n", encoding="utf-8")

    if write_ppm:
        ppm_data = ppm_override if ppm_override is not None else _make_ppm_bytes(width, height, rgb)
        (out_dir / f"{stem}.ppm").write_bytes(ppm_data)

    if write_raw:
        raw = bytearray(width * height * bpp)
        if vk_format in (37, 43):
            raw[0::4] = rgb[0::3]
            raw[1::4] = rgb[1::3]
            raw[2::4] = rgb[2::3]
            raw[3::4] = bytes([255]) * (width * height)
        elif vk_format in (44, 50):
            raw[0::4] = rgb[2::3]
            raw[1::4] = rgb[1::3]
            raw[2::4] = rgb[0::3]
            raw[3::4] = bytes([255]) * (width * height)
        else:
            raise ValueError(f"Helper does not encode format {vk_format}")
        (out_dir / f"{stem}.raw").write_bytes(bytes(raw))

    return json_path


def _make_translated_box_rgb(width: int, height: int, x_pos: int, box_size: int = 24) -> bytes:
    """Render a textured moving square at (x_pos, 20) over a subtle static gradient."""
    buf = bytearray(width * height * 3)
    y0 = (height - box_size) // 2
    for y in range(height):
        for x in range(width):
            idx = (y * width + x) * 3
            # Static background with mild vertical gradient
            bg_r = 20 + (y * 30) // height
            bg_g = 25 + (y * 20) // height
            bg_b = 30
            if x_pos <= x < x_pos + box_size and y0 <= y < y0 + box_size:
                lx = x - x_pos
                ly = y - y0
                # Smooth textured interior so motion is structurally well-defined
                buf[idx] = min(255, 160 + (lx * 80) // box_size)
                buf[idx + 1] = min(255, 140 + (ly * 90) // box_size)
                buf[idx + 2] = 220
            else:
                buf[idx] = bg_r
                buf[idx + 1] = bg_g
                buf[idx + 2] = bg_b
    return bytes(buf)


def _make_pattern_rgb(width: int, height: int, mode: str) -> bytes:
    buf = bytearray(width * height * 3)
    for y in range(height):
        for x in range(width):
            idx = (y * width + x) * 3
            if mode == "stripes_v":
                v = 220 if (x // 4) % 2 == 0 else 30
                buf[idx : idx + 3] = bytes((v, v, v))
            elif mode == "stripes_h":
                v = 230 if (y // 4) % 2 == 0 else 20
                buf[idx : idx + 3] = bytes((v, 40, 255 - v))
            elif mode == "checker":
                v = 240 if ((x // 8) + (y // 8)) % 2 == 0 else 15
                buf[idx : idx + 3] = bytes((v, v, 255 - v))
            elif mode == "diagonal":
                v = int(127.5 + 120.0 * math.sin((x + y) * 0.25))
                buf[idx : idx + 3] = bytes((v, (v * 2) % 256, 255 - v))
            elif mode == "dark_logo":
                # Mimics real a dark scene: ~0.28% bright pixels, mean_luma ~0.35, max_luma = 255
                if 28 <= x < 31 and 28 <= y < 32:
                    buf[idx : idx + 3] = b"\xff\xff\xff"
                else:
                    buf[idx : idx + 3] = b"\x00\x00\x00"
            elif mode == "black":
                buf[idx : idx + 3] = b"\x00\x00\x00"
            elif mode == "flat_gray":
                buf[idx : idx + 3] = b"\x80\x80\x80"
            else:
                raise ValueError(mode)
    return bytes(buf)


def _blend_rgb(rgb_a: bytes, rgb_b: bytes, alpha: float = 0.5) -> bytes:
    return bytes(int(round((1.0 - alpha) * a + alpha * b)) for a, b in zip(rgb_a, rgb_b))


def test_zero_forbidden_imports() -> None:
    forbidden = {"numpy", "scipy", "skimage", "cv2"}
    for mod in forbidden:
        assert mod not in sys.modules, f"Forbidden module {mod} was imported"

    src = (THIS_DIR / "classify_frames.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    assert imported.isdisjoint(forbidden), f"Forbidden imports in AST: {imported & forbidden}"


# ---------------------------------------------------------------------------
# 2. Analytical Wang et al. (2004) SSIM tests
# ---------------------------------------------------------------------------


def test_ssim_identical_is_one() -> None:
    rgb = _make_pattern_rgb(32, 32, "diagonal")
    luma = cf.rgb_bytes_to_luma(rgb, 32, 32)
    assert cf.compute_ssim_8x8(luma, luma, 32, 32) == pytest.approx(1.0, abs=1e-12)


def test_ssim_uniform_brightness_shift_exact() -> None:
    luma_a = [50.0] * (16 * 16)
    luma_b = [100.0] * (16 * 16)
    expected = (2.0 * 50.0 * 100.0 + 6.5025) / (50.0**2 + 100.0**2 + 6.5025)
    got = cf.compute_ssim_8x8(luma_a, luma_b, 16, 16)
    assert got == pytest.approx(expected, abs=1e-12)


def test_ssim_contrast_scaled_checkerboard_exact_wang_2004() -> None:
    # 8x8 checkerboard: 32 pixels at v0, 32 pixels at v1
    # Block A: (40, 120) -> mu_x = 80, sigma_x = 40, var_x = 1600
    # Block B: (60, 100) -> mu_y = 80, sigma_y = 20, var_y = 400
    # cov_xy = sigma_x * sigma_y = 800 (exact population covariance over 64 pixels)
    luma_a = [40.0 if (x + y) % 2 == 0 else 120.0 for y in range(8) for x in range(8)]
    luma_b = [60.0 if (x + y) % 2 == 0 else 100.0 for y in range(8) for x in range(8)]

    c1 = 6.5025
    c2 = 58.5225
    mu_x, mu_y = 80.0, 80.0
    var_x, var_y, cov_xy = 1600.0, 400.0, 800.0
    expected = ((2.0 * mu_x * mu_y + c1) * (2.0 * cov_xy + c2)) / (
        (mu_x * mu_x + mu_y * mu_y + c1) * (var_x + var_y + c2)
    )
    got = cf.compute_ssim_8x8(luma_a, luma_b, 8, 8)
    assert got == pytest.approx(expected, abs=1e-9)


def test_ssim_symmetry_and_small_block_fallback() -> None:
    luma_a = cf.rgb_bytes_to_luma(_make_pattern_rgb(24, 24, "stripes_v"), 24, 24)
    luma_b = cf.rgb_bytes_to_luma(_make_pattern_rgb(24, 24, "diagonal"), 24, 24)
    assert cf.compute_ssim_8x8(luma_a, luma_b, 24, 24) == pytest.approx(
        cf.compute_ssim_8x8(luma_b, luma_a, 24, 24), abs=1e-15
    )

    # Single-block fallback when width < 8 or height < 8
    small_a = [20.0, 40.0, 60.0, 80.0] * 4  # 4x4
    small_b = [25.0, 45.0, 65.0, 85.0] * 4
    s_ab = cf.compute_ssim_8x8(small_a, small_b, 4, 4)
    s_ba = cf.compute_ssim_8x8(small_b, small_a, 4, 4)
    assert s_ab == pytest.approx(s_ba, abs=1e-15)
    assert 0.9 < s_ab < 1.0


def test_downscale_consistency_pillow_vs_pure_python_and_no_downscale(tmp_path: Path) -> None:
    w, h = 128, 96
    f_a = _make_translated_box_rgb(w, h, 16, box_size=32)
    f_b = _make_translated_box_rgb(w, h, 32, box_size=32)
    f_c = _make_translated_box_rgb(w, h, 48, box_size=32)
    for seq, rgb in enumerate((f_a, f_b, f_c), start=1):
        _write_frame(tmp_path, seq, w, h, rgb)

    rep_full = cf.analyze_capture_dir(tmp_path, no_downscale=True)
    rep_ds_pil = cf.analyze_capture_dir(tmp_path, max_dim=64, no_downscale=False, use_pillow=True)
    rep_ds_pure = cf.analyze_capture_dir(tmp_path, max_dim=64, no_downscale=False, use_pillow=False)

    assert rep_full["analysis_mode"] == "full_resolution"
    assert rep_full["downscale_applied"] is False
    assert rep_full["analyzed_dimensions"] == [128, 96]

    assert rep_ds_pil["analysis_mode"] == "downscaled_box"
    assert rep_ds_pil["downscale_applied"] is True
    assert rep_ds_pil["analyzed_dimensions"] == [64, 48]

    assert rep_ds_pure["analysis_mode"] == "downscaled_box"
    assert rep_ds_pure["downscale_backend"] == "pure_python_box"
    assert rep_ds_pure["analyzed_dimensions"] == [64, 48]

    assert rep_full["classification"] == cf.CLASS_INTERP
    assert rep_ds_pil["classification"] == cf.CLASS_INTERP
    assert rep_ds_pure["classification"] == cf.CLASS_INTERP

    # Pillow BOX and pure-Python BOX should closely agree
    assert rep_ds_pil["pairs"][0]["ssim"] == pytest.approx(
        rep_ds_pure["pairs"][0]["ssim"], abs=0.01
    )

    # Also test non-integer pure-Python separable BOX ratio (100x75 -> 64x48)
    rgb_100 = _make_pattern_rgb(100, 75, "diagonal")
    out_pil, b_pil = cf.downscale_rgb_box(rgb_100, 100, 75, 64, 48, use_pillow=True)
    out_pure, b_pure = cf.downscale_rgb_box(rgb_100, 100, 75, 64, 48, use_pillow=False)
    assert b_pure == "pure_python_box"
    assert len(out_pure) == 64 * 48 * 3
    if b_pil == "pillow_box":
        l_pil = cf.rgb_bytes_to_luma(out_pil, 64, 48)
        l_pure = cf.rgb_bytes_to_luma(out_pure, 64, 48)
        assert cf.compute_ssim_8x8(l_pil, l_pure, 64, 48) > 0.98


# ---------------------------------------------------------------------------
# 3. Pure-Python P6 PPM reader & .raw fallback
# ---------------------------------------------------------------------------


def test_ppm_reader_comments_and_leading_whitespace_payload_bytes() -> None:
    # First pixel begins with 0x0a ('\n'), 0x20 (' '), 0x23 ('#')!
    payload = bytes([0x0A, 0x20, 0x23, 0x09, 0x0D, 0xFF, 0x00, 0x01, 0x02, 0x20, 0x0A, 0x20])
    ppm = (
        b"P6\n"
        b"# leading comment\n"
        b"2 # inline comment after width\n"
        b"2\n"
        b"# comment before maxval\n"
        b"255\n" + payload
    )
    w, h, got = cf.read_ppm_p6(ppm)
    assert (w, h) == (2, 2)
    assert got == payload


def test_ppm_reader_rejects_truncated() -> None:
    bad_ppm = b"P6\n4 4\n255\n" + b"\x10\x20\x30" * 10
    with pytest.raises(cf.CorruptFrameError):
        cf.read_ppm_p6(bad_ppm)


def test_raw_fallback_rgba8_bgra8_and_16bit(tmp_path: Path) -> None:
    w, h = 16, 16
    rgb = _make_pattern_rgb(w, h, "stripes_h")

    # RGBA8 (fmt 37) fallback when .ppm is absent
    dir_rgba = tmp_path / "rgba"
    dir_rgba.mkdir()
    for seq in (1, 2, 3):
        _write_frame(dir_rgba, seq, w, h, rgb, vk_format=37, bpp=4, write_ppm=False, write_raw=True)
    rep_rgba = cf.analyze_capture_dir(dir_rgba)
    assert rep_rgba["classification"] == cf.CLASS_STATIC
    assert rep_rgba["frames"][0]["image_source"] == "raw"

    # BGRA8 (fmt 44) fallback when .ppm is absent
    dir_bgra = tmp_path / "bgra"
    dir_bgra.mkdir()
    for seq in (1, 2, 3):
        _write_frame(dir_bgra, seq, w, h, rgb, vk_format=44, bpp=4, write_ppm=False, write_raw=True)
    rep_bgra = cf.analyze_capture_dir(dir_bgra)
    assert rep_bgra["classification"] == cf.CLASS_STATIC
    assert rep_bgra["frames"][0]["mean_luma"] == pytest.approx(
        rep_rgba["frames"][0]["mean_luma"], abs=1e-9
    )

    # 16-bit UNORM (fmt 91) and SFLOAT (fmt 97) direct decode
    raw_unorm = struct.pack("<HHHH", 65535, 32768, 0, 65535)
    assert cf.decode_raw_to_rgb(raw_unorm, 1, 1, 91, 8) == bytes([255, 128, 0])

    raw_sfloat = struct.pack("<eeee", 1.0, 0.5, -0.25, 1.0)
    assert cf.decode_raw_to_rgb(raw_sfloat, 1, 1, 97, 8) == bytes([255, 128, 0])


# ---------------------------------------------------------------------------
# 4. Synthetic fixture tests for all 4 classification labels
# ---------------------------------------------------------------------------


def test_classification_translated_object_midpoint(tmp_path: Path) -> None:
    w, h = 64, 64
    frames = [
        _make_translated_box_rgb(w, h, 8, box_size=24),
        _make_translated_box_rgb(w, h, 16, box_size=24),
        _make_translated_box_rgb(w, h, 24, box_size=24),
    ]
    for seq, rgb in enumerate(frames, start=1):
        _write_frame(tmp_path, seq, w, h, rgb)

    rep = cf.analyze_capture_dir(tmp_path)
    assert rep["classification"] == cf.CLASS_INTERP
    assert rep["valid_triplet_count"] == 1
    assert rep["interpolation_candidate_triplet_count"] == 1
    t = rep["triplets"][0]
    assert t["ssim_ab"] > t["ssim_ac"] + 0.01
    assert t["ssim_bc"] > t["ssim_ac"] + 0.01
    assert t["mad_ab"] < t["mad_ac"]
    assert t["mad_bc"] < t["mad_ac"]


def test_classification_alpha_blended_midpoint(tmp_path: Path) -> None:
    w, h = 64, 64
    rgb_a = _make_pattern_rgb(w, h, "stripes_v")
    rgb_c = _make_pattern_rgb(w, h, "stripes_h")
    rgb_b = _blend_rgb(rgb_a, rgb_c, 0.5)
    for seq, rgb in enumerate((rgb_a, rgb_b, rgb_c), start=1):
        _write_frame(tmp_path, seq, w, h, rgb)

    rep = cf.analyze_capture_dir(tmp_path)
    assert rep["classification"] == cf.CLASS_INTERP
    t = rep["triplets"][0]
    assert t["ssim_b_mid"] > 0.999
    assert t["ssim_b_mid"] > max(t["ssim_ab"], t["ssim_bc"])


def test_classification_static_duplicate_non_black(tmp_path: Path) -> None:
    w, h = 32, 32
    rgb = _make_pattern_rgb(w, h, "checker")
    for seq in (1, 2, 3, 4):
        _write_frame(tmp_path, seq, w, h, rgb)

    rep = cf.analyze_capture_dir(tmp_path)
    assert rep["classification"] == cf.CLASS_STATIC
    assert all(p["byte_identical"] for p in rep["pairs"])
    assert all(p["ssim"] == 1.0 for p in rep["pairs"])


def test_classification_dark_logo_static_duplicate_not_invalid(tmp_path: Path) -> None:
    w, h = 64, 64
    rgb = _make_pattern_rgb(w, h, "dark_logo")
    for seq in (1, 2, 3):
        _write_frame(tmp_path, seq, w, h, rgb)

    rep = cf.analyze_capture_dir(tmp_path)
    assert rep["frames"][0]["mean_luma"] < 1.0
    assert rep["frames"][0]["max_luma"] == pytest.approx(255.0, abs=1e-6)
    assert rep["frames"][0]["degenerate"] is False
    assert rep["classification"] == cf.CLASS_STATIC


def test_classification_scene_cut_and_aab_and_out_of_order(tmp_path: Path) -> None:
    w, h = 64, 64
    # Scene cut / unrelated distinct frames
    d_cut = tmp_path / "cut"
    d_cut.mkdir()
    for seq, mode in enumerate(("stripes_v", "stripes_h", "diagonal"), start=1):
        _write_frame(d_cut, seq, w, h, _make_pattern_rgb(w, h, mode))
    rep_cut = cf.analyze_capture_dir(d_cut)
    assert rep_cut["classification"] == cf.CLASS_DISTINCT

    # A-A-B duplicate then step
    d_aab = tmp_path / "aab"
    d_aab.mkdir()
    rgb_a = _make_pattern_rgb(w, h, "stripes_v")
    rgb_b = _make_pattern_rgb(w, h, "stripes_h")
    for seq, rgb in enumerate((rgb_a, rgb_a, rgb_b), start=1):
        _write_frame(d_aab, seq, w, h, rgb)
    rep_aab = cf.analyze_capture_dir(d_aab)
    assert rep_aab["classification"] == cf.CLASS_DISTINCT

    # Out-of-order jump (A, C, B)
    d_ooo = tmp_path / "ooo"
    d_ooo.mkdir()
    fa = _make_translated_box_rgb(w, h, 8, box_size=24)
    fb = _make_translated_box_rgb(w, h, 16, box_size=24)
    fc = _make_translated_box_rgb(w, h, 24, box_size=24)
    for seq, rgb in enumerate((fa, fc, fb), start=1):
        _write_frame(d_ooo, seq, w, h, rgb)
    rep_ooo = cf.analyze_capture_dir(d_ooo)
    assert rep_ooo["classification"] == cf.CLASS_DISTINCT


def test_classification_invalid_cases(tmp_path: Path) -> None:
    w, h = 32, 32

    # All-black (max=0)
    d_blk = tmp_path / "black"
    d_blk.mkdir()
    for seq in (1, 2, 3):
        _write_frame(d_blk, seq, w, h, _make_pattern_rgb(w, h, "black"))
    assert cf.analyze_capture_dir(d_blk)["classification"] == cf.CLASS_INVALID

    # Flat gray (range=0)
    d_flat = tmp_path / "flat"
    d_flat.mkdir()
    for seq in (1, 2, 3):
        _write_frame(d_flat, seq, w, h, _make_pattern_rgb(w, h, "flat_gray"))
    assert cf.analyze_capture_dir(d_flat)["classification"] == cf.CLASS_INVALID

    # < 3 frames
    d_two = tmp_path / "two"
    d_two.mkdir()
    rgb = _make_pattern_rgb(w, h, "checker")
    for seq in (1, 2):
        _write_frame(d_two, seq, w, h, rgb)
    assert cf.analyze_capture_dir(d_two)["classification"] == cf.CLASS_INVALID

    # Truncated PPM
    d_trunc = tmp_path / "trunc"
    d_trunc.mkdir()
    _write_frame(d_trunc, 1, w, h, rgb)
    _write_frame(d_trunc, 2, w, h, rgb, ppm_override=b"P6\n32 32\n255\n" + b"\x01\x02\x03" * 5)
    _write_frame(d_trunc, 3, w, h, rgb)
    rep_trunc = cf.analyze_capture_dir(d_trunc)
    assert rep_trunc["classification"] == cf.CLASS_INVALID
    assert rep_trunc["integrity_errors"]

    # Dimension mismatch across frames
    d_dim = tmp_path / "dim_mismatch"
    d_dim.mkdir()
    _write_frame(d_dim, 1, 32, 32, _make_pattern_rgb(32, 32, "checker"))
    _write_frame(d_dim, 2, 40, 32, _make_pattern_rgb(40, 32, "checker"))
    _write_frame(d_dim, 3, 32, 32, _make_pattern_rgb(32, 32, "checker"))
    rep_dim = cf.analyze_capture_dir(d_dim)
    assert rep_dim["classification"] == cf.CLASS_INVALID
    assert any("Dimension mismatch" in e for e in rep_dim["integrity_errors"])

    # seq gap (1, 2, 5)
    d_seqgap = tmp_path / "seq_gap"
    d_seqgap.mkdir()
    for seq in (1, 2, 5):
        _write_frame(d_seqgap, seq, w, h, rgb)
    rep_seqgap = cf.analyze_capture_dir(d_seqgap)
    assert rep_seqgap["classification"] == cf.CLASS_INVALID
    assert rep_seqgap["valid_triplet_count"] == 0
    assert any("seq gap" in w_msg for w_msg in rep_seqgap["continuity_warnings"])

    # relseq gap (10, 12, 14)
    d_relgap = tmp_path / "relseq_gap"
    d_relgap.mkdir()
    for seq, rseq in ((1, 10), (2, 12), (3, 14)):
        _write_frame(d_relgap, seq, w, h, rgb, relseq=rseq)
    rep_relgap = cf.analyze_capture_dir(d_relgap)
    assert rep_relgap["classification"] == cf.CLASS_INVALID
    assert rep_relgap["valid_triplet_count"] == 0
    assert any("relseq gap" in w_msg for w_msg in rep_relgap["continuity_warnings"])

    # stride > 1, drops_total > 0, and non-monotonic ts_ns warnings
    d_stride = tmp_path / "stride2"
    d_stride.mkdir()
    for seq, ts in ((1, 3000), (2, 2000), (3, 4000)):
        _write_frame(d_stride, seq, w, h, rgb, ts_ns=ts, relseq=seq, stride=2, drops_total=1)
    rep_stride = cf.analyze_capture_dir(d_stride)
    assert rep_stride["classification"] == cf.CLASS_INVALID
    assert any("stride=2" in w_msg for w_msg in rep_stride["continuity_warnings"])
    assert any("drops_total=1" in w_msg for w_msg in rep_stride["continuity_warnings"])
    assert any("Non-monotonic ts_ns" in w_msg for w_msg in rep_stride["continuity_warnings"])


# ---------------------------------------------------------------------------
# 5. Optional fgcap.log parser test
# ---------------------------------------------------------------------------


def test_fgcap_log_parser_and_autodiscovery(tmp_path: Path) -> None:
    parent_dir = tmp_path / "run_001"
    out_dir = parent_dir / "out"
    out_dir.mkdir(parents=True)

    log_text = "\n".join(
        [
            "1000 CreateSwapchain 0x1 fmt=37 3072x1920 usage=0x12",
            "1001 TRIGGER_ARMED file=/tmp/go",
            "1002 TRIGGER_FIRED relseq=50",
            "1003 RINGFULL blit src=0x2",
            "1004 SUBFULL dropped 1",
            "1005 FENCESUBMIT fail -4",
            "1006 MAPFAIL seq=2",
            "1007 SAVED seq=1 32x32 fmt=37 raw=1 ppm=1",
            "1008 SAVED seq=2 32x32 fmt=37 raw=1 ppm=1",
            "1009 SAVED seq=3 32x32 fmt=37 raw=1 ppm=1",
        ]
    )
    (parent_dir / "fgcap.log").write_text(log_text + "\n", encoding="utf-8")

    rgb = _make_pattern_rgb(32, 32, "checker")
    for seq in (1, 2, 3):
        _write_frame(out_dir, seq, 32, 32, rgb)

    rep = cf.analyze_capture_dir(out_dir)
    assert rep["log_summary"]["found"] is True
    counts = rep["log_summary"]["counts"]
    assert counts["CreateSwapchain"] == 1
    assert counts["TRIGGER_ARMED"] == 1
    assert counts["TRIGGER_FIRED"] == 1
    assert counts["RINGFULL"] == 1
    assert counts["SUBFULL"] == 1
    assert counts["FENCESUBMIT fail"] == 1
    assert counts["MAPFAIL"] == 1
    assert counts["SAVED"] == 3
    assert any("RINGFULL=1" in w for w in rep["continuity_warnings"])

    # Missing log never fails
    rep_nolog = cf.analyze_capture_dir(out_dir, log_path=tmp_path / "nonexistent.log")
    assert rep_nolog["log_summary"]["found"] is False
    assert rep_nolog["classification"] == cf.CLASS_STATIC


# ---------------------------------------------------------------------------
# 6. CLI end-to-end test (--json and --json-out)
# ---------------------------------------------------------------------------


def test_cli_end_to_end_json_and_json_out(tmp_path: Path) -> None:
    cap_dir = tmp_path / "cap"
    cap_dir.mkdir()
    w, h = 64, 64
    for seq, xp in enumerate((8, 16, 24), start=1):
        _write_frame(cap_dir, seq, w, h, _make_translated_box_rgb(w, h, xp, box_size=24))

    json_out = tmp_path / "report.json"
    proc = subprocess.run(
        [
            sys.executable,
            "-B",
            str(THIS_DIR / "classify_frames.py"),
            str(cap_dir),
            "--json",
            "--json-out",
            str(json_out),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    stdout_report = json.loads(proc.stdout)
    file_report = json.loads(json_out.read_text(encoding="utf-8"))

    assert stdout_report == file_report
    assert stdout_report["classification"] == cf.CLASS_INTERP
    assert stdout_report["thresholds_provisional"] is True
    assert isinstance(stdout_report["disclaimer"], str) and len(stdout_report["disclaimer"]) > 20
    assert "not" in stdout_report["disclaimer"].lower()
    assert stdout_report["schema_version"] == cf.SCHEMA_VERSION


# ---------------------------------------------------------------------------
def test_readonly_static_capture(tmp_path):
    real_dir = tmp_path / "out"
    real_dir.mkdir()
    for i in range(8):
        _write_frame(real_dir, i + 1, 96, 60, bytes([255]) * 48 + bytes(96 * 60 * 3 - 48))
    (tmp_path / "fgcap.log").write_text("100 SAVED frame\n" * 8 + "101 CreateSwapchain\n" * 2)

    def _snapshot(root: Path) -> list[tuple[str, int, int]]:
        items: list[tuple[str, int, int]] = []
        for p in sorted(root.rglob("*")):
            st = p.stat()
            items.append((str(p.relative_to(root)), st.st_size, st.st_mtime_ns))
        return items

    before = _snapshot(real_dir.parent)
    rep = cf.analyze_capture_dir(real_dir)
    after = _snapshot(real_dir.parent)

    # Zero mutations in logs/
    assert after == before

    assert rep["classification"] == cf.CLASS_STATIC
    assert rep["frame_count"] == 8
    assert rep["valid_frame_count"] == 8
    assert rep["valid_triplet_count"] == 6
    assert rep["source_dimensions"] == [96, 60]
    assert rep["analyzed_dimensions"] == [96, 60]
    assert rep["thresholds_provisional"] is True
    assert rep["log_summary"]["found"] is True
    assert Path(rep["log_summary"]["path"]).name == "fgcap.log"
    assert rep["log_summary"]["counts"]["SAVED"] == 8
    assert rep["log_summary"]["counts"]["CreateSwapchain"] == 2
    assert rep["frames"][0]["degenerate"] is False
    assert rep["frames"][0]["max_luma"] == pytest.approx(255.0, abs=1.0)
    assert rep["frames"][0]["mean_luma"] < 1.0
