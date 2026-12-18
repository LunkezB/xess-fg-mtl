# Installation and removal

Use a disposable 64-bit prefix, x86-64 Linux, Python ≥3.11, Git, Bash, GNU coreutils, tar, patch, GCC/G++, x86_64-w64-mingw32-g++ (MinGW-w64 ≥12 headers with DirectX 12 raytracing definitions, as shipped on Fedora), CMake and Ninja. Run from the checkout. For a persistent command, create a local wrapper containing `exec python3 /absolute/path/to/xess-mtl/xess-mtl "$@"` in your PATH. Examples below also work with the README shell function.

```bash
xess-mtl doctor
xess-mtl build
xess-mtl build --full
```

The first build fetches pinned source revisions. Archives under `$XDG_CACHE_HOME/xess-mtl/sources` can be reused offline. The full build also needs curl, ar, xz, zstd, Meson, pkg-config, Mesa 26.3.1 build dependencies including libdrm, X11/XCB and Wayland development files, LLVM/Clang, libclc, SPIRV-Tools, SPIRV-LLVM-Translator, glslang, Mako, PyYAML and packaging. It compiles ANV locally and unpacks checked IGC and ocloc packages. There is no system install step. A successful build switches the selected root's current link, including a tools-only build. Run the full build last.

The wrapper needs a preconfigured DX12 runner with vkd3d-proton and the game's own XeSS libraries. Install MangoHud in that runtime for measurements. Always start with `--dry-run` before the command separator. Existing regular DLLs require the SHA-256 of a known original via `--previous HASH`. Reject unexpected files and symlinks. Never approve a hash solely because the launcher found it. Keep XDG variables and the prefix path stable through recovery.

## Steam

Set launch options on a native Steam Proton game after creating its prefix.

```text
python3 /path/to/xess-mtl/xess-mtl run --platform steam --dry-run -- %command%
```

Steam supplies STEAM_COMPAT_DATA_PATH. The wrapper selects its pfx directory and preserves the argument list. For Steam Flatpak use `steam-flatpak` for the build and launcher. The checkout, executable, runtime and prefix must be reachable at identical paths inside the sandbox. Flatpak and pressure-vessel can filter driver variables. Check actual process evidence. No global sandbox permissions are changed.

## Epic Games Flatpak with UMU-Proton

Build with `xess-mtl build --full --platform epic`. Close Epic including the tray. In `$XDG_CONFIG_HOME/xess-mtl/config.toml` supply your own launch URI and the actual Wine prefix for the matching game. Never commit this file.

```toml
[epic]
game = "death-stranding-2"
prefix = "/absolute/path/to/pfx"
uri = "com.epicgames.launcher://apps/REPLACE_WITH_GAME_URI?action=launch&silent=true"
# previous = "verified SHA256 of existing original DLL"
# root = "/absolute/path/visible/inside/and/outside/the/sandbox"
```

```bash
xess-mtl run --platform epic --game death-stranding-2 --dry-run
```

The default root is the app's private data directory under `~/.var/app`, in a subdirectory named xess-mtl. Both Flatpak adapters keep runs and cache under their root. Optional Gamescope modes require Gamescope, Xwayland and a desktop session. Close the tray app after play. Some nested runtimes regenerate ICD manifests. This version only requests the private driver via environment and checks process maps. It never rewrites pressure-vessel trees. A missing driver confirmation invalidates the run.

## Standalone games

```bash
xess-mtl run --platform umu --prefix /absolute/pfx --dry-run -- /games/Game.exe
xess-mtl run --platform wine --prefix /absolute/pfx --dry-run -- /games/Game.exe
```

For Heroic or Lutris, configure `python3 /path/to/xess-mtl/xess-mtl run --platform wrapper --prefix /absolute/pfx --` as a command prefix. The supplied runner must use that prefix, stay in the foreground and wait for the game. Never use a launcher that detaches. Confirm no other tools manage igdext64.dll.

## Uninstall

Close clients and resolve pending recovery first. Remove launch options and wrappers. Inspect and remove only project-owned directories named xess-mtl under XDG data, cache, state and config, plus any selected Flatpak roots and checkout. Defaults are ~/.local/share, ~/.cache, ~/.local/state and ~/.config. Archive personal results separately. Never delete a prefix or shared directory during uninstall.
