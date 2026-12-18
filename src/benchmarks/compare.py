"""Compare 60 s DS2 sessions. MangoHud file mtime approximates log stop."""

import argparse
import csv
import json
import math
import re
from pathlib import Path
from statistics import mean, median

from src.launcher.config import profile

from src.launcher.session import require

NESTED_DISPLAYS = profile("death-stranding-2")["displays"]


def summary(ms):
    require(len(ms) >= 100 and all(math.isfinite(x) and x > 0 for x in ms), "Invalid frame times")
    slow = sorted(ms, reverse=True)[: math.ceil(len(ms) / 100)]
    return dict(
        frames=len(ms),
        fps=1000 / mean(ms),
        low1=1000 / mean(slow),
        mean_ms=mean(ms),
        worst_ms=max(ms),
        stalls_100ms=sum(x >= 100 for x in ms),
    )


def present_timing(ms):
    """Intervals between MangoHud samples. These are not panel scan-out times."""
    stats = summary(ms)
    ordered = sorted(ms)
    # Adjacent comparisons work across either phase of a two-present burst.
    burst = sum(min(a, b) < 2 and max(a, b) > 40 for a, b in zip(ms, ms[1:]))
    # At 30 rendered FPS the long interval may already be below 40 ms.
    alternating = sum((a < 2) != (b < 2) for a, b in zip(ms, ms[1:]))
    stats.update(
        p05_ms=ordered[math.ceil(0.05 * len(ms)) - 1],
        p95_ms=ordered[math.ceil(0.95 * len(ms)) - 1],
        under_2ms_pct=100 * sum(t < 2 for t in ms) / len(ms),
        alternating_2ms_pct=100 * alternating / (len(ms) - 1),
        burst_neighbors_pct=100 * burst / (len(ms) - 1),
        mean_neighbor_delta_ms=mean(abs(a - b) for a, b in zip(ms, ms[1:])),
    )
    return stats


def mango(path, *, timeline=False):
    with path.open(encoding="utf-8-sig") as file:
        header = next((line for line in file if line.startswith("fps,frametime,")), None)
        require(header, "Missing MangoHud CSV header")
        rows = list(csv.DictReader(file, fieldnames=header.strip().split(",")))
    require(len(rows) >= 100, "Short recording")
    times = [int(r["elapsed"]) for r in rows]
    require(all(b > a for a, b in zip(times, times[1:])), "Nonmonotonic MangoHud clock")
    duration = (times[-1] - times[0]) / 1e9
    require(58 <= duration <= 62, "Expected 60 s recording")
    reported = [float(r["frametime"]) for r in rows[1:]]
    require(
        abs(sum(reported) / 1000 - duration) < duration * 0.05,
        "Sampled log, need per-present log_interval=0",
    )
    # Compute lows from adjacent log timestamps, even if frametime is smoothed.
    ms = [(b - a) / 1e6 for a, b in zip(times, times[1:])]
    load = [float(r["gpu_load"]) for r in rows]
    require(all(0 <= x <= 100 for x in load) and max(load) > 0, "Missing GPU telemetry")
    clocks = [float(r.get("gpu_core_clock") or 0) for r in rows]
    clock = mean(clocks) if all(math.isfinite(x) and x > 0 for x in clocks) else None
    timing = present_timing(ms)
    if timeline:
        # Assign each full interval to its start bucket, including boundary straddlers.
        buckets = {}
        for i, dt in enumerate(ms):
            start = (times[i] - times[0]) // 10_000_000_000 * 10
            intervals, frequencies, loads = buckets.setdefault(start, ([], [], []))
            intervals.append(dt)
            frequencies.append(clocks[i])
            loads.append(load[i])
        timing["windows"] = [
            dict(
                start_s=start,
                intervals=len(dt),
                duration_ms=sum(dt),
                fps=1000 / mean(dt),
                gpu_clock_mhz=mean(freq) if clock is not None else None,
                gpu_percent=mean(util),
                worst_ms=max(dt),
                stalls_100ms=sum(x >= 100 for x in dt),
            )
            for start, (dt, freq, util) in buckets.items()
        ]
    return timing, mean(load), clock, duration


def mango_log(folder):
    logs = [
        p
        for p in folder.glob("*.csv")
        if p.stem != "signals"
        and not p.stem.startswith(("render-", "gpu-"))
        and not p.stem.endswith("_summary")
    ]
    require(len(logs) == 1, f"Need one MangoHud CSV in {folder}")
    return logs[0]


