"""Compare two DS2 XeFG bursts using a changed-pixel test."""

import argparse
import json
import sys
from pathlib import Path
from statistics import median

from PIL import Image, ImageChops

# Full-resolution boxes in the 3072x1728 picture, excluding the black bars.
REGIONS = {
    "Подсказка справа": (1840, 1160, 3072, 1560),
    "Задание слева": (0, 0, 1180, 460),
    "Гребень справа": (1540, 736, 3032, 980),
    "Земля слева": (0, 980, 760, 1680),
    "Весь кадр": (0, 0, 3072, 1728),
}


def centers(times):
    """Estimate pair phase from command recording gaps, not display times."""
    gaps = [b - a for a, b in zip(times, times[1:])]
    odd, even = gaps[::2], gaps[1::2]
    short, long = sorted((median(odd), median(even)))
    if min(gaps) <= 0 or long < 2 * short:
        raise ValueError("По интервалам нельзя определить границы пар.")
    chosen = (3, 5, 7) if median(odd) == short else (2, 4, 6)
    if any(gaps[k - 1] >= gaps[k - 2] for k in chosen):
        raise ValueError("Чередование интервалов нарушено.")
    return chosen


def max_diff(a, b):
    r, g, blue = ImageChops.difference(a, b).split()
    return ImageChops.lighter(ImageChops.lighter(r, g), blue)


def read_frame(path):
    raw = path.with_suffix(".raw").read_bytes()
    if len(raw) != 3072 * 1920 * 4:
        raise ValueError(f"{path}: неверный размер RAW.")
    picture = Image.frombytes("RGBA", (3072, 1920), raw).crop((0, 96, 3072, 1824))
    return picture.convert("RGB")


def measure(run):
    status = (run / "fg-status.txt").read_text()
    if not status.startswith("FG_ACTIVITY_NEAR_TRIGGER "):
        raise ValueError(f"{run}: активность XeFG не подтверждена.")
    files = sorted((run / "out").glob("fg_*.json"))
    if len(files) != 8:
        raise ValueError(f"{run}: нужны 8 кадров, найдено {len(files)}.")
    meta = [json.loads(p.read_text()) for p in files]
    for i, m in enumerate(meta):
        if (
            m["seq"] != i + 1
            or m["relseq"] != meta[0]["relseq"] + i
            or m["drops_total"]
            or m["stride"] != 1
        ):
            raise ValueError(f"{run}: пропуск кадров или неверный шаг.")
        if (m["width"], m["height"], m["format"], m["bpp"]) != (3072, 1920, 37, 4):
            raise ValueError(f"{run}: ожидается RGBA8 3072×1920.")
    times = [m["ts_ns"] for m in meta]
    if any(b <= a for a, b in zip(times, times[1:])):
        raise ValueError(f"{run}: нарушен порядок временных меток.")
    counts = {}
    frames = []
    for seq, p in enumerate(files, 1):
        frames.append(read_frame(p))
        frames = frames[-3:]
        if len(frames) < 3:
            continue
        a, b, c = frames
        changed = max_diff(a, c).point([0] * 16 + [255] * 240)
        same = max_diff(b, c).point([255] + [0] * 255)
        repeated = ImageChops.darker(changed, same)
        counts[seq - 1] = {
            name: (repeated.crop(box).histogram()[255], changed.crop(box).histogram()[255])
            for name, box in REGIONS.items()
        }
    if not any(row["Весь кадр"][1] for row in counts.values()):
        raise ValueError(f"{run}: движения не обнаружено.")
    return times, counts


def report(label, run):
    times, counts = measure(run)
    print(
        f"{label} {run.name} · интервалы записи команд, мс",
        "  ".join(f"{(b - a) / 1e6:.3f}" for a, b in zip(times, times[1:])),
    )
    print("  Совпадение B=C при изменении A→C · номера B", *counts)
    for name in REGIONS:
        values = [row[name] for row in counts.values()]
        print(f"  {name}  " + "  ".join(f"{h / n:.2%}" if n else "—" for h, n in values))
    try:
        indices = centers(times)
    except ValueError as error:
        print(f"  {error} Границы пар не определены. Показаны все тройки.")
        return False
    if not any(counts[i]["Весь кадр"][1] for i in indices):
        raise ValueError(f"{run}: в выбранных тройках движения не обнаружено.")
    print(f"  По интервалам записи команд · середины троек {','.join(map(str, indices))}")
    for name in REGIONS:
        hits, total = map(sum, zip(*(counts[i][name] for i in indices)))
        ratio = f"{hits / total:.2%}" if total else "нет изменений"
        print(f"  {name}  {ratio}  ({hits}/{total})")
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reference", type=Path)
    parser.add_argument("capture", type=Path)
    args = parser.parse_args()
    try:
        reference_paired = report("Исходный", args.reference)
        capture_paired = report("Новый", args.capture)
    except (OSError, KeyError, ValueError, TypeError) as error:
        print(f"Сравнение недоступно. {error}", file=sys.stderr)
        return 1
    print("Видимость HUD проверьте по кадрам. Совпадение пикселей не доказывает генерацию.")
    return 0 if reference_paired and capture_paired else 1


if __name__ == "__main__":
    sys.exit(main())
