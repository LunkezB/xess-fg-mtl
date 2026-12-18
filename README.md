# XeSS-FG MTL

[Русский](README.ru.md) · [Installation](docs/installation.md) · [Compatibility](docs/compatibility.md) · [Recovery](docs/troubleshooting.md)

Experimental Linux toolkit for **games that already ship Intel XeSS and XeSS Frame Generation**. The first target is Intel Meteor Lake Xe-LPG (8086:7d55), which lacks XMX units. The game must use DirectX 12 through compatible vkd3d-proton. This project cannot add FG to another game.

Based on [HHHHanasak1/xess-xmx-linux](https://github.com/HHHHanasak1/xess-xmx-linux/tree/8ef5dadf80f13290278ad57053abf075df75abcc). Our changes preserve IGC compiler options, port the shim to MinGW, isolate game profiles, and add reversible DLL deployment, frame diagnostics and matched benchmark analysis. See [architecture](docs/architecture.md) and [research](docs/research.md).

**Pre-release development, targeting v0.1.0-alpha.** Previous DS2 results came from a separate research setup. Every adapter here needs hardware validation. No performance gain is claimed. Avoid anti-cheat and online games. Back up saves and use an isolated prefix.

## First checks

From the checkout on Linux with Python 3.11 or newer, create a shell shorthand that also works on checkouts without executable permissions.

```bash
xess-mtl() { python3 "$XESS_ROOT/xess-mtl" "$@"; }
export XESS_ROOT="$PWD"
xess-mtl doctor
xess-mtl list-profiles
xess-mtl build
xess-mtl run --platform umu --prefix /path/to/prefix --dry-run -- /path/to/game.exe
```

The tools build compiles the release shim and Vulkan capture layer. Use `xess-mtl build --full` before playing. For Epic use `--platform epic` on both build and launch. Read [platform setup](docs/installation.md) first. Live commands temporarily replace or add a DLL. Close the game and its launcher to finish rollback. After interruption close all prefix clients and use `xess-mtl recover --dry-run` then `xess-mtl recover`.

- [Benchmark protocol and experimental controls](docs/benchmarks.md)
- [Reporting a problem without sharing personal data](docs/troubleshooting.md)
- [Adding profiles and running checks](CONTRIBUTING.md)
- [MIT license](LICENSE) and [third-party notices](THIRD_PARTY.md)
