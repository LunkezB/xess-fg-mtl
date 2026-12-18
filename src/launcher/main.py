"""Run a native XeSS-FG game with a private ANV and a temporary extension DLL."""

import argparse
import fcntl
import json
import os
import shutil
import signal
import subprocess
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

from src.adapters.platforms import PLATFORMS, adapt, epic_command
from src.benchmarks import compare
from src.benchmarks.monitor import wait_child
from src.diagnostics.evidence import observe
from src.diagnostics.system import compatible, doctor

from .config import APP, ROOT, config, profile, xdg
from .options import unset_options
from .runtime import manifests, settings, verify
from .session import current, install, require, restore


def parser():
    cli = argparse.ArgumentParser(description=__doc__)
    sub = cli.add_subparsers(dest="action", required=True)
    sub.add_parser("list-profiles")
    build = sub.add_parser("build")
    build.add_argument(
        "--full", action="store_true", help="also build private ANV and download IGC"
    )
    for p in (sub.add_parser("doctor"), build):
        p.add_argument("--platform", choices=PLATFORMS, default="steam")
    analyze = sub.add_parser("analyze")
    analyze.add_argument("runs", type=Path, nargs="+")
    analyze.add_argument("--output-only", action="store_true")
    recover = sub.add_parser("recover")
    recover.add_argument("--prefix", type=Path)
    recover.add_argument("--dry-run", action="store_true")
    for name in ("run", "benchmark"):
        p = sub.add_parser(name)
        p.add_argument("--platform", choices=PLATFORMS, required=True)
        p.add_argument("--prefix", type=Path)
        p.add_argument("--previous", help="required SHA256 when igdext64.dll already exists")
        p.add_argument("--game", default="generic")
        p.add_argument(
            "--mode",
            choices=("on", "off", "hud"),
            default="on",
            help="expected in-game FG mode, hud enables profile workaround",
        )
        p.add_argument("--display", default="direct")
        p.add_argument("--dry-run", action="store_true")
        p.add_argument("--sync-off", action="store_true", help="omit ANV dispatch serialization")
        p.add_argument("--fps-only", action="store_true", help="omit overlay status command")
        p.add_argument("--pace-fps", type=int, help="vkd3d output frame rate limit")
        group = p.add_mutually_exclusive_group()
        group.add_argument("--async-fg", action="store_true", help="try asynchronous Present")
        group.add_argument(
            "--fg-images", type=int, choices=range(3, 9), help="swapchain image count"
        )
        group.add_argument(
            "--fg-latency", type=int, choices=range(2, 17), help="swapchain latency frames"
        )
        group.add_argument("--xell-cap-off", action="store_true", help="disable XeLL cap")
        if name == "benchmark":
            p.add_argument("--scene", required=True)
            group.add_argument(
                "--trace", action="store_true", help="enable private Mesa GPU timestamps"
            )
            p.set_defaults(capture=False)
        else:
            p.add_argument("--capture", action="store_true", help="enable frame capture layer")
            p.set_defaults(scene=None, trace=False)
        p.add_argument("command", nargs=argparse.REMAINDER)
    return cli


def target_for(prefix):
    target = prefix / "drive_c/windows/system32/igdext64.dll"
    require(
        target.parent.resolve() == target.parent and target.parent.is_dir(),
        "Invalid or symlinked prefix",
    )
    return target


