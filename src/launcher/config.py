import os
import re
import tomllib
from pathlib import Path

from .session import require

ROOT = Path(__file__).resolve().parents[2]
APP = "com.epicgames.launcher"


def xdg(kind):
    path = Path(
        os.getenv(f"XDG_{kind}_HOME")
        or Path.home()
        / {"DATA": ".local/share", "STATE": ".local/state", "CACHE": ".cache", "CONFIG": ".config"}[
            kind
        ]
    )
    require(path.is_absolute(), "XDG paths must be absolute")
    return path / "xess-mtl"


def profile(name):
    require(re.fullmatch("[a-z0-9-]+", name), "Invalid game name")
    with (ROOT / "profiles" / (name + ".toml")).open("rb") as file:
        data = tomllib.load(file)
    require(
        set(data)
        <= {"name", "executable", "options2", "disable_extensions", "hud_override", "displays"}
        and isinstance(data.get("name"), str),
        "Invalid profile",
    )
    require(data.get("options2", "0,0,0") == "0,0,0", "Unsupported OPTIONS2 value")
    return data


def config(platform):
    path = xdg("CONFIG") / "config.toml"
    data = tomllib.loads(path.read_text()) if path.exists() else {}
    flat = platform in ("epic", "steam-flatpak")
    app = APP if platform == "epic" else "com.valvesoftware.Steam"
    default = Path.home() / ".var/app" / app / "data/xess-mtl" if flat else xdg("DATA")
    section = data.get(platform, {})
    base = Path(section.get("root", default)).expanduser()
    require(base.is_absolute(), "Use absolute runtime paths")
    return (
        section,
        base,
        base / "runs" if flat else xdg("STATE") / "runs",
        base / "cache" if flat else xdg("CACHE"),
    )
