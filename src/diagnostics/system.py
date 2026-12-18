import os
import shutil
from pathlib import Path


def devices(sysfs=Path("/sys/class/drm"), dev=Path("/dev/dri")):
    for node in sorted(sysfs.glob("renderD*")):
        path = node / "device"
        try:
            vendor, device = [int((path / name).read_text(), 16) for name in ("vendor", "device")]
        except (ValueError, OSError):
            continue
        target = (vendor, device) == (0x8086, 0x7D55)
        accessible = os.access(dev / node.name, os.R_OK | os.W_OK)
        if target:
            status = "target-meteor-lake" if accessible else "target-inaccessible"
        elif vendor == 0x8086:
            status = "intel-unverified"
        else:
            status = "unsupported"
        yield dict(
            node=node.name,
            vendor=hex(vendor),
            pci=hex(device),
            driver=(
                (path / "driver").resolve().name if (path / "driver").is_symlink() else "unknown"
            ),
            target=target,
            accessible=accessible,
            status=status,
        )


def compatible(*args):
    return next((d["node"] for d in devices(*args) if d["target"] and d["accessible"]), None)


def doctor(base):
    commands = "git gcc g++ x86_64-w64-mingw32-g++ cmake ninja patch meson curl ar tar flatpak gamescope Xwayland mangohud umu-run wine vulkaninfo iga64"
    return dict(
        devices=list(devices()),
        dependencies={k: bool(shutil.which(k)) for k in commands.split()},
        runtime={
            file: (base / "current" / file).is_file()
            for file in (
                "igdext64.dll",
                "libvulkan_intel.so",
                "tools/cm-compile.sh",
                "igc/neo/bin/ocloc",
            )
        },
    )
