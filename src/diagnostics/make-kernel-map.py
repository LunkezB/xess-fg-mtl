#!/usr/bin/env python3
"""Build a per-kernel dispatch map for a live XeSS-FG run.

Correlates four independent evidence sources by order/index:
  1. igdext_trace.log  : "kernel hash <16hex> -> placeholder" lines give the
                         D3D12 CreateComputePipelineState order.
  2. runtime-compile*.log : "cm-compile ok: <hash>_..." / "PACK FAILED ... <hash>.spv".
  3. ANV_CM_CAPTURE slot dir : cap_<x>_<y>_n<k>_s<n>.bin (CPU readback) and
                         gcap_<x>_<y>_... (GPU pre-dispatch copy).
  4. capture spec: "x,y:n;x,y:n;..." selects coordinates and dispatch numbers.

ANV assigns x first, then y, for each new hash. The shim's first-seen
order estimates the driver's order for a single session. GCAP_OK means
a nonempty readback file, without proving completion of the target kernel.

Usage:
  python3 src/diagnostics/make-kernel-map.py --print-spec 92
  python3 src/diagnostics/make-kernel-map.py --trace TRACE.log [--compile COMPILE.log] \
      --capdir CAPDIR --spec capture-spec.txt [--names logs/kernel-names.csv] \
      [--out kernel-map.csv]
"""

from __future__ import annotations

import argparse
import csv
import os
import re
import sys

HASH_RE = re.compile(r"kernel hash ([0-9a-f]{16}) -> (\w+)")
OK_RE = re.compile(r"cm-compile ok: ([0-9a-f]{16})_")
FAIL_RE = re.compile(r"cm-compile PACK FAILED: .*/([0-9a-f]{16})\.spv")
CAP_RE = re.compile(r"^(cap|gcap)_(\d+)_(\d+)_n(\d+)_s(\d+)\.bin$")


def read_lines(path):
    with open(path, "r", errors="replace") as fh:
        return fh.read().splitlines()


def parse_spec(text):
    coords = []
    for item in text.strip().split(";"):
        item = item.strip()
        if not item:
            continue
        xy, _, n = item.partition(":")
        x, y = xy.split(",")
        coords.append((int(x), int(y), int(n) if n else 1))
    return coords


def anv_slot(index):
    """Zero-based first-seen index, as in Mesa patch 0001 anv_cm_log_id."""
    return index % 16 + 1, index // 16 + 1


