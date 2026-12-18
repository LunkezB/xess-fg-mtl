import json
import os
import subprocess
from pathlib import Path

import pytest

from src.benchmarks.compare import mango_log
from src.diagnostics.evidence import observe
from src.diagnostics.kernels import inventory
from src.diagnostics.system import compatible, devices
from src.launcher import main as cli
from src.launcher.options import overlay
from src.launcher.session import digest, install


@pytest.fixture
def setup(tmp_path, monkeypatch):
    for name in ("CONFIG", "CACHE", "DATA", "STATE"):
        monkeypatch.setenv(f"XDG_{name}_HOME", str(tmp_path / name))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("STEAM_COMPAT_DATA_PATH", str(tmp_path))
    monkeypatch.setenv("IGDEXT_OPTIONS2", "stale")
    monkeypatch.setenv("VKD3D_SWAPCHAIN_IMAGES", "7")
    monkeypatch.setenv("VKD3D_SWAPCHAIN_LATENCY_FRAMES", "5")
    monkeypatch.setenv("ANV_CM_SYNC", "1")
    prefix = tmp_path / "pfx"
    target = prefix / "drive_c/windows/system32/igdext64.dll"
    target.parent.mkdir(parents=True)
    runtime = tmp_path / "runtime/current"
    entries = []
    for name in (
        "igdext64.dll",
        "tools/cm-compile.sh",
        "tools/cmk_pack.py",
        "libvulkan_intel.so",
        "libVkLayer_xess_fgcap.so",
        "igc/neo/bin/ocloc",
        "igc/igc/local/lib/libigc.so",
    ):
        file = runtime / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text("test")
        file.chmod(0o700)
        entries.append(f"{digest(file)}  {name}")
    (runtime / "checksums").write_text("\n".join(entries))
    config = cli.xdg("CONFIG") / "config.toml"
    config.parent.mkdir(parents=True)
    config.write_text(
        "".join(
            f'[{platform}]\nroot="{runtime.parent}"\nprefix="{prefix}"\n'
            for platform in cli.PLATFORMS
        )
    )
    config.write_text(
        config.read_text().replace(
            "[epic]\n", '[epic]\nuri="com.epicgames.launcher://apps/test"\ngame="generic"\n'
        )
    )
    monkeypatch.setattr(cli, "compatible", lambda: "renderD128")
    return prefix, target, runtime


@pytest.mark.parametrize("platform", cli.PLATFORMS)
def test_adapters(setup, platform, monkeypatch, tmp_path):
    prefix, target, runtime = setup
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in ("umu-run", "wine", "flatpak", "proton"):
        stub = bindir / name
        stub.write_text("""#!/bin/sh
if [ "$1" = ps ]; then exit 0; fi
test "$(cat "$TARGET")" = test || exit 55
printf '%s\\n' "$@" > "$OUT"
printf '%s\\n' "${IGDEXT_OPTIONS2-unset}" "${WINEPREFIX-unset}" >> "$OUT"
exit 19
""")
        stub.chmod(0o700)
    monkeypatch.setenv("PATH", str(bindir) + ":" + os.environ["PATH"])
    monkeypatch.setenv("TARGET", str(target))
    monkeypatch.setenv("OUT", str(tmp_path / "out"))
    target.write_text("original")
    cmd = ["run", "--platform", platform, "--previous", digest(target)]
    if platform != "epic":
        cmd += (
            ["--"]
            + ([] if platform in ("umu", "wine") else ["proton"])
            + ["my game.exe", "; false"]
        )
    assert cli.main(cmd) == 19
    assert target.read_text() == "original"
    assert not cli.journal_for(prefix).exists()
    lines = (tmp_path / "out").read_text().splitlines()
    assert lines[-2] == "unset"
    if platform == "epic":
        assert "--unset-env=IGDEXT_OPTIONS2" in lines
        assert any(line.startswith("--env=VK_DRIVER_FILES=") for line in lines)
    else:
        assert lines[:2] == ["my game.exe", "; false"]
        if platform in ("umu", "wine", "wrapper"):
            assert lines[-1] == str(prefix)
    run = next(cli.config(platform)[2].iterdir())
    assert (run / "current.txt").read_text() == "NO DATA\n"
    assert json.loads((run / "icd.json").read_text())["ICD"]["library_path"] == str(
        runtime / "libvulkan_intel.so"
    )
    assert json.loads((run / "layers/fgcap.json").read_text())["layer"]["library_path"] == str(
        runtime / "libVkLayer_xess_fgcap.so"
    )