def output_only(run):
    meta = json.loads((run / "session.json").read_text())
    require(meta["metrics"] and meta["exit"] == 0 and not meta["signals"], "Incomplete session")
    log = mango_log(Path(meta["metrics"]))
    timing, load, clock, duration = mango(log, timeline=True)
    end = log.stat().st_mtime_ns
    return dict(
        run=str(run),
        scene=meta["scene"],
        requested_mode=meta["mode"],
        output=timing,
        gpu_percent=load,
        gpu_clock_mhz=clock,
        render=None,
        telemetry=telemetry(run / "power.jsonl", end - round(duration * 1e9), end),
    )


def verify_options(run, meta):
    # Older sessions predate the observer's process-level option checks.
    if "pace_fps" not in meta or (meta["steam"] and "platform" not in meta):
        return "unverified"
    evidence = (run / "pv-inject.log").read_text()
    pids = set(re.findall(r"PROCESS_EVIDENCE pid=(\d+) OUR_DRIVER_LOADED", evidence))
    records = re.findall(r"PLAY_OPTIONS pid=(\d+) sync=([01]) pace=(\S+)([^\n]*)", evidence)
    matched = [(pid, sync, cap, extra.split()) for pid, sync, cap, extra in records if pid in pids]
    expected = (str(int(meta["sync"])), str(meta["pace_fps"] or "unset"))
    require(
        pids and {r[0] for r in matched} == pids and {r[1:3] for r in matched} == {expected},
        f"Game process options missing or mismatched: {run}",
    )
    options = meta.get("experiment", {})
    if "MESA_GPU_TRACES" in options:
        return "diagnostic-unverified"
    flags = sorted(f"{k}={v}" for k, v in options.items())
    require(
        all(sorted(extra) == flags for _, _, _, extra in matched), "Unexpected FG process options"
    )
    return "verified"


def color_size(folder, start, end, mode, display):
    if mode == "off":
        return None
    with (folder / "signals.csv").open() as file:
        samples = []
        for row in csv.reader(file):
            ms, _, state, signals, ui, width, height, ticks = map(int, row)
            stamp = ticks * 100 - 11644473600000000000
            if stamp - ms * 1_000_000 >= start and stamp <= end:
                require(
                    1000 <= ms <= 3000 and state == 1 and signals > 0 and ui == int(mode == "on"),
                    "Unconfirmed generation inside recording",
                )
                require(width > 0 and height > 0, "No successful color tag")
                samples.append((stamp, ms, width, height))
    require(
        len(samples) >= 20 and samples[0][0] - start < 4e9 and end - samples[-1][0] < 4e9,
        "Missing XeFG color samples",
    )
    require(
        all(abs(b[0] - a[0] - b[1] * 1e6) < 250e6 for a, b in zip(samples, samples[1:])),
        "Discontinuous XeFG status",
    )
    sizes = {s[2:] for s in samples}
    require(len(sizes) == 1, "XeFG color size changed during recording")
    width, height = sizes.pop()
    if display in NESTED_DISPLAYS:
        expected = NESTED_DISPLAYS[display][0]
        require(width == expected, f"Expected XeFG width {expected}, got {width}")
        # DS2 tags the 16:9 image within the 16:10 Gamescope surface.
        require(
            height == expected * 9 // 16, f"Expected XeFG height {expected * 9 // 16}, got {height}"
        )
    return [width, height]


def telemetry(path, start, end):
    if not path.exists():
        return None
    with path.open() as stream:
        samples = [row for row in map(json.loads, stream) if start <= row["unix_ns"] <= end]
    stamps = [row["unix_ns"] for row in samples]
    gaps = [b - a for a, b in zip([start] + stamps, stamps + [end])]
    coverage = max(gaps) <= 2_500_000_000 and all(b > a for a, b in zip(stamps, stamps[1:]))
    result = dict(
        samples=len(samples),
        max_gap_s=max(gaps) / 1e9,
        ac_confirmed=coverage
        and len(samples) >= 55
        and all(row.get("ac_online") == "1" for row in samples),
    )
    for key in ("gpu_mhz", "cpu_millic", "package_limit_uw", "battery_pct"):
        values = [int(row[key]) for row in samples if str(row.get(key)).isdigit()]
        if values:
            result[key] = dict(
                count=len(values), minimum=min(values), mean=mean(values), maximum=max(values)
            )
    result["throttle_reasons"] = sorted(
        {row["gpu_throttle"] for row in samples if row.get("gpu_throttle")}
    )
    return result


