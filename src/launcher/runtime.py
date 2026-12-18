import json
import os

from .options import experiment_options, overlay
from .session import digest, require


def verify(runtime):
    expected = {
        name: sha
        for sha, name in (line.split() for line in (runtime / "checksums").read_text().splitlines())
    }
    for name in (
        "igdext64.dll",
        "libvulkan_intel.so",
        "libVkLayer_xess_fgcap.so",
        "tools/cm-compile.sh",
        "tools/cmk_pack.py",
    ):
        require(
            name in expected and digest(runtime / name) == expected[name],
            f"Missing or damaged {name}, run build --full",
        )
    require(
        any(os.access(f, os.X_OK) for f in (runtime / "igc/neo/bin").glob("ocloc*"))
        and any((runtime / "igc/igc/local/lib").glob("libigc.so*")),
        "Missing IGC or ocloc",
    )
    return expected["igdext64.dll"]


def manifests(run, runtime):
    icd = {
        "file_format_version": "1.0.0",
        "ICD": {"api_version": "1.4.0", "library_path": str(runtime / "libvulkan_intel.so")},
    }
    layer = {
        "file_format_version": "1.2.0",
        "layer": {
            "type": "GLOBAL",
            "name": "VK_LAYER_XESS_FGCAP",
            "api_version": "1.4.0",
            "implementation_version": "1",
            "description": "XeSS-FG blit-source capture",
            "library_path": str(runtime / "libVkLayer_xess_fgcap.so"),
            "functions": {
                "vkGetInstanceProcAddr": "fgcap_GetInstanceProcAddr",
                "vkGetDeviceProcAddr": "fgcap_GetDeviceProcAddr",
            },
        },
    }
    (run / "icd.json").write_text(json.dumps(icd))
    (run / "layers").mkdir()
    (run / "layers/fgcap.json").write_text(json.dumps(layer))


def settings(args, game, run, runtime, kernels):
    require(args.display == "direct" or args.platform == "epic", "Nested displays require Epic")
    require(args.mode != "hud" or game.get("hud_override") is True, "HUD override unsupported")
    require(args.pace_fps is None or args.pace_fps > 0, "FPS must be positive")
    experiment = experiment_options(args, run)
    if experiment:
        require(
            args.mode == "on" and not args.sync_off and not args.pace_fps,
            "Use stock HUD, sync and no cap for isolated experiments",
        )
    env = dict(
        VK_DRIVER_FILES=str(run / "icd.json"),
        ANV_CM_HELPER=str(runtime / "tools/cm-compile.sh"),
        ANV_CM_KERNEL_DIR=str(kernels),
        XMX_IGC_DIR=str(runtime / "igc"),
        CM_PCI_ID="0x7d55",
        CM_LOG=str(run / "compile.log"),
        WINEDLLOVERRIDES="igdext64=n,b;" + os.getenv("WINEDLLOVERRIDES", ""),
    )
    if "options2" in game:
        env["IGDEXT_OPTIONS2"] = game["options2"]
    if "disable_extensions" in game:
        env["VKD3D_DISABLE_EXTENSIONS"] = game["disable_extensions"]
    if args.mode == "hud":
        env["IGDEXT_XEFG_DISABLE_UI_COMPOSITION"] = "1"
    if not args.sync_off:
        env["ANV_CM_SYNC"] = "1"
    if args.pace_fps:
        env["VKD3D_FRAME_RATE"] = str(args.pace_fps)
    if args.capture:
        require(
            not args.scene and not experiment, "Keep capture separate from benchmarks and tuning"
        )
        env.update(
            XMX_FGCAP="1",
            XMX_FGCAP_DIR=str(run / "frames"),
            XMX_FGCAP_LOG=str(run / "fgcap.log"),
            VK_ADD_LAYER_PATH=str(run / "layers"),
            VK_INSTANCE_LAYERS="VK_LAYER_XESS_FGCAP",
        )
    env.update(overlay(run if args.scene else None, run, args.fps_only))
    env.update(experiment)
    return env, experiment
