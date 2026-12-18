#!/usr/bin/env python3
"""Decode ANV CM capture surfaces (patch 0002-anv-cm-debug-tools) into stats/PNG/JSON.

File format facts (derived from src/xess-xmx-linux/patches/0002-anv-cm-debug-tools.patch,
genX_cm.c hunks; verified against the patch text, not assumed):

  * cap_<kx>_<ky>_n<N>_s<S>.bin   (ANV_CM_CAPTURE, CPU-side readback):
      one buffer surface per file; the driver does
      fwrite(bo_map + (addr - bo_base), 1, size, f)  =>  file size == surface size,
      NO header, NO padding.
  * gcap_<kx>_<ky>_n<N>_s<S>.bin  (ANV_CM_GCAP, GPU-side MI-copy readback):
      surfaces are packed into a 4 MiB scratch BO with stride (size+63)&~63, but
      each file is written with fwrite(map + off, 1, size, f) => again ONE surface
      per file, file size == surface size, no padding bytes in the file.
      The "64-byte-aligned concatenated surfaces" layout lives only inside the
      scratch BO at capture time; on disk each gcap_* file is a single surface.
  * Surface state words (driver-side only, NOT stored in the .bin files):
      fmt  = (ss[0] >> 18) & 0x1ff
      addr = ((uint64)ss[9] << 32 | ss[8]) & 0xffffffffffff
      size = ss[11]
    Both capture paths skip every surface with fmt != 0x1ff, so every captured
    surface is a raw BUFFER surface (fmt 0x1ff == 511, ISL RAW/buffer analogue).
    VkFormat enum naming (e.g. fmt=37 == VK_FORMAT_R8G8B8A8_UNORM, proven by
    fgcapture/out-*/fg_*.raw being exactly w*h*4 bytes) applies to the separate
    libVkLayer_xess_fgcap swapchain captures, not to these files; --fmt can still
    be supplied to name a format for cross-referencing.
  * Filename semantics: kx,ky = ANV kernel slot (x increments first, 16 per row
    in first-seen hash order). The capture spec selects slots. N = dispatch
    ordinal that triggered the capture (ANV_CM_CAPTURE/GCAP "kx,ky:N"); S = surface
    index in the kernel binding table. Join kernel names via --kernel-map CSV
    (columns order,x,y,...,name as produced by tools/make-kernel-map.py).

Per surface the tool reports: size/sha256, nonzero-byte stats, dtype-interpretation
scan (u8/u16/i16/u32/i32/f16/f32), float motion-vector (float2 pair) and affine
camera-matrix (float4, w==1) probes, optional row-band analysis (--dims WxH),
byte-count sanity vs the patch constraints (gcap: 0 < size <= 4096), and a
classification verdict. Duplicates across input dirs are grouped by sha256.

Deps: stdlib only; numpy used opportunistically when importable (tiny buffers, so
the pure-python path is the norm); PNG via Pillow when importable, else a stdlib
zlib PNG writer. Graceful degradation everywhere.

Usage:
  python3 tools/decode-cap.py DIR_OR_FILE [DIR_OR_FILE ...] [--json-out F.json]
      [--png-dir D] [--dims WxH] [--band A:B] [--fmt N] [--addr HEX]
      [--kernel-map CSV]

Exit codes: 0 = ok, 2 = bad input path/args.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import os
import re
import struct
import sys
import zlib

try:
    import numpy as _np
except Exception:  # pragma: no cover - numpy is optional
    _np = None

try:
    from PIL import Image as _PILImage
except Exception:  # pragma: no cover - Pillow is optional
    _PILImage = None

SCHEMA_VERSION = "decode-cap/1"
CAP_RE = re.compile(r"^(cap|gcap)_(\d+)_(\d+)_n(\d+)_s(\d+)\.bin$")

# VkFormat enum values relevant here (from vendor/Vulkan-Headers vulkan_core.h).
# 0x1ff (511) is the patch's BUFFER/RAW marker and is not a VkFormat.
VK_FORMAT_NAMES = {
    1: "VK_FORMAT_R4G4_UNORM_PACK8",
    2: "VK_FORMAT_R4G4B4A4_UNORM_PACK16",
    3: "VK_FORMAT_B4G4R4A4_UNORM_PACK16",
    4: "VK_FORMAT_A1R5G5B5_UNORM_PACK16",
    5: "VK_FORMAT_R5G6B5_UNORM_PACK16",
    6: "VK_FORMAT_B5G6R5_UNORM_PACK16",
    7: "VK_FORMAT_R5G5B5A1_UNORM_PACK16",
    8: "VK_FORMAT_B5G5R5A1_UNORM_PACK16",
    10: "VK_FORMAT_R8_UNORM",
    11: "VK_FORMAT_R8_SNORM",
    14: "VK_FORMAT_R8_UINT",
    15: "VK_FORMAT_R8_SINT",
    17: "VK_FORMAT_R8G8_UNORM",
    21: "VK_FORMAT_R8G8_UINT",
    22: "VK_FORMAT_R8G8_SINT",
    24: "VK_FORMAT_R8G8B8_UNORM",
    28: "VK_FORMAT_R8G8B8_UINT",
    29: "VK_FORMAT_R8G8B8_SINT",
    31: "VK_FORMAT_B8G8R8_UNORM",
    35: "VK_FORMAT_B8G8R8_UINT",
    36: "VK_FORMAT_B8G8R8_SINT",
    37: "VK_FORMAT_R8G8B8A8_UNORM",
    43: "VK_FORMAT_R8G8B8A8_SRGB",
    44: "VK_FORMAT_B8G8R8A8_UNORM",
    50: "VK_FORMAT_B8G8R8A8_SRGB",
    70: "VK_FORMAT_R16_UNORM",
    76: "VK_FORMAT_R16_SFLOAT",
    83: "VK_FORMAT_R16G16_SFLOAT",
    91: "VK_FORMAT_R16G16B16A16_UNORM",
    97: "VK_FORMAT_R16G16B16A16_SFLOAT",
    100: "VK_FORMAT_R32_SFLOAT",
    103: "VK_FORMAT_R32G32_SFLOAT",
    106: "VK_FORMAT_R32G32B32_SFLOAT",
    109: "VK_FORMAT_R32G32B32A32_SFLOAT",
    112: "VK_FORMAT_R64_SFLOAT",
    511: "BUFFER_RAW (patch 0002 fmt==0x1ff filter)",
}

VK_BPP = {37: 4, 43: 4, 44: 4, 50: 4, 91: 8, 97: 8, 100: 4, 103: 8, 109: 16, 76: 2, 83: 4}


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _bytes_stats(b: bytes) -> dict:
    n = len(b)
    if n == 0:
        return {
            "size": 0,
            "nonzero_bytes": 0,
            "nonzero_frac": 0.0,
            "uniq_bytes": 0,
            "mean_byte": 0.0,
            "min_byte": 0,
            "max_byte": 0,
        }
    if _np is not None and n >= 1024:
        a = _np.frombuffer(b, dtype=_np.uint8)
        return {
            "size": n,
            "nonzero_bytes": int((_np.count_nonzero(a))),
            "nonzero_frac": float(_np.count_nonzero(a)) / n,
            "uniq_bytes": int(_np.unique(a).size),
            "mean_byte": float(a.mean()),
            "min_byte": int(a.min()),
            "max_byte": int(a.max()),
        }
    nz = sum(1 for x in b if x)
    uniq = len(set(b))
    return {
        "size": n,
        "nonzero_bytes": nz,
        "nonzero_frac": nz / n,
        "uniq_bytes": uniq,
        "mean_byte": sum(b) / n,
        "min_byte": min(b),
        "max_byte": max(b),
    }


def _interp_scan(b: bytes) -> dict:
    """Score dtype interpretations of the raw bytes."""
    n = len(b)
    out = {"f32": None, "f16": None, "u32": None, "i32": None, "u16": None, "i16": None}
    if n == 0:
        return out
    if n % 4 == 0:
        m = n // 4
        u32 = struct.unpack("<%dI" % m, b)
        i32 = struct.unpack("<%di" % m, b)
        f32 = struct.unpack("<%df" % m, b)
        fin = [x for x in f32 if math.isfinite(x) and abs(x) < 1e4]
        out["u32"] = {
            "finite_small_frac": sum(1 for x in u32 if 0 < x < 65536) / m,
            "nz_frac": sum(1 for x in u32 if x) / m,
            "nz_max": max((x for x in u32 if x), default=0),
            "uniq": len(set(u32)),
        }
        out["i32"] = {"neg_frac": sum(1 for x in i32 if x < 0) / m, "uniq": len(set(i32))}
        out["f32"] = {"finite_frac": len(fin) / m, "uniq": len(set(f32)), "vals": f32}
    if n % 2 == 0:
        m2 = n // 2
        u16 = struct.unpack("<%dH" % m2, b)
        i16 = struct.unpack("<%dh" % m2, b)
        out["u16"] = {"uniq": len(set(u16)), "max": max(u16)}
        out["i16"] = {"uniq": len(set(i16)), "min": min(i16), "max": max(i16)}
        try:
            f16 = struct.unpack("<%de" % m2, b)
            fin16 = [x for x in f16 if math.isfinite(x) and abs(x) < 1e5]
            out["f16"] = {"finite_frac": len(fin16) / m2, "uniq": len(set(f16))}
        except Exception:
            pass
    return out


def _mv_probe(f32vals: list[float]) -> dict:
    """Interleaved float2 motion-vector scan + float4 affine (w==1) camera probe."""
    n = len(f32vals)
    pairs = 0
    samples = []
    for i in range(0, n - 1, 2):
        x, y = f32vals[i], f32vals[i + 1]
        if math.isfinite(x) and math.isfinite(y) and abs(x) <= 512.0 and abs(y) <= 512.0:
            if abs(x) > 1e-6 or abs(y) > 1e-6:
                pairs += 1
                if len(samples) < 8:
                    samples.append((round(x, 4), round(y, 4)))
    mats = 0
    mat_samples = []
    for i in range(0, n - 3, 4):
        q = f32vals[i : i + 4]
        if (
            all(math.isfinite(v) for v in q)
            and abs(q[3] - 1.0) < 1e-2
            and all(abs(v) < 1e4 for v in q[:3])
        ):
            mats += 1
            if len(mat_samples) < 4:
                mat_samples.append([round(v, 4) for v in q])
    return {
        "float2_pairs": pairs,
        "float2_samples": samples,
        "affine_w1_quads": mats,
        "affine_samples": mat_samples,
    }


def _row_bands(b: bytes, w: int, h: int, band: tuple[int, int] | None) -> dict:
    """Row-major band analysis over a u8 view of the surface."""
    row_bytes = w  # u8 view: 1 byte per element
    rows = []
    for y in range(h):
        row = b[y * row_bytes : (y + 1) * row_bytes]
        if not row:
            break
        mean = sum(row) / len(row)
        rows.append((y, mean, all(x == 0 for x in row)))
    if not rows:
        return {}
    nonblack = [r for r in rows if not r[2]]
    out = {
        "rows": len(rows),
        "nonblack_rows": len(nonblack),
        "nonblack_frac": len(nonblack) / len(rows),
        "first_nonblack_row": nonblack[0][0] if nonblack else None,
        "last_nonblack_row": nonblack[-1][0] if nonblack else None,
    }
    if band:
        a, z = band
        in_band = [r for r in rows if a <= r[0] < z]
        outside = [r for r in rows if not (a <= r[0] < z)]
        out["band"] = {
            "range": [a, z],
            "band_mean": sum(r[1] for r in in_band) / len(in_band) if in_band else None,
            "outside_mean": sum(r[1] for r in outside) / len(outside) if outside else None,
        }
    return out


def _dims_candidates(size: int) -> list:
    """Factorizations size == w*h*bps for plausible bpp, w<=4096."""
    cands = []
    for bps in (1, 2, 4, 8, 16):
        if size % bps:
            continue
        npix = size // bps
        for w in range(1, min(4096, npix) + 1):
            if npix % w == 0:
                h = npix // w
                if h <= 4096:
                    cands.append((w, h, bps))
    # prefer near-square-ish, then largest width
    cands.sort(key=lambda t: (abs(math.log(t[0] / max(t[1], 1))), -t[0]))
    return cands[:3]


def _classify(rec: dict) -> str:
    if rec["size_from_file"] == 0:
        return "EMPTY_WRITE_FAILED"
    if rec["zero_filled"]:
        return "ZERO_BUFFER"
    if rec["bytes_stats"]["uniq_bytes"] == 1:
        return "CONSTANT_FILL"
    f32 = rec["interp"].get("f32")
    u32 = rec["interp"].get("u32")
    # sparse integer/index tables first: mostly-zero buffers read as clean f32 zeros
    if u32 and rec["bytes_stats"]["nonzero_frac"] <= 0.12 and u32["nz_max"] < 65536:
        return "SPARSE_INT_TABLE"
    if u32 and rec["bytes_stats"]["nonzero_frac"] <= 0.25 and u32["finite_small_frac"] >= 0.5:
        return "INT_INDEX_TABLE"
    if f32 and f32["finite_frac"] >= 0.85:
        vals = f32["vals"]
        mv = rec["mv"]
        if mv["float2_pairs"] >= max(4, len(vals) // 8):
            return "FLOAT_MV_LIKELY"
        if all(0.0 <= v < 0.1 for v in vals if math.isfinite(v)):
            return "FLOAT_SCALE_TABLE"
        return "FLOAT_TABLE"
    if u32 and u32["finite_small_frac"] >= 0.5:
        return "INT_INDEX_TABLE"
    return "RAW_MIXED"


def _png_gray(path: str, w: int, h: int, data: bytes, f32_mode: bool) -> None:
    n = w * h
    if f32_mode and len(data) % 4 == 0:
        vals = struct.unpack("<%df" % (len(data) // 4), data)
        vals = [v if math.isfinite(v) else 0.0 for v in vals]
        lo, hi = min(vals), max(vals)
        span = hi - lo if hi > lo else 1.0
        gray = bytes(max(0, min(255, int((v - lo) / span * 255.0 + 0.5))) for v in vals)
    else:
        gray = data
    if len(gray) < n:
        gray = gray + bytes(n - len(gray))
    gray = gray[:n]
    if _PILImage is not None:
        _PILImage.frombytes("L", (w, h), gray).save(path)
        return

    def chunk(tag: bytes, payload: bytes) -> bytes:
        return (
            struct.pack(">I", len(payload))
            + tag
            + payload
            + struct.pack(">I", zlib.crc32(tag + payload) & 0xFFFFFFFF)
        )

    ihdr = struct.pack(">IIBBBBB", w, h, 8, 0, 0, 0, 0)
    raw = b"".join(b"\x00" + gray[y * w : (y + 1) * w] for y in range(h))
    png = (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(raw, 6))
        + chunk(b"IEND", b"")
    )
    with open(path, "wb") as fh:
        fh.write(png)


def decode_file(path: str, args) -> dict:
    m = CAP_RE.match(os.path.basename(path))
    data = open(path, "rb").read()
    size = len(data)
    rec = {
        "file": os.path.basename(path),
        "path": path,
        "kind": m.group(1) if m else "unknown",
        "kx": int(m.group(2)) if m else None,
        "ky": int(m.group(3)) if m else None,
        "dispatch_n": int(m.group(4)) if m else None,
        "surf_s": int(m.group(5)) if m else None,
        "sha256": hashlib.sha256(data).hexdigest(),
        "bytes_stats": _bytes_stats(data),
        "surface_fmt": args.fmt if args.fmt is not None else 511,
        "surface_fmt_name": VK_FORMAT_NAMES.get(
            args.fmt if args.fmt is not None else 511, "VkFormat=%d" % (args.fmt or 511)
        ),
        "surface_addr": args.addr,
        "size_from_file": size,
        "sanity": [],
    }
    if rec["kind"] == "gcap":
        if size == 0:
            rec["sanity"].append("gcap size==0 (patch writes fwrite(size); expect >0)")
        elif size > 4096:
            rec["sanity"].append("gcap size>4096 violates patch constraint sz2<=4096")
    rec["zero_filled"] = size > 0 and len(set(data)) == 1 and data[0] == 0
    rec["interp"] = _interp_scan(data)
    f32vals = rec["interp"].get("f32", {}).get("vals", []) if rec["interp"].get("f32") else []
    rec["mv"] = (
        _mv_probe(f32vals)
        if f32vals
        else {"float2_pairs": 0, "float2_samples": [], "affine_w1_quads": 0, "affine_samples": []}
    )
    rec["dims"] = None
    if args.dims:
        w, h = args.dims
        rec["dims"] = (w, h)
        rec["row_bands"] = (
            _row_bands(data, w, h * (VK_BPP.get(args.fmt, 1) if args.fmt else 1), args.band)
            if size >= w * (VK_BPP.get(args.fmt, 1) if args.fmt else 1)
            else {}
        )
    else:
        rec["dims_candidates"] = _dims_candidates(size) if size else []
        rec["row_bands"] = {}
    rec["verdict"] = _classify(rec)
    if args.kernel_map and rec["kx"] is not None:
        rec["kernel_name"] = KERNEL_NAMES.get((rec["kx"], rec["ky"]), "")
    return rec


def load_kernel_map(path: str | None) -> dict:
    names = {}
    if not path or not os.path.isfile(path):
        return names
    with open(path, newline="", errors="replace") as fh:
        for row in csv.reader(fh):
            if len(row) >= 5 and row[0] != "order":
                try:
                    names[(int(row[1]), int(row[2]))] = row[4]
                except ValueError:
                    pass
    return names


KERNEL_NAMES: dict = {}


def collect_inputs(paths: list[str]) -> list[str]:
    out = []
    for p in paths:
        if os.path.isfile(p):
            out.append(p)
        elif os.path.isdir(p):
            for name in sorted(os.listdir(p)):
                if CAP_RE.match(name):
                    out.append(os.path.join(p, name))
        else:
            print(f"ERROR: input not found: {p}", file=sys.stderr)
            sys.exit(2)
    return out


def main(argv=None) -> int:
    global KERNEL_NAMES
    ap = argparse.ArgumentParser(
        description="Decode ANV CM patch-0002 cap_/gcap_ surface captures."
    )
    ap.add_argument("inputs", nargs="+", help="cap_*/gcap_* files and/or directories")
    ap.add_argument("--json-out", default=None, help="write JSON report here")
    ap.add_argument("--png-dir", default=None, help="write per-surface PNGs here")
    ap.add_argument("--dims", default=None, help="force 2D reinterpretation WxH (row bands)")
    ap.add_argument("--band", default=None, help="row band A:B for band-vs-outside means")
    ap.add_argument("--fmt", type=int, default=None, help="override surface VkFormat for naming")
    ap.add_argument("--addr", default=None, help="override surface GPU address (hex) for reporting")
    ap.add_argument(
        "--kernel-map", default=None, help="kernel-map CSV (order,x,y,hash,name,...) to join names"
    )
    args = ap.parse_args(argv)

    KERNEL_NAMES = load_kernel_map(args.kernel_map)
    band = None
    if args.band:
        try:
            a, z = args.band.split(":")
            band = (int(a), int(z))
        except ValueError:
            ap.error("--band must be A:B")
    dims = None
    if args.dims:
        try:
            w, h = args.dims.lower().split("x")
            dims = (int(w), int(h))
        except ValueError:
            ap.error("--dims must be WxH")
    args.dims = dims
    args.band = band

    files = collect_inputs(args.inputs)
    records = [decode_file(p, args) for p in files]

    # duplicate grouping by sha256 (detects copied capture dirs / re-runs)
    by_sha: dict[str, list[str]] = {}
    for r in records:
        by_sha.setdefault(r["sha256"], []).append(r["file"])
    dup_groups = {s: fs for s, fs in by_sha.items() if len(fs) > 1}

    summary = {
        "file_count": len(records),
        "total_bytes": sum(r["size_from_file"] for r in records),
        "nonzero_files": sum(1 for r in records if r["bytes_stats"]["nonzero_bytes"] > 0),
        "empty_files": sum(1 for r in records if r["size_from_file"] == 0),
        "zero_filled_files": sum(1 for r in records if r["zero_filled"]),
        "verdict_counts": {},
        "mv_likely_files": [r["file"] for r in records if r["verdict"] == "FLOAT_MV_LIKELY"],
        "duplicate_sha_groups": len(dup_groups),
        "numpy": _np is not None,
        "pillow": _PILImage is not None,
    }
    for r in records:
        summary["verdict_counts"][r["verdict"]] = summary["verdict_counts"].get(r["verdict"], 0) + 1

    if args.png_dir:
        os.makedirs(args.png_dir, exist_ok=True)
        for r in records:
            if r["size_from_file"] == 0:
                continue
            data = open(r["path"], "rb").read()
            if r["dims"]:
                w, h = r["dims"]
                bps = VK_BPP.get(r["surface_fmt"], 1)
                w = max(1, r["size_from_file"] // (h * bps)) if h else w
            else:
                cands = r.get("dims_candidates") or [(64, max(1, r["size_from_file"] // 64), 1)]
                w, h, _ = cands[0]
            f32_mode = r["verdict"] in ("FLOAT_TABLE", "FLOAT_MV_LIKELY", "FLOAT_SCALE_TABLE")
            out = os.path.join(args.png_dir, r["file"].replace(".bin", ".png"))
            _png_gray(out, w, h, data, f32_mode)
            r["png"] = out

    report = {
        "schema_version": SCHEMA_VERSION,
        "inputs": args.inputs,
        "assumptions": [
            "cap_/gcap_ files carry NO header; file size == surface size (patch fwrite semantics)",
            "patch-0002 cap/gcap paths only capture fmt==0x1ff buffer surfaces; ss[] words live "
            "driver-side only and were not persisted in these captures",
            "filename kx,ky = ANV slot, x first (16 per row). Shim order is an estimate. "
            "n = dispatch ordinal; s = binding-table surface index",
            "FLOAT_MV_LIKELY is a numeric heuristic. Paired floats in a raw buffer "
            "cannot identify the game's motion-vector texture.",
            "gcap 64-byte alignment exists only inside the driver scratch BO; on disk each "
            "gcap_* file is one unpadded surface",
        ],
        "summary": summary,
        "duplicate_sha_groups": dup_groups,
        "records": records,
    }

    if args.json_out:
        os.makedirs(os.path.dirname(os.path.abspath(args.json_out)), exist_ok=True)
        with open(args.json_out, "w", encoding="utf-8") as fh:
            json.dump(report, fh, indent=2)
            fh.write("\n")

    print(
        f"decode-cap: {summary['file_count']} files, {summary['total_bytes']} bytes, "
        f"{summary['nonzero_files']} nonzero, {summary['empty_files']} empty, "
        f"{summary['zero_filled_files']} zero-filled, dup_sha_groups={summary['duplicate_sha_groups']}"
    )
    for verdict, cnt in sorted(summary["verdict_counts"].items()):
        print(f"  {verdict}: {cnt}")
    if summary["mv_likely_files"]:
        print(
            "  FLOAT_MV_LIKELY detects float pairs only. Motion-vector attribution is unverified."
        )
    for r in records:
        if r["bytes_stats"]["nonzero_bytes"] > 0:
            mv = r["mv"]
            print(
                f"  {r['file']:24s} size={r['size_from_file']:5d} verdict={r['verdict']:18s} "
                f"name={r.get('kernel_name', '-'):16s} f32pairs={mv['float2_pairs']:4d} "
                f"w1quads={mv['affine_w1_quads']:3d}"
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