def measure(run):
    meta = json.loads((run / "session.json").read_text())
    require(
        meta["metrics"] and meta["scene"] and meta["exit"] == 0 and not meta["signals"],
        "Incomplete session",
    )
    require(meta.get("driver_confirmed", meta["steam"]), "Unconfirmed private driver")
    folder = Path(meta["metrics"])
    render = list(folder.glob("render-*.csv"))
    require(len(render) == 1, f"Need one render CSV in {folder}")
    log = mango_log(folder)
    output, gpu, clock, seconds = mango(log)
    end = log.stat().st_mtime_ns
    start = end - round(seconds * 1e9)
    with render[0].open() as file:
        data = [
            (int(t) * 100 - 11644473600000000000, int(i), int(fg), int(ui))
            for t, i, fg, ui in csv.reader(file)
        ]
    require(
        data and data[0][0] <= start and data[-1][0] >= end,
        "XeLL must cover recording, allow post-roll",
    )
    window = [row for row in data if start <= row[0] <= end]
    mode = meta["mode"]
    require(
        all(
            fg == int(mode != "off") and (mode == "off" or ui == int(mode == "on"))
            for _, _, fg, ui in window
        ),
        "XeLL FG or accepted UI state disagrees with requested mode",
    )
    require(all(b[1] == a[1] + 1 for a, b in zip(window, window[1:])), "XeLL frame discontinuity")
    render_stats = summary([(b[0] - a[0]) / 1e6 for a, b in zip(window, window[1:])])
    require(
        abs(render_stats["mean_ms"] * render_stats["frames"] / 1000 - seconds) < 0.5,
        "Incomplete render window",
    )
    display = meta.get("display", "direct")
    size = color_size(folder, start, end, mode, display) if "display" in meta else None
    return meta, dict(
        telemetry=telemetry(run / "power.jsonl", start, end),
        experiment=meta.get("experiment", {}),
        mode=mode,
        sync=meta["sync"],
        display=display,
        color_size=size,
        pace_fps=meta.get("pace_fps"),
        process_options=verify_options(run, meta),
        render=render_stats,
        output=output,
        output_per_render=output["fps"] / render_stats["fps"],
        gpu_percent=gpu,
        gpu_clock_mhz=clock,
        session_seconds=meta["seconds"],
        launcher_exit=meta["exit"],
    )


def frame_changes(base, trial):
    return {
        name: 100 * (trial[stream][metric] / base[stream][metric] - 1)
        for name, stream, metric in (
            ("render_fps", "render", "fps"),
            ("output_fps", "output", "fps"),
            ("output_low1", "output", "low1"),
            ("p95_ms", "output", "p95_ms"),
        )
    }


def compare(paths):
    rows = [measure(path) for path in paths]
    require(
        len({(m.get("game"), m.get("platform")) for m, _ in rows}) == 1, "Mixed games or platforms"
    )
    if len(rows) >= 6:
        require(len({path.resolve() for path in paths}) == len(paths), "Duplicate session")
        require(
            len({Path(meta["metrics"]).resolve() for meta, _ in rows}) == len(rows),
            "Duplicate metrics directory",
        )
        return repeated(rows)
    return comparison(rows)


def repeated(rows):
    """Alternating control/trial runs. Keep pair deltas visible alongside medians."""
    require(len(rows) % 2 == 0, "Expected matched pairs")
    first = rows[0][0]
    pairs = []
    for index, (meta, stats) in enumerate(rows):
        require(
            all(meta[k] == first[k] for k in ("scene", "steam", "gpu", "candidate")),
            "Mixed benchmark conditions",
        )
        require(stats["telemetry"] and stats["telemetry"]["ac_confirmed"], "Need AC telemetry")
        require(stats["process_options"] == "verified", "Need verified process options")
        reference = rows[index % 2][1]
        require(
            all(
                stats[k] == reference[k]
                for k in ("experiment", "mode", "sync", "pace_fps", "display", "color_size")
            )
            and meta.get("fps_only") == first.get("fps_only"),
            "Inconsistent pair order or settings",
        )
        if index % 2:
            pairs.append(comparison(rows[index - 1 : index + 1]))
    deltas = [pair["change_percent"] for pair in pairs]
    return dict(
        pairs=pairs,
        median_change_percent={k: median(d[k] for d in deltas) for k in deltas[0]},
        all_render_gains_at_least_3pct=all(d["render_fps"] >= 3 for d in deltas),
    )


