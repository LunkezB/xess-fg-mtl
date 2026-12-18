"""Offline tests for the ANV hash slot layout and capture filters."""

import csv
import subprocess
import sys
from pathlib import Path

TOOL = Path(__file__).resolve().parents[1] / "src/diagnostics/make-kernel-map.py"


def run_tool(*args):
    return subprocess.run([sys.executable, TOOL, *args], capture_output=True, text=True)


def test_capture_spec():
    result = run_tool("--print-spec", "92")
    assert result.returncode == 0, result.stderr
    entries = result.stdout.strip().split(";")
    assert len(set(entries)) == len(entries) == 92
    assert entries[0] == "1,1:1"
    assert entries[15:17] == ["16,1:1", "1,2:1"]
    assert entries[-1] == "12,6:1"
    for bad in ("0", "257"):
        assert run_tool("--print-spec", bad).returncode != 0


def test_partial_reordered_spec_does_not_assign_slots(tmp_path):
    trace = tmp_path / "trace"
    hashes = [f"{i:016x}" for i in range(1, 93)]
    trace.write_text(
        "".join(
            f"callers(CreateComputePipelineState): igdext64.dll < libxess{'_fg' if i == 16 else ''}.dll < game.exe\n"
            f"kernel hash {h} -> placeholder\n"
            for i, h in enumerate(hashes + hashes[:2])
        )
    )
    spec = tmp_path / "spec"
    spec.write_text("12,6:1;1,2:1;2,1:1\n")
    names = tmp_path / "names"
    names.write_text(f"{hashes[16]},cm_main\n{hashes[-1]},output_filter\n")
    (tmp_path / "cap_1_2_n1_s0.bin").write_bytes(bytes(1024))
    (tmp_path / "gcap_2_1_n1_s0.bin").write_bytes(b"")
    (tmp_path / "cap_12_6_n1_s0.bin").write_bytes(b"\x00\x01")
    output = tmp_path / "map.csv"
    args = [
        "--trace",
        trace,
        "--capdir",
        tmp_path,
        "--spec",
        spec,
        "--names",
        names,
        "--out",
        output,
    ]
    result = run_tool(*args)
    assert result.returncode == 0, result.stderr
    with output.open() as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 92
    assert rows[0]["requested"] == "NO"
    assert rows[1]["completion"] != "GCAP_OK"
    assert rows[16]["cap_bytes"] == "1024"
    assert rows[16]["nonzero_files"] == "0"
    assert rows[16]["dispatch"] == "CAP_ZERO"
    assert rows[-1]["nonzero_files"] == "1"
    assert rows[-1]["requested"] == "YES"
    assert rows[-1]["name"] == "output_filter"
    assert rows[-1]["x"] == "12" and rows[-1]["y"] == "6"
    assert run_tool(*args, "--coord-mode", "xefg-only").returncode == 0
    with output.open() as f:
        assert list(csv.DictReader(f)) == [rows[16]]
