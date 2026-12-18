import json
import os
import subprocess
import time
from pathlib import Path


def read_status(folder):
    source = folder / "signals.csv"
    if not source.exists() or time.time() - source.stat().st_mtime > 3:
        return "NO DATA"
    with source.open("rb") as f:
        f.seek(max(0, os.fstat(f.fileno()).st_size - 256))
        lines = f.read().split(b"\n")
    if len(lines) < 2:
        return "NO DATA"
    try:
        row = list(map(int, lines[-2].split(b",")))
        if len(row) not in (5, 8):
            return "NO DATA"
        ms, calls, state, signals = row[:4]
    except ValueError:
        return "NO DATA"
    if not 1000 <= ms <= 3000 or calls < 1:
        return "NO DATA"
    if state == 1:
        label = "SIGNAL" if signals > 0 else "REQUEST"
    else:
        label = "OFF" if state == 0 and not signals else "UNKNOWN"
    extent = f" {row[5]}x{row[6]}" if len(row) == 8 and row[5] and row[6] else ""
    return f"{label} | XeLL {calls * 1000 / ms:.0f}/s{extent}"


def power_sample(gpu, sysfs=Path("/sys/class"), sensors=None):
    """Best-effort snapshot for the MTL laptop, aligned to the MangoHud log clock."""

    def read(path):
        try:
            return path.read_text(encoding="ascii").strip() or None
        except (OSError, UnicodeError):
            return None

    supply = sysfs / "power_supply"
    freq = sysfs / "drm" / gpu / "device/tile0/gt0/freq0"
    if sensors is None:
        sensors = {}
    zone = sensors.get("cpu")
    if zone is None or read(zone / "type") != "TCPU":
        zone = next(
            (
                path
                for path in (sysfs / "thermal").glob("thermal_zone*")
                if read(path / "type") == "TCPU"
            ),
            None,
        )
        sensors["cpu"] = zone
    cpu = read(zone / "temp") if zone else None
    return dict(
        gpu_mhz=read(freq / "act_freq"),
        cpu_millic=cpu,
        package_limit_uw=read(sysfs / "powercap/intel-rapl:0/constraint_0_power_limit_uw"),
        unix_ns=time.time_ns(),
        ac_online=read(supply / "ADP1/online"),
        battery_pct=read(supply / "BAT0/capacity"),
        battery_status=read(supply / "BAT0/status"),
        gpu_throttle=read(freq / "throttle/reasons"),
    )


def wait_child(child, folder, power_log=None, gpu=None, fps_only=False, observe=None):
    if not folder:
        return child.wait()
    previous = None
    sensors = {}
    while True:
        try:
            return child.wait(timeout=1)
        except subprocess.TimeoutExpired:
            pass
        if observe:
            observe()
        if power_log and gpu:
            try:
                sample = power_sample(gpu, sensors=sensors)
                with power_log.open("a", encoding="ascii") as stream:
                    stream.write(json.dumps(sample) + "\n")
            except OSError:
                # Losing optional telemetry must not affect the overlay or DLL lifetime.
                power_log = None
        try:
            status = read_status(folder)
            if status != previous:
                if not fps_only:
                    temp = folder / "current.tmp"
                    temp.write_text(status + "\n")
                    temp.replace(folder / "current.txt")
                previous = status
                print("XeFG", status, flush=True)
        except OSError:
            # A failed display update must never trigger rollback mid-game.
            continue
