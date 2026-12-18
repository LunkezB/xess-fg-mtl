# Attribution and dependencies

Original launcher, diagnostics, capture layer, tests, documentation and changes are offered under [MIT](LICENSE). The patches modify existing work. Retain both [HHHHanasak1's MIT notice](upstream-LICENSE) and [Intel's MIT notice](Intel-LICENSE).

- [xess-xmx-linux](https://github.com/HHHHanasak1/xess-xmx-linux/tree/8ef5dadf80f13290278ad57053abf075df75abcc) by HHHHanasak1 supplies shim and compiler helper patch context, CMK2 layout, build recipes and dependency pins. See its [component notices](https://github.com/HHHHanasak1/xess-xmx-linux/blob/8ef5dadf80f13290278ad57053abf075df75abcc/THIRD_PARTY.md). The shim derives from GameTechDev/dxvk-igdext (Intel MIT), includes Intel extension headers (MIT) and uses DXVK interfaces under zlib/libpng terms retained in the fetched shim tree.
- Vulkan-Headers at 69adb3b9f65bd88e3b1794dc04dd3a9de660f13b (Khronos, Apache-2.0 or MIT) are build inputs.
- Mesa 26.3.1 and upstream ANV patches use Mesa's license terms, principally MIT with per-file exceptions. Consult the fetched source licenses. Intel Graphics Compiler 2.10.10 and compute-runtime ocloc 25.18.33578.6 use MIT terms with their own notices.
- Python, pytest, Pillow, optional NumPy, Mesa build dependencies, MinGW, Wine, Proton, vkd3d-proton, Gamescope, MangoHud and iga64 remain separate tools. No third-party binaries are distributed.
- Intel XeSS SDK runtimes and game kernels remain subject to their own terms. Obtain them through the game. This repository contains no SDK runtimes, extracted kernels, game DLLs or captures.

Before redistributing any local builds, review all notices in the corresponding upstream sources and packages.
