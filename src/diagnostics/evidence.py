"""Observe only the configured game and selected options. Never copy a process environment."""

import os
from pathlib import Path


def observe(executable, driver, run, seen, proc=Path("/proc")):
    if not executable:
        return
    for folder in proc.glob("[0-9]*"):
        try:
            if folder.name in seen or folder.stat().st_uid != os.getuid():
                continue
            if (folder / "comm").read_text().strip().lower() != executable.lower()[:15]:
                continue
            if not any(
                line.endswith(" " + str(driver))
                for line in (folder / "maps").read_text().splitlines()
            ):
                continue
            env = dict(
                x.split("=", 1)
                for x in (folder / "environ").read_bytes().decode(errors="replace").split("\0")
                if "=" in x
            )
            keys = [
                "IGDEXT_XEFG_ASYNC",
                "IGDEXT_XEFG_LATENCY_FRAMES",
                "IGDEXT_XEFG_SWAPCHAIN_IMAGES",
                "IGDEXT_XELL_CAP",
            ]
            flags = " ".join(f"{key}={env[key]}" for key in keys if key in env)
            sync = int("ANV_CM_SYNC" in env)
            pace = env.get("VKD3D_FRAME_RATE", "unset")
            with (run / "pv-inject.log").open("a") as out:
                print(f"PROCESS_EVIDENCE pid={folder.name} OUR_DRIVER_LOADED", file=out)
                print(f"PLAY_OPTIONS pid={folder.name} sync={sync} pace={pace} {flags}", file=out)
            seen.add(folder.name)
        except (OSError, ValueError):
            continue
