# Runtime path

The game calls D3D12 and Intel extensions. vkd3d-proton translates D3D12 to Vulkan. The patched igdext64.dll shim identifies the game's native XeSS kernels and hands placeholder pipelines to private Mesa ANV. The patched driver uses the compiler helper, IGC and ocloc to turn SPIR-V plus options into GPU code. CMK2 stores machine code and metadata including register and surface layout. Cached results belong to the user.

The launcher resolves paths once per session, checks runtime SHA-256 values, locks the prefix directory, verifies the original DLL or its absence, backs it up and writes a journal before atomic replacement. The foreground child inherits the lock. The launcher waits for the child and observable prefix clients, checks the installed hash and restores the original or removes a temporary addition. Unexpected bytes stop restoration. The lock coordinates cooperating wrappers only. Do not mix other deployers or allow a launcher to detach.

VK_DRIVER_FILES selects a per-run ICD. Capture requests additionally select the explicit VK_LAYER_XESS_FGCAP layer. Manifests use the resolved build location. A process observer checks the configured executable, private library mapping and selected options. Process visibility can be restricted by containers. The observer never modifies the runtime. Maps and request counts alone cannot establish successful display.

## Switch audit

| Control | Consumer and scope |
| --- | --- |
| Full flags | Patched tools/cm-compile.sh forwards options to ocloc. Explicit 128 GRF mode still filters incompatible requests |
| MinGW | Shim CMake toolchain and patch 0001, release build with debug disabled |
| --async-fg | IGDEXT_XEFG_ASYNC in XellHook.cpp and XefgAnswers.cpp, experimental Present thread |
| --sync-off | Omits ANV_CM_SYNC. ANV checks presence, so setting zero would still enable barriers |
| --mode hud | Profile-gated IGDEXT_XEFG_DISABLE_UI_COMPOSITION in XefgHook.cpp. Inspect UI ghosting |
| --fg-images / --fg-latency | IGDEXT_XEFG_SWAPCHAIN_IMAGES / IGDEXT_XEFG_LATENCY_FRAMES in FgLatency.h. Remove competing VKD3D_SWAPCHAIN_* values |
| --xell-cap-off | IGDEXT_XELL_CAP=off in XellHook.cpp. Changes automatic pacing |
| --pace-fps | VKD3D_FRAME_RATE in supporting vkd3d-proton builds. Verify effective intervals |
| --fps-only | Removes MangoHud exec status line. Terminal status remains |
| --trace | Mesa u_trace compute timestamps in benchmark mode |
| --capture | Local Vulkan blit-source capture. Diagnostic only |

Each experiment is disabled by omitting its option. The generic profile supplies no OPTIONS2, extension or HUD override. DS2 uses the narrow release OPTIONS2 branch and its own display modes. The legacy deployment path is excluded.
