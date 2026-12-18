"""Reconstruct pipeline callers and estimated 1D capture coordinates offline."""

import argparse
import csv
import struct
import subprocess
import tempfile
from collections import Counter
import re
import sys
from collections import defaultdict
from pathlib import Path


def owners(trace):
    callers = {}
    seen = defaultdict(set)
    for line in trace:
        match = re.search(r"\[(\d+)\] +(.*)", line)
        if not match:
            continue
        tid, message = match.groups()
        if message.startswith("CreateComputePipelineState #"):
            callers.pop(tid, None)
        if message.startswith("callers(CreateComputePipelineState):"):
            callers[tid] = message.split("<")[1].strip()
        kernel = re.match(r"kernel hash ([0-9a-f]{16}) -> placeholder", message)
        if kernel:
            seen[kernel[1]].add(callers.pop(tid, "unknown"))
    return seen


def scan(root, label):
    path = root / f"scan-{label}flags.txt"
    return {
        parts[1]: parts[3:]
        for parts in map(str.split, path.read_text().splitlines())
        if len(parts) == 5 and parts[3].startswith("grf=")
    }


def inventory(root):
    with (root / "igdext_trace.log").open(errors="replace") as trace:
        callers = owners(trace)
    current, full = scan(root, "current"), scan(root, "all")
    hashes = {p.stem for p in (root / "kernels").glob("*.spv")}
    if (
        len(hashes) == 0
        or hashes != callers.keys()
        or hashes != full.keys()
        or hashes != current.keys()
    ):
        raise ValueError("Incomplete kernel coverage")
    with (root / "kernel-map.csv").open() as source:
        rows = [r for r in csv.DictReader(source) if r["order"].isdigit()]
    if len(rows) != len(hashes) or {r["hash"] for r in rows} != hashes:
        raise ValueError("Incomplete coordinate map")
    for row in rows:
        key = row["hash"]
        slots = sorted((root / "captures").glob(f"*cap_{row['x']}_{row['y']}_*.bin"))
        options = (root / "kernels" / (key + ".opt")).read_text().strip()
        yield dict(
            hash=key,
            caller="|".join(sorted(callers[key])),
            name=row["name"],
            estimated_xy=f"{row['x']},{row['y']}",
            capture=row["dispatch_1d"],
            slot_bytes=" ".join(f"{p.stem}:{p.stat().st_size}" for p in slots),
            original_options=options,
            current=" ".join(current[key]),
            full=" ".join(full[key]),
            scratch_screen="pass" if full[key][-1] == "ptmb=none" else "reject",
        )


def resource_access(assembly, bindings):
    """Count statically resolved UGM and data cache reads and writes."""
    messages = Counter(
        (int(index), op)
        for op, index in re.findall(r"\b(load|store)\.ugm\.[^\s;]*?\.bti\[(\d+)\]", assembly)
    )
    # Mesa brw_eu.h stores the DC surface index in descriptor bits 7:0.
    # Require an immediate final descriptor and an explicit IGA direction.
    dc = Counter()
    for line in assembly.splitlines():
        if not re.search(r"\bsend\.dc[01]\s", line):
            continue
        code, _, annotation = line.partition("//")
        desc = re.search(r"\s0x([0-9a-fA-F]+)\s*(?:\{[^}]*\})?\s*$", code)
        direction = re.search(r";[^;]*?\b(read|write|store)\b", annotation)
        if desc and direction:
            index = int(desc[1], 16) & 255
            if index < 253:
                dc[index, "load" if direction[1] == "read" else "store"] += 1
    slots = []
    for slot, binding in enumerate(bindings):
        reads = messages[binding, "load"] + dc[binding, "load"]
        writes = messages[binding, "store"] + dc[binding, "store"]
        slots.append(f"s{slot}=bti{binding}:L{reads}:S{writes}")
    unknown = sorted({index for index, _ in messages + dc} - set(bindings))
    return dict(
        dc_loads=sum(n for (_, op), n in dc.items() if op == "load"),
        dc_stores=sum(n for (_, op), n in dc.items() if op == "store"),
        access_slots=" ".join(slots),
        unmapped_bti=" ".join(map(str, unknown)),
        ugm_loads=sum(n for (_, op), n in messages.items() if op == "load"),
        ugm_stores=sum(n for (_, op), n in messages.items() if op == "store"),
    )


def instructions(path):
    """CMK2 layout from src/xess-xmx-linux/tools/cmk_pack.py."""
    data = path.read_bytes()
    size, grf, slm = struct.unpack_from("<3I", data, 4)
    surfaces = struct.unpack_from("<I", data, 180)[0]
    if data[:4] != b"CMK2" or size == 0 or len(data) != 472 + size or surfaces > 24:
        raise ValueError(f"Bad CMK2 header in {path}")
    with tempfile.NamedTemporaryFile(suffix=".krn") as code:
        code.write(data[-size:])
        code.flush()
        result = subprocess.run(
            ["iga64", "-d", "-p=12p71", code.name], capture_output=True, text=True, check=True
        )
    ops = re.findall(r"\b([a-z][a-z0-9_.]*) +\((\d+)\|", result.stdout)
    if not ops:
        raise ValueError(f"No instructions decoded in {path}")
    counts = Counter(op.split(".")[0] for op, _ in ops)
    widths = Counter(int(width) for _, width in ops)
    bindings = struct.unpack_from(f"<{surfaces}I", data, 184)
    return dict(
        **resource_access(result.stdout, bindings),
        code_bytes=size,
        grf=grf,
        slm_bytes=slm,
        surfaces=surfaces,
        dp4a=counts["dp4a"],
        dpas=counts["dpas"],
        sends=counts["send"],
        widths=" ".join(f"{n}:{widths[n]}" for n in sorted(widths)),
        decoder_warnings=" ".join(result.stderr.splitlines()),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--packed", type=Path)
    parser.add_argument("session", type=Path)
    args = parser.parse_args()
    rows = list(inventory(args.session))
    if args.packed:
        for row in rows:
            row.update(instructions(args.packed / (row["hash"] + ".cmk")))
    writer = csv.DictWriter(sys.stdout, fieldnames=rows[0], lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