def has_nonzero_bytes(path):
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            if block.count(0) != len(block):
                return True
    return False


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument(
        "--print-spec",
        type=int,
        metavar="COUNT",
        help="print a first-dispatch capture filter for COUNT distinct hashes",
    )
    ap.add_argument("--trace")
    ap.add_argument("--compile")
    ap.add_argument("--capdir")
    ap.add_argument("--spec")
    ap.add_argument("--names")
    ap.add_argument(
        "--coord-mode",
        choices=["trace-order", "xefg-only"],
        default="trace-order",
        help="xefg-only: filter by libxess_fg.dll caller after assigning all slots",
    )
    ap.add_argument("--out", default="kernel-map.csv")
    args = ap.parse_args(argv)
    if args.print_spec is not None:
        if not 1 <= args.print_spec <= 256:
            ap.error("COUNT must be in 1..256")
        print(";".join("%d,%d:1" % anv_slot(i) for i in range(args.print_spec)))
        return 0
    if not (args.trace and args.spec and args.capdir):
        ap.error("mapping requires --trace, --spec and --capdir")
    if not os.path.isdir(args.capdir):
        ap.error("capture directory does not exist")

    trace_order = []
    trace_state = {}
    fg_hashes = set()
    fg_caller = False
    for line in read_lines(args.trace):
        if "callers(CreateComputePipelineState)" in line:
            fg_caller = "libxess_fg.dll" in line.lower()
        m = HASH_RE.search(line)
        if m:
            h, state = m.group(1), m.group(2)
            if fg_caller:
                fg_hashes.add(h)
            fg_caller = False
            if h not in trace_state:
                trace_order.append(h)
            trace_state[h] = state
    if len(trace_order) > 256:
        ap.error("ANV saturates at slot 256. Further hashes cannot be attributed.")

    compile_status = {}
    compile_time = {}
    compile_lines = read_lines(args.compile) if args.compile else ()
    for line in compile_lines:
        m = OK_RE.search(line)
        if m:
            compile_status[m.group(1)] = "OK"
            t = line.rsplit(" in ", 1)
            compile_time[m.group(1)] = t[1].strip() if len(t) == 2 else ""
            continue
        m = FAIL_RE.search(line)
        if m:
            compile_status.setdefault(m.group(1), "PACK_FAIL")

    caps = {}
    gcaps = {}
    nonzero = {}
    for name in os.listdir(args.capdir):
        m = CAP_RE.match(name)
        if not m:
            continue
        kind, x, y = m.group(1), int(m.group(2)), int(m.group(3))
        slot = (x, y)
        path = os.path.join(args.capdir, name)
        size = os.path.getsize(path)
        target = caps if kind == "cap" else gcaps
        target.setdefault(slot, []).append((name, size))
        if size and has_nonzero_bytes(path):
            nonzero.setdefault(slot, []).append((name, size))

    names = {}
    if args.names and os.path.isfile(args.names):
        with open(args.names, newline="") as fh:
            for row in csv.reader(fh):
                if len(row) >= 2 and row[0] != "hash":
                    names[row[0]] = row[1]

    requested = {(x, y) for x, y, _ in parse_spec("".join(read_lines(args.spec)))}
    rows = []
    for idx, hash_ in enumerate(trace_order):
        if args.coord_mode == "xefg-only" and hash_ not in fg_hashes:
            continue
        x, y = slot = anv_slot(idx)
        cap_files = caps.get(slot, [])
        gcap_files = gcaps.get(slot, [])
        nz = nonzero.get(slot, [])
        has_gcap = any(size for _, size in gcap_files)
        if any(name.startswith("cap_") for name, _ in nz):
            dispatch = "CAP_NONZERO"
        elif any(size for _, size in cap_files):
            dispatch = "CAP_ZERO"
        else:
            dispatch = "CAP_EMPTY" if cap_files else "UNKNOWN"
        rows.append(
            {
                "order": idx + 1,
                "x": x,
                "y": y,
                "hash": hash_,
                "name": names.get(hash_, ""),
                "compile": compile_status.get(hash_, "NO_LOG"),
                "compile_s": compile_time.get(hash_, ""),
                "load": "YES" if has_gcap else ("PARTIAL" if cap_files else "UNKNOWN"),
                "dispatch": dispatch,
                "completion": "GCAP_OK" if has_gcap else "UNKNOWN",
                "cap_files": len(cap_files),
                "cap_bytes": sum(s for _, s in cap_files),
                "gcap_files": len(gcap_files),
                "gcap_bytes": sum(s for _, s in gcap_files),
                "nonzero_files": len(nz),
                "trace_state": trace_state.get(hash_, ""),
                "requested": "YES" if slot in requested else "NO",
                "coord_source": "inferred_from_shim_order",
            }
        )

    with open(args.out, "w", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(rows[0].keys()) if rows else ["order"])
        writer.writeheader()
        writer.writerows(rows)

    print(f"wrote {args.out}: rows={len(rows)} coord_mode={args.coord_mode}")
    if args.coord_mode == "xefg-only":
        print(f"  distinct_hashes={len(trace_order)} xefg_callers={len(fg_hashes)}")
    for key in ("requested", "compile", "load", "dispatch", "completion"):
        counts = {}
        for r in rows:
            counts[r[key]] = counts.get(r[key], 0) + 1
        print(f"  {key}: " + ", ".join(f"{k}={v}" for k, v in sorted(counts.items())))
    print(f"  cap/gcap bytes total: {sum(r['cap_bytes'] + r['gcap_bytes'] for r in rows)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
