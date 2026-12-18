"""Offline regression tests for DS2 HUD comparisons."""

import json
import sys
from itertools import accumulate
from pathlib import Path

import pytest
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src/diagnostics"))
import compare_hud as hud  # noqa: E402


@pytest.fixture
def burst(tmp_path, monkeypatch):
    (tmp_path / "out").mkdir()
    (tmp_path / "fg-status.txt").write_text("FG_ACTIVITY_NEAR_TRIGGER enabled=20 generated=20")
    monkeypatch.setattr(hud, "REGIONS", {"Весь кадр": (0, 0, 1, 1)})
    monkeypatch.setattr(sys, "argv", ["compare_hud", str(tmp_path), str(tmp_path)])

    def write(gaps, drop=0):
        for i, t in enumerate(accumulate(gaps, initial=0), 1):
            p = tmp_path / "out" / f"fg_{i}.json"
            p.write_text(
                json.dumps(
                    dict(
                        seq=i,
                        relseq=i,
                        drops_total=int(i == drop),
                        stride=1,
                        width=3072,
                        height=1920,
                        format=37,
                        bpp=4,
                        ts_ns=t * 1000,
                    )
                )
            )
            p.with_suffix(".raw").write_bytes(bytes([(i // 2) * 16]))

    return write


def single_pixel(path):
    return Image.new("RGB", (1, 1), (path.with_suffix(".raw").read_bytes()[0], 0, 0))


def test_055052_keeps_all_triplets_without_guessing_pairs(burst, monkeypatch, capsys):
    burst([996, 78279, 20895, 132588, 188528, 161814, 102592])
    monkeypatch.setattr(hud, "read_frame", single_pixel, raising=False)
    assert hud.main() == 1
    out = capsys.readouterr().out
    assert "Чередование интервалов нарушено." in out
    assert "100.00%  0.00%  100.00%  0.00%  100.00%  0.00%" in out
    assert "середины троек" not in out


@pytest.mark.parametrize(
    "gaps,indices,hits",
    [
        ([1, 60] * 3 + [1], "3,5,7", 0),
        ([60, 1] * 3 + [60], "2,4,6", 3),
    ],
)
def test_reliable_pairs(burst, monkeypatch, capsys, gaps, indices, hits):
    burst(gaps)
    monkeypatch.setattr(hud, "read_frame", single_pixel, raising=False)
    assert hud.main() == 0
    out = capsys.readouterr().out
    assert f"середины троек {indices}" in out
    assert f"({hits}/3)" in out


def test_reject_dropped_frame_before_analysis(burst, capsys):
    burst([1] * 7, drop=5)
    assert hud.main() == 1
    assert "пропуск кадров" in capsys.readouterr().err