def comparison(rows):
    first = rows[0][0]
    for key in ("scene", "steam", "gpu", "candidate"):
        require(all(meta[key] == first[key] for meta, _ in rows), f"Mixed {key}")
    modes = {meta["mode"] for meta, _ in rows}
    syncs = {meta["sync"] for meta, _ in rows}
    caps = {meta.get("pace_fps") for meta, _ in rows}
    displays = {stats["display"] for _, stats in rows}
    require(len({meta.get("fps_only", False) for meta, _ in rows}) == 1, "Mixed overlay settings")
    series = [stats for _, stats in rows]
    result = dict(scene=first["scene"], series=series)
    if len(rows) == 1:
        return result
    variants = {tuple(sorted(row["experiment"].items())) for row in series}
    require(
        all("MESA_GPU_TRACES" not in row["experiment"] for row in series),
        "Exclude diagnostic overhead from comparisons",
    )
    if len(variants) > 1:
        require(
            all(row["process_options"] == "verified" for row in series),
            "Need verified process options for FG experiment",
        )
        require(
            len(rows) == 2
            and () in variants
            and modes == {"on"}
            and len(displays) == 1
            and syncs == {True}
            and caps == {None}
            and series[0]["color_size"] == series[1]["color_size"],
            "Change only one FG option",
        )
        base, trial = sorted(series, key=lambda row: bool(row["experiment"]))
        require(len(trial["experiment"]) == 1, "Multiple FG options")
        result["experiment"] = next(iter(trial["experiment"]))
        result["change_percent"] = frame_changes(base, trial)
        result["render_delta_ms"] = trial["render"]["mean_ms"] - base["render"]["mean_ms"]
        return result
    if len(caps) > 1:
        require(
            len(displays) == len(syncs) == len(modes) == 1 and len(rows) == 2 and None in caps,
            "Change only pacing and include one uncapped control",
        )
    if len(displays) > 1:
        require(
            len(rows) == 2
            and len(modes) == len(syncs) == 1
            and "off" not in modes
            and displays <= {"direct", *NESTED_DISPLAYS}
            and displays.intersection({"1000p", "1200p"}),
            "Change only display for resolution comparison",
        )
        base, reduced = sorted(
            series,
            key=lambda x: NESTED_DISPLAYS.get(x["display"], NESTED_DISPLAYS["native"]),
            reverse=True,
        )
        a, b = base["color_size"], reduced["color_size"]
        require(a and b and a[0] > b[0] and a[1] > b[1], "XeFG resolution reduction not confirmed")
        result["change_percent"] = frame_changes(base, reduced)
        result["change_percent"]["pixels"] = 100 * (math.prod(b) / math.prod(a) - 1)
    elif modes == {"on", "hud"}:
        require(
            len(rows) == 2
            and len(syncs) == 1
            and len(caps) == 1
            and series[0]["color_size"] == series[1]["color_size"],
            "Change only HUD composition",
        )
        base, trial = sorted(series, key=lambda x: x["mode"] == "hud")
        result["experiment"] = "hud"
        result["render_delta_ms"] = trial["render"]["mean_ms"] - base["render"]["mean_ms"]
        result["change_percent"] = frame_changes(base, trial)
    elif modes == {"off", "on"}:
        require(
            len(rows) == 2 and len(syncs) == 1 and caps == {None},
            "Need uncapped FG off/on with identical sync",
        )
        base, trial = sorted(series, key=lambda x: x["mode"] == "on")
        result["experiment"] = "fg_on"
        # End-to-end render interval change, including any clock or scene differences.
        result["render_delta_ms"] = trial["render"]["mean_ms"] - base["render"]["mean_ms"]
        result["change_percent"] = frame_changes(base, trial)
    else:
        require(
            (len(rows) == 3 and modes == {"off", "on", "hud"} and len(syncs) == 1)
            or (len(rows) == 2 and len(modes) == 1 and (len(syncs) == 2 or len(caps) == 2)),
            "Need off/on/hud, off/on, or a pair differing only in sync or pacing",
        )
        sizes = {tuple(row["color_size"]) for row in series if row["color_size"]}
        require(len(sizes) <= 1, "Mixed XeFG color sizes")
        if len(rows) == 2:
            require(
                bool(series[0]["color_size"]) == bool(series[1]["color_size"]),
                "Mixed extent coverage",
            )
            base, trial = sorted(
                series, key=lambda x: x["pace_fps"] is not None if len(caps) > 1 else not x["sync"]
            )
            result["experiment"] = "pace_fps" if len(caps) > 1 else "sync_off"
            result["change_percent"] = frame_changes(base, trial)
            result["burst_change_points"] = (
                trial["output"]["burst_neighbors_pct"] - base["output"]["burst_neighbors_pct"]
            )
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output-only", action="store_true", help="MangoHud timeline without XeLL or FG validation"
    )
    parser.add_argument("runs", type=Path, nargs="+")
    try:
        args = parser.parse_args()
        result = [output_only(run) for run in args.runs] if args.output_only else compare(args.runs)
        print(json.dumps(result, indent=2))
    except (OSError, RuntimeError, KeyError, ValueError) as error:
        parser.error(str(error))
