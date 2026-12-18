"""Platform-specific argument vectors. Never evaluate game arguments in a shell."""

import os
from pathlib import Path

from src.launcher.config import APP
from src.launcher.session import require

PLATFORMS = ("steam", "steam-flatpak", "epic", "umu", "wine", "wrapper")


def adapt(args, section, game):
    cmd = list(args.command)
    if cmd[:1] == ["--"]:
        cmd.pop(0)
    prefix = args.prefix or section.get("prefix")
    executable = game.get("executable")
    extra = {}
    if args.platform == "epic":
        uri = section.get("uri", "")
        require(not cmd and uri.startswith(APP + "://apps/"), "Configure epic.uri and omit command")
        require(section.get("game") == args.game, "Set epic.game to match the requested profile")
        require(not args.prefix, "Use epic.prefix in config.toml")
        cmd = ["flatpak", "run"]
    else:
        require(cmd, "Pass a command after --")
        if executable:
            require(
                any(Path(x.replace(chr(92), "/")).name.lower() == executable.lower() for x in cmd),
                f"Expected {executable}",
            )
        if args.platform.startswith("steam"):
            compat = os.getenv("STEAM_COMPAT_DATA_PATH")
            require(compat, "Steam must supply STEAM_COMPAT_DATA_PATH")
            expected = Path(compat) / "pfx"
            require(not prefix or Path(prefix).expanduser() == expected, "Steam prefix mismatch")
            prefix = expected
        else:
            prefix = prefix or os.getenv("WINEPREFIX")
            if args.platform in ("umu", "wine"):
                require(cmd[0].lower().endswith(".exe"), "Expected game.exe")
                cmd.insert(0, "umu-run" if args.platform == "umu" else "wine")
    require(prefix, "Specify a prefix")
    prefix = Path(prefix).expanduser()
    require(
        prefix.is_absolute() and prefix.resolve() == prefix, "Expected absolute, non-symlink prefix"
    )
    if args.platform in ("umu", "wine", "wrapper"):
        extra["WINEPREFIX"] = str(prefix)
    return prefix, cmd, extra


def epic_command(env, unset, displays, display, uri):
    cmd = ["flatpak", "run"]
    if display != "direct":
        require(display in displays and "native" in displays, "Unsupported display")
        w, h = displays[display]
        native_w, native_h = displays["native"]
        cmd = [
            "gamescope",
            "-f",
            "-w",
            str(w),
            "-h",
            str(h),
            "-W",
            str(native_w),
            "-H",
            str(native_h),
            "-F",
            "linear",
            "--",
            *cmd,
            "--nosocket=wayland",
            "--unset-env=WAYLAND_DISPLAY",
        ]
    return [
        *cmd,
        *("--unset-env=" + key for key in unset),
        *(f"--env={k}={v}" for k, v in env.items()),
        APP,
        uri,
    ]