def preview(capsys, *args, action="run"):
    cli.main([action, "--platform", "steam", "--dry-run", *args, "--", "proton", "Crosshair.exe"])
    return json.loads(capsys.readouterr().out)


@pytest.mark.parametrize(
    "flags,key,val",
    [
        (["--fg-images", "6"], "IGDEXT_XEFG_SWAPCHAIN_IMAGES", "6"),
        (["--fg-latency", "3"], "IGDEXT_XEFG_LATENCY_FRAMES", "3"),
        (["--xell-cap-off"], "IGDEXT_XELL_CAP", "off"),
        (["--async-fg"], "IGDEXT_XEFG_ASYNC", "1"),
        (["--pace-fps", "60"], "VKD3D_FRAME_RATE", "60"),
        (["--capture"], "XMX_FGCAP", "1"),
    ],
)
def test_options(setup, capsys, flags, key, val):
    data = preview(capsys, *flags)
    assert data["env"][key] == val
    assert "IGDEXT_OPTIONS2" in data["unset"]
    assert "VKD3D_DISABLE_EXTENSIONS" not in data["env"]
    if key.startswith("IGDEXT_XEFG_") and "ASYNC" not in key:
        assert (
            "VKD3D_SWAPCHAIN_IMAGES" if "IMAGES" in key else "VKD3D_SWAPCHAIN_LATENCY_FRAMES"
        ) in data["unset"]
    assert not cli.xdg("STATE").exists()


def test_profile(setup, capsys):
    env = preview(capsys, "--game", "death-stranding-2", "--mode", "hud")["env"]
    assert env["IGDEXT_OPTIONS2"] == "0,0,0"
    assert env["IGDEXT_XEFG_DISABLE_UI_COMPOSITION"] == "1"
    assert "VK_EXT_descriptor_buffer" in env["VKD3D_DISABLE_EXTENSIONS"]


def test_benchmark(setup, capsys):
    data = preview(capsys, "--scene", "hill", "--trace", "--fps-only", action="benchmark")
    assert "exec=" not in data["env"]["MANGOHUD_CONFIG"]
    assert data["env"]["MESA_GPU_TRACES"] == "print_csv"
    assert {"VKD3D_FRAME_RATE", "VKD3D_SWAPCHAIN_IMAGES", "VKD3D_SWAPCHAIN_LATENCY_FRAMES"} <= set(
        data["unset"]
    )
    assert "ANV_CM_SYNC" in preview(capsys, "--sync-off")["unset"]


@pytest.mark.parametrize(
    "flags",
    [
        ["--mode", "hud"],
        ["--mode", "off", "--async-fg"],
        ["--sync-off", "--fg-images", "4"],
        ["--pace-fps", "0"],
        ["--display", "native"],
        ["--game", "../generic"],
        ["--fg-latency", "17"],
    ],
)
def test_reject_invalid(setup, flags, capsys):
    with pytest.raises(SystemExit):
        preview(capsys, *flags)


def test_overlay_guard(tmp_path):
    with pytest.raises(RuntimeError):
        overlay(None, tmp_path / "bad,exec=foo", False)


def test_missing_launcher(setup):
    with pytest.raises(SystemExit):
        cli.main(["run", "--platform", "steam", "--", "missing-launcher-test"])
    assert not setup[1].exists()


def test_error_rollback(setup, monkeypatch):
    def fail(*args, **kwargs):
        assert setup[1].read_text() == "test"
        raise OSError("spawn failed")

    monkeypatch.setattr(subprocess, "Popen", fail)
    with pytest.raises(SystemExit):
        cli.main(["run", "--platform", "steam", "--", "true"])
    assert not setup[1].exists()


