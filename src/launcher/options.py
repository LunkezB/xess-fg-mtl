import re

from .session import require

CLEAR = """IGDEXT_OPTIONS2 IGDEXT_TRACE IGDEXT_XELL_LOG IGDEXT_XEFG_LOG IGDEXT_IGNORE_FAILED IGDEXT_XELL_PROBE
IGDEXT_OPTIONS2_FG IGDEXT_XEFG_DISABLE_UI_COMPOSITION IGDEXT_METRICS_DIR IGDEXT_STATUS_DIR XESS_LOG XESS_FG
IGDEXT_XELL_CAP IGDEXT_XELL_CHECK IGDEXT_XELL_POLLS IGDEXT_XELL_FIXCAP IGDEXT_XELL_KEEPCAP
IGDEXT_XEFG_ASYNC IGDEXT_XEFG_LATENCY_FRAMES IGDEXT_XEFG_SWAPCHAIN_IMAGES
ANV_CM_SYNC ANV_CM_DEBUG ANV_CM_TRACE ANV_CM_CAPTURE ANV_CM_GCAP ANV_CM_CAP_DIR ANV_CM_SPV_DIR
ANV_CM_PC ANV_CM_ONLY ANV_CM_SKIP ANV_CM_VIEW ANV_CM_PREEMPT ANV_CM_MAXGROUPS
CM_LOG XMX_FGCAP XMX_FGCAP_TRIGGER_FILE XMX_FGCAP_LOG XMX_FGCAP_DIR XMX_FGCAP_DISABLE
MANGOHUD MANGOHUD_CONFIG MANGOHUD_CONFIGFILE DISABLE_MANGOHUD""".split()


def overlay(metrics, status, fps_only):
    env = {}
    folder = metrics or status
    config = "legacy_layout=0,fps,frametime,gpu_stats,permit_upload=0"
    if folder:
        # MangoHud parses commas and runs exec through a shell. Only use the
        # private generated path, never a scene label or user-supplied command.
        require(re.fullmatch(r"/[a-zA-Z0-9_./-]+", str(folder)), "Unsafe MangoHud directory")
        key = "IGDEXT_METRICS_DIR" if metrics else "IGDEXT_STATUS_DIR"
        env[key] = "Z:" + str(folder).replace("/", "\\")
        if not fps_only:
            config += f",custom_text=XeFG,exec=cat {folder}/current.txt"
    if metrics:
        config += (
            f",log_interval=0,log_duration=60,toggle_logging=Shift_L+F2,output_folder={metrics}"
        )
    env.update(MANGOHUD="1", MANGOHUD_CONFIG=config)

    return env


def experiment_options(args, status):
    if args.trace:
        require(args.scene, "Diagnostic requires benchmark")
        return dict(
            MESA_GPU_TRACES="print_csv",
            INTEL_GPU_TRACEPOINT="compute,compute_indirect",
            MESA_GPU_TRACEFILE=str(status / "gpu-%i.csv"),
        )
    if args.async_fg:
        return {"IGDEXT_XEFG_ASYNC": "1"}
    if args.fg_images:
        return {"IGDEXT_XEFG_SWAPCHAIN_IMAGES": str(args.fg_images)}
    if args.fg_latency:
        return {"IGDEXT_XEFG_LATENCY_FRAMES": str(args.fg_latency)}
    if args.xell_cap_off:
        return {"IGDEXT_XELL_CAP": "off"}
    return {}


def unset_options(env, benchmark):
    clear = set(CLEAR) | {
        "CM_DEVICE",
        "CM_REVISION",
        "CM_MAX_GRF",
        "CM_BINDLESS",
        "CM_OUT_DIR",
        "CM_NO_LOAD_PAYLOAD",
        "VK_ICD_FILENAMES",
    }
    if benchmark:
        clear.update(("MESA_GPU_TRACES", "MESA_GPU_TRACEFILE", "INTEL_GPU_TRACEPOINT"))
        clear.add("VKD3D_FRAME_RATE")
    # FgLatency.h gives existing vkd3d settings priority over the shim.
    if benchmark or "IGDEXT_XEFG_SWAPCHAIN_IMAGES" in env:
        clear.add("VKD3D_SWAPCHAIN_IMAGES")
    if benchmark or "IGDEXT_XEFG_LATENCY_FRAMES" in env:
        clear.add("VKD3D_SWAPCHAIN_LATENCY_FRAMES")
    return sorted(clear - env.keys())