@contextmanager
def locked(prefix):
    fd = os.open(prefix, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield fd
    finally:
        os.close(fd)


def journal_for(prefix):
    import hashlib

    return xdg("STATE") / "pending" / (hashlib.sha256(os.fsencode(prefix)).hexdigest() + ".json")


def idle(prefix, epic, proc=Path("/proc")):
    if epic:
        apps = subprocess.check_output(["flatpak", "ps", "--columns=application"], text=True)
        if APP in apps.splitlines():
            return False
    key = os.fsencode(f"WINEPREFIX={prefix}")
    for path in proc.glob("[0-9]*/environ"):
        try:
            if path.parent.name != str(os.getpid()) and key in path.read_bytes().split(b"\0"):
                return False
        except (OSError, ValueError):
            continue
    return True


def recover(args):
    pending = list((xdg("STATE") / "pending").glob("*.json"))
    if args.prefix:
        pending = [journal_for(args.prefix.expanduser())]
    require(len(pending) == 1, "Need exactly one pending transaction, select with --prefix")
    journal = pending[0]
    entry = json.loads(journal.read_text())
    prefix = Path(entry["target"]).parents[3]
    target = target_for(prefix)
    require(journal == journal_for(prefix) and str(target) == entry["target"], "Wrong journal")
    if args.dry_run:
        print("Would restore", target)
        return 0
    with locked(prefix):
        require(idle(prefix, entry["epic"]), "Close game and launcher before recovery")
        restore(target, journal)
    return 0


def launch(args):
    section, base, runs, cache = config(args.platform)
    game = profile(args.game)
    prefix, cmd, extra = adapt(args, section, game)
    runtime = (base / "current").resolve()
    run = runs / uuid.uuid4().hex
    kernels = cache / "kernels"
    env, experiment = settings(args, game, run, runtime, kernels)
    env.update(extra)
    unset = unset_options(env, args.scene is not None)
    epic = args.platform == "epic"
    if epic:
        cmd = epic_command(env, unset, game.get("displays", {}), args.display, section["uri"])
    gpu = compatible()
    if args.dry_run:
        print(
            json.dumps(
                dict(prefix=str(prefix), command=cmd, env=env, unset=unset, gpu=gpu), indent=2
            )
        )
        return 0
    require(args.action != "benchmark" or args.scene.strip(), "Specify a scene")
    require(gpu, "Need accessible Intel 8086:7d55 render node")
    require(shutil.which(cmd[0]), "Missing launcher executable")
    if epic:
        require(shutil.which("flatpak"), "Missing Flatpak")
    if args.display != "direct":
        require(
            shutil.which("Xwayland") and (os.getenv("DISPLAY") or os.getenv("WAYLAND_DISPLAY")),
            "Need Xwayland and desktop",
        )
    target = target_for(prefix)
    old = args.previous or section.get("previous")
    new = verify(runtime)
    journal = journal_for(prefix)
    journal.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with locked(prefix) as lock:
        require(not journal.exists(), "Pending rollback, run recover")
        require(current(target) == old, "Unexpected DLL, verify original and specify --previous")
        require(idle(prefix, epic), "Close game and launcher first")
        run.mkdir(parents=True, mode=0o700)
        kernels.mkdir(parents=True, exist_ok=True)
        manifests(run, runtime)
        if args.capture:
            (run / "frames").mkdir()
        if not args.fps_only:
            (run / "current.txt").write_text("NO DATA\n")
        meta = dict(
            game=args.game,
            platform=args.platform,
            mode=args.mode,
            scene=args.scene,
            sync=not args.sync_off,
            steam=args.platform.startswith("steam"),
            candidate=new,
            gpu=gpu,
            metrics=str(run) if args.scene else "",
            fps_only=args.fps_only,
            display=args.display,
            pace_fps=args.pace_fps,
            experiment=experiment,
        )
        print(
            "Session", run, "Set in-game FG", "OFF" if args.mode == "off" else "ON (2x)", flush=True
        )
        if args.scene:
            print(
                "After warm-up press Left Shift+F2 once, then play for at least 65 seconds.",
                flush=True,
            )
        interrupted = []
        seen = set()
        child_env = {k: v for k, v in os.environ.items() if k not in unset and k not in env}
        if not epic:
            child_env.update(env)
        executable = game.get("executable") or next(
            (Path(arg.replace(chr(92), "/")).name for arg in cmd if arg.lower().endswith(".exe")),
            None,
        )

        def observe_game():
            observe(executable, runtime / "libvulkan_intel.so", run, seen)

        started = time.monotonic()
        handlers = {
            s: signal.signal(s, lambda signum, frame: interrupted.append(signum))
            for s in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
        }
        try:
            install(target, runtime / "igdext64.dll", old, new, journal, run, epic)
            if interrupted:
                return 128 + interrupted[0]
            with subprocess.Popen(
                cmd, env=child_env, start_new_session=True, pass_fds=(lock,)
            ) as child:
                meta["exit"] = wait_child(
                    child,
                    run,
                    run / "power.jsonl" if args.scene else None,
                    gpu,
                    args.fps_only,
                    observe_game,
                )
        finally:
            try:
                while not idle(prefix, epic):
                    observe_game()
                    time.sleep(1)
                if journal.exists():
                    restore(target, journal)
                meta.update(
                    seconds=time.monotonic() - started,
                    signals=interrupted,
                    driver_confirmed=bool(seen),
                )
                (run / "session.json").write_text(json.dumps(meta, indent=2))
            finally:
                for sig, handler in handlers.items():
                    signal.signal(sig, handler)
        if not seen:
            print("Private driver unconfirmed. Exclude from validated comparisons.")
        return 128 + interrupted[0] if interrupted else meta["exit"]


def main(argv=None):
    cli = parser()
    args = cli.parse_args(argv)
    try:
        if args.action == "list-profiles":
            for path in sorted((ROOT / "profiles").glob("*.toml")):
                print(path.stem, profile(path.stem)["name"])
        elif args.action == "recover":
            return recover(args)
        elif args.action == "analyze":
            report = (
                [compare.output_only(p) for p in args.runs]
                if args.output_only
                else compare.compare(args.runs)
            )
            print(json.dumps(report, indent=2))
        elif args.action == "doctor":
            print(json.dumps(doctor(config(args.platform)[1]), indent=2))
        elif args.action == "build":
            return subprocess.call(
                [
                    "bash",
                    ROOT / "scripts/build.sh",
                    config(args.platform)[1],
                    "full" if args.full else "tools",
                ]
            )
        else:
            return launch(args)
    except (OSError, RuntimeError, ValueError, KeyError, subprocess.CalledProcessError) as error:
        cli.error(str(error))
    return 0