def test_lock_and_recovery(setup, tmp_path):
    prefix, target, runtime = setup
    journal = cli.journal_for(prefix)
    journal.parent.mkdir(parents=True)
    dll = runtime / "igdext64.dll"
    install(target, dll, None, digest(dll), journal, tmp_path)
    with cli.locked(prefix), pytest.raises(SystemExit):
        cli.main(["recover"])
    cli.main(["recover", "--dry-run"])
    assert target.exists()
    cli.main(["recover", "--prefix", str(prefix)])
    assert not target.exists()


def test_bad_runtime(setup):
    (setup[2] / "tools/cm-compile.sh").write_text("changed")
    with pytest.raises(SystemExit):
        cli.main(["run", "--platform", "steam", "--", "true"])
    assert not setup[1].exists()


@pytest.mark.parametrize(
    "vendor,pci,expected_status",
    [
        ("0x8086", "0x7d55", "target-meteor-lake"),
        ("0x8086", "0x1234", "intel-unverified"),
        ("0x1002", "0x744c", "unsupported"),
    ],
)
def test_gpu(vendor, pci, expected_status, tmp_path):
    path = tmp_path / "renderD128/device"
    path.mkdir(parents=True)
    (path / "vendor").write_text(vendor)
    (path / "device").write_text(pci)
    dev = tmp_path / "dev"
    dev.mkdir()
    (dev / "renderD128").touch()
    info = next(devices(tmp_path, dev))
    assert info["pci"] == pci
    assert info["status"] == expected_status
    assert bool(compatible(tmp_path, dev)) == (expected_status == "target-meteor-lake")


def test_idle_detects_prefix_process(tmp_path):
    prefix = tmp_path / "pfx"
    proc = tmp_path / "proc"
    other = proc / "999999"
    other.mkdir(parents=True)
    (other / "environ").write_bytes(f"FOO=1\0WINEPREFIX={prefix}\0BAR=2\0".encode())
    assert not cli.idle(prefix, False, proc=proc)
    (other / "environ").write_bytes(b"FOO=1\0WINEPREFIX=/other/pfx\0")
    assert cli.idle(prefix, False, proc=proc)
    own = proc / str(os.getpid())
    own.mkdir()
    (own / "environ").write_bytes(f"WINEPREFIX={prefix}\0".encode())
    assert cli.idle(prefix, False, proc=proc)


def test_no_gpu(setup, monkeypatch):
    monkeypatch.setattr(cli, "compatible", lambda: None)
    with pytest.raises(SystemExit):
        cli.main(["run", "--platform", "steam", "--", "true"])
    assert not setup[1].exists()


def test_generic_mango(tmp_path):
    (tmp_path / "signals.csv").touch()
    log = tmp_path / "Game.exe_2026.csv"
    log.touch()
    assert mango_log(tmp_path) == log


def test_evidence(tmp_path):
    pid = tmp_path / "123"
    pid.mkdir()
    (pid / "comm").write_text("Game.exe")
    (pid / "maps").write_text("0123 /private/driver.so")
    (pid / "environ").write_bytes(b"SECRET=hidden\0IGDEXT_XEFG_ASYNC=1\0")
    seen = set()
    observe("Game.exe", Path("/private/driver.so"), tmp_path, seen, tmp_path)
    log = (tmp_path / "pv-inject.log").read_text()
    assert seen == {"123"} and "hidden" not in log and "IGDEXT_XEFG_ASYNC=1" in log


def test_synthetic_inventory(tmp_path):
    key = "0" * 16
    (tmp_path / "kernels").mkdir()
    for ext in ("opt", "spv"):
        (tmp_path / "kernels" / f"{key}.{ext}").write_text("-doubleGRF")
    (tmp_path / "igdext_trace.log").write_text(
        f"[1] callers(CreateComputePipelineState): <libxess.dll\n[1] kernel hash {key} -> placeholder\n"
    )
    for mode in ("all", "current"):
        (tmp_path / f"scan-{mode}flags.txt").write_text(f"kernel {key} info grf=256 ptmb=none\n")
    (tmp_path / "kernel-map.csv").write_text(
        f"order,hash,x,y,name,dispatch_1d\n1,{key},1,1,demo,yes\n"
    )
    (row,) = inventory(tmp_path)
    assert row["scratch_screen"] == "pass" and row["caller"] == "libxess.dll"
