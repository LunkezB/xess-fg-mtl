import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from src.benchmarks import compare
from src.benchmarks import monitor as play
from src.launcher.session import digest, install, restore


class Fixture(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.target = self.root / "installed"
        self.target.write_bytes(b"old")
        self.dll = self.root / "release"
        self.dll.write_bytes(b"new")
        self.journal = self.root / "journal"
        self.old = digest(self.target)
        self.new = digest(self.dll)

    def deploy(self, old):
        install(self.target, self.dll, old, self.new, self.journal, self.root)
        self.assertEqual(digest(self.target), self.new)

    def test_backup_and_recover(self):
        self.deploy(self.old)
        restore(self.target, self.journal)
        self.assertEqual(digest(self.target), self.old)
        self.assertFalse(self.journal.exists())

    def test_uninstall(self):
        self.target.unlink()
        self.deploy(None)
        restore(self.target, self.journal)
        self.assertFalse(self.target.exists())

    def test_refuse_drift(self):
        with self.assertRaises(RuntimeError):
            self.deploy(self.new)
        self.deploy(self.old)
        self.target.write_bytes(b"changed")
        with self.assertRaises(RuntimeError):
            restore(self.target, self.journal)
        self.assertEqual(self.target.read_bytes(), b"changed")
        self.assertTrue(self.journal.exists())

    def test_backup_corruption(self):
        self.deploy(self.old)
        (self.root / "previous.dll").write_bytes(b"corrupt")
        with self.assertRaises(RuntimeError):
            restore(self.target, self.journal)
        self.assertEqual(digest(self.target), self.new)

    def test_symlink(self):
        self.target.unlink()
        self.target.symlink_to(self.dll)
        with self.assertRaises(RuntimeError):
            self.deploy(None)

    def test_status(self):
        self.assertEqual(play.read_status(self.root), "NO DATA")
        path = self.root / "signals.csv"
        for state, signals, expected in [
            (0, 0, "OFF"),
            (1, 0, "REQUEST"),
            (1, 30, "SIGNAL"),
            (-1, 0, "UNKNOWN"),
            (0, 1, "UNKNOWN"),
        ]:
            path.write_text(f"1000,30,{state},{signals},0\npartial")
            self.assertEqual(play.read_status(self.root), f"{expected} | XeLL 30/s")
        os.utime(path, (0, 0))
        self.assertEqual(play.read_status(self.root), "NO DATA")
        for line in ["garbage", "5000,50,1,20,1", "0,0,1,1,1"]:
            path.write_text(line + "\n")
            self.assertEqual(play.read_status(self.root), "NO DATA")

    def test_overlay_refresh(self):
        child = Mock()
        child.wait.side_effect = [subprocess.TimeoutExpired("fixture", 1), 7]
        (self.root / "signals.csv").write_text("1000,36,1,34,0\n")
        self.assertEqual(play.wait_child(child, self.root), 7)
        self.assertEqual((self.root / "current.txt").read_text(), "SIGNAL | XeLL 36/s\n")
        self.assertFalse((self.root / "power.jsonl").exists())

    def test_terminal_only_skips_overlay_writes(self):
        child = Mock()
        child.wait.side_effect = [subprocess.TimeoutExpired("fixture", 1), 0]
        with patch("builtins.print") as output:
            self.assertEqual(play.wait_child(child, self.root, fps_only=True), 0)
            output.assert_called_once_with("XeFG", "NO DATA", flush=True)
        self.assertFalse((self.root / "current.txt").exists())

    def test_thermal_cache_revalidates_zone(self):
        zone = self.root / "thermal/thermal_zone0"
        zone.mkdir(parents=True)
        (zone / "type").write_text("TCPU")
        (zone / "temp").write_text("55000")
        sensors = {}
        self.assertEqual(play.power_sample("gpu", self.root, sensors)["cpu_millic"], "55000")
        with patch.object(Path, "glob", side_effect=AssertionError("repeated enumeration")):
            (zone / "temp").write_text("58000")
            self.assertEqual(play.power_sample("gpu", self.root, sensors)["cpu_millic"], "58000")
        (zone / "type").write_text("other")
        self.assertIsNone(play.power_sample("gpu", self.root, sensors)["cpu_millic"])

    def test_power_sample(self):
        sysfs = self.root / "class"
        for key, value in (
            ("power_supply/ADP1/online", "0"),
            ("power_supply/BAT0/capacity", "19"),
            ("power_supply/BAT0/status", "Discharging"),
            ("drm/renderD129/device/tile0/gt0/freq0/throttle/reasons", "pl1"),
        ):
            path = sysfs / key
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(value + "\n")
        sample = play.power_sample("renderD129", sysfs)
        self.assertEqual(sample["ac_online"], "0")
        self.assertEqual(sample["battery_pct"], "19")
        self.assertEqual(sample["battery_status"], "Discharging")
        self.assertEqual(sample["gpu_throttle"], "pl1")
        self.assertIsNone(play.power_sample("renderD128", sysfs)["gpu_throttle"])
        self.assertGreater(sample["unix_ns"], 0)

    def test_bench_power_logging_is_optional(self):
        log = self.root / "power.jsonl"
        for target in (log, self.root / "missing" / log.name):
            child = Mock()
            child.wait.side_effect = [subprocess.TimeoutExpired("fixture", 1), 9]
            with patch.object(play, "power_sample", return_value={"ac_online": "1"}):
                self.assertEqual(play.wait_child(child, self.root, target, "renderD128"), 9)
        self.assertEqual(json.loads(log.read_text()), {"ac_online": "1"})
        self.assertEqual((self.root / "current.txt").read_text(), "NO DATA\n")

    def test_status_extent(self):
        (self.root / "signals.csv").write_text("1000,25,1,25,1,1920,1080,123\n")
        self.assertEqual(play.read_status(self.root), "SIGNAL | XeLL 25/s 1920x1080")

    def record(
        self, mode, scene="hill", sync=True, step=20, display=None, size="3072,1728", pace=None
    ):
        run = self.root / f"{mode}-{sync}-{display}-{pace}"
        run.mkdir()
        meta = dict(
            mode=mode,
            scene=scene,
            sync=sync,
            metrics=str(run),
            steam=False,
            driver_confirmed=True,
            signals=[],
            exit=0,
            seconds=100,
            candidate=self.new,
            gpu="renderD128",
        )
        if pace is not None:
            meta["pace_fps"] = pace
            (run / "pv-inject.log").write_text(
                f"PLAY_OPTIONS pid=24 sync={int(sync)} pace={pace}\n"
                "PROCESS_EVIDENCE pid=24 OUR_DRIVER_LOADED (override path)\n"
            )
        if display:
            meta["display"] = display
            with (run / "signals.csv").open("w") as out:
                for sec in range(99, 163):
                    out.write(f"1000,25,1,25,1,{size},{116444736000000000 + sec * 10000000}\n")
        (run / "session.json").write_text(json.dumps(meta))
        video = run / "Crosshair.exe_2026.csv"
        with video.open("w") as out:
            out.write("os,cpu\nlinux,intel\nfps,frametime,gpu_load,elapsed\n")
            for ms in range(0, 60001, step):
                out.write(f"50,20,90,{ms * 1000000}\n")
        os.utime(video, (160, 160))
        with (run / "render-1.csv").open("w") as out:
            for i, ms in enumerate(range(99000, 161000, 20 if mode == "off" else 40)):
                out.write(
                    f"{116444736000000000 + ms * 10000},{i},{int(mode != 'off')},{int(mode == 'on')}\n"
                )
        return run

    def test_async_pair(self):
        control = self.record("on")
        meta = json.loads((control / "session.json").read_text())
        meta.update(pace_fps=None, experiment={})
        (control / "session.json").write_text(json.dumps(meta))
        (control / "pv-inject.log").write_text(
            "PLAY_OPTIONS pid=24 sync=1 pace=unset\n" "PROCESS_EVIDENCE pid=24 OUR_DRIVER_LOADED\n"
        )
        trial = self.record("on", step=21, pace=60)
        meta = json.loads((trial / "session.json").read_text())
        meta.update(pace_fps=None, experiment={"IGDEXT_XEFG_ASYNC": "1"})
        (trial / "session.json").write_text(json.dumps(meta))
        log = trial / "pv-inject.log"
        with self.assertRaisesRegex(RuntimeError, "FG process options"):
            log.write_text(log.read_text().replace("pace=60", "pace=unset"))
            compare.compare([control, trial])
        log.write_text(
            "2026-12-18 00:00:00 "
            + log.read_text().replace("pace=unset", "pace=unset IGDEXT_XEFG_ASYNC=1")
        )
        result = compare.compare([trial, control])
        self.assertEqual(result["experiment"], "IGDEXT_XEFG_ASYNC")

    def test_repeat_hud(self):
        rows = [compare.measure(self.record(mode, pace=60)) for mode in ("on", "hud")]
        for _, stats in rows:
            stats["telemetry"] = {"ac_confirmed": True}
        result = compare.repeated(rows * 3)
        self.assertEqual(result["median_change_percent"]["render_fps"], 0)
        self.assertFalse(result["all_render_gains_at_least_3pct"])
        rows[0][1]["telemetry"]["ac_confirmed"] = False
        with self.assertRaisesRegex(RuntimeError, "AC telemetry"):
            compare.repeated(rows * 3)

    def test_power_window(self):
        path = self.root / "power.jsonl"
        path.write_text(
            "\n".join(
                json.dumps(dict(unix_ns=i * 10**9, gpu_mhz=str(i), ac_online=str(int(i > 0))))
                for i in range(61)
            )
        )
        sample = compare.telemetry(path, 10**9, 60 * 10**9)
        self.assertTrue(sample["ac_confirmed"])
        self.assertEqual(sample["gpu_mhz"]["mean"], 30.5)
        self.assertFalse(compare.telemetry(path, 0, 60 * 10**9)["ac_confirmed"])
        lines = path.read_text().splitlines()
        path.write_text("\n".join(lines[:20] + lines[24:]))
        self.assertFalse(compare.telemetry(path, 10**9, 60 * 10**9)["ac_confirmed"])

    def test_gpu_timing(self):
        from src.benchmarks import gpu_times

        lines = [
            "frame,batch,time_ns,event,",
            "1,2,100,intel_begin_compute,",
            "1,2,500100,intel_end_compute,",
        ]
        self.assertEqual(gpu_times.summarize(lines)["compute"]["median_ms"], 0.5)
        with self.assertRaises(ValueError):
            gpu_times.summarize(lines[:-1])

    def test_resource_access(self):
        from src.diagnostics import kernels

        decoded = kernels.resource_access(
            """
            send.ugm // load.ugm.d32.a32.bti[4]
            send.ugm // store.ugm.d32.a32.wb.wb.bti[3]
            send.ugm // load.ugm.d32.a32.bti[12]
            send.ugm // load.ugm.d32.a32.bti[a0.0]
        """,
            (3, 4, 8),
        )
        self.assertEqual(decoded["access_slots"], "s0=bti3:L0:S1 s1=bti4:L1:S0 s2=bti8:L0:S0")
        self.assertEqual(decoded["unmapped_bti"], "12")
        self.assertEqual(decoded["ugm_loads"], 2)

    def test_dc_access(self):
        from src.diagnostics import kernels

        decoded = kernels.resource_access(
            """
            send.dc0 (8|M0) r1 r2 null:0 0x0 0x021842FD {A@1} // wr:1; oword block read x2
            send.dc0 (8|M0) r1 r2 null:0 0x0 0x02184204 {A@1} // wr:1; oword block read x2
            send.dc1 (8|M0) r1 r2 null:0 0x0 a0.1 {A@1} // wr:1; block write
            send.dc1 (8|M0) r1 r2 null:0 0x0 0x02009403 // wr:1; untyped atomic int32 store
        """,
            (3, 4),
        )
        self.assertEqual(decoded["access_slots"], "s0=bti3:L0:S1 s1=bti4:L1:S0")
        self.assertEqual(decoded["unmapped_bti"], "")

    def test_mango_only_without_xell(self):
        run = self.record("off")
        (run / "render-1.csv").unlink()
        report = compare.output_only(run)
        self.assertIsNone(report["render"])
        windows = report["output"]["windows"]
        self.assertEqual([w["start_s"] for w in windows], list(range(0, 60, 10)))
        self.assertEqual(sum(w["intervals"] for w in windows), report["output"]["frames"])
        self.assertTrue(all(w["fps"] == 50 and w["gpu_clock_mhz"] is None for w in windows))
        with self.assertRaisesRegex(RuntimeError, "Need one render"):
            compare.measure(run)

    def test_display_pair(self):
        a = self.record("on", display="native")
        b = self.record("on", display="1200p", size="1920,1080")
        changes = compare.compare([b, a])["change_percent"]
        self.assertAlmostEqual(changes["pixels"], -60.9375)
        self.assertEqual(changes["output_fps"], 0)

    def test_display_step_without_sync(self):
        a = self.record("on", sync=False, display="1200p", size="1920,1080")
        b = self.record("on", sync=False, display="1000p", size="1600,900")
        c = self.record("on", sync=False, display="1000p", size="1600,900", pace=60)
        for pair in ([a, b], [b, a]):
            self.assertAlmostEqual(compare.compare(pair)["change_percent"]["pixels"], -30.55555556)
        self.assertEqual(compare.compare([c, b])["experiment"], "pace_fps")
        with self.assertRaisesRegex(RuntimeError, "only pacing"):
            compare.compare([a, c])

    def test_reject_wrong_height(self):
        with self.assertRaisesRegex(RuntimeError, "Expected XeFG height"):
            compare.measure(self.record("on", display="1000p", size="1600,1000"))

    def test_no_reduction(self):
        with self.assertRaisesRegex(RuntimeError, "Expected XeFG width"):
            compare.measure(self.record("on", display="1200p"))

    def test_reject_two_changes(self):
        a = self.record("on", display="native")
        b = self.record("on", display="1200p", size="1920,1080", sync=False)
        with self.assertRaisesRegex(RuntimeError, "only display"):
            compare.compare([a, b])

    def test_missing_signals(self):
        a = self.record("on", display="native")
        status = a / "signals.csv"
        status.write_text(status.read_text().replace(",1,25,1,", ",1,0,1,"))
        with self.assertRaisesRegex(RuntimeError, "Unconfirmed generation"):
            compare.measure(a)

    def test_three_modes(self):
        rows = compare.compare([self.record(m) for m in ("off", "on", "hud")])["series"]
        self.assertEqual([r["output_per_render"] for r in rows], [1, 2, 2])
        self.assertEqual(rows[1]["render"]["low1"], 25)
        self.assertEqual(rows[2]["gpu_percent"], 90)

    def test_fg_pair(self):
        off = self.record("off", sync=False, display="1200p")
        on = self.record("on", sync=False, display="1200p", size="1920,1080")
        for pair in ([off, on], [on, off]):
            result = compare.compare(pair)
            self.assertEqual(result["experiment"], "fg_on")
            self.assertEqual(result["render_delta_ms"], 20)
            self.assertEqual(result["change_percent"]["render_fps"], -50)
            self.assertEqual(result["change_percent"]["output_fps"], 0)
            self.assertIsNone(result["series"][0]["gpu_clock_mhz"])
        clocked = on / "Crosshair.exe_2026.csv"
        clocked.write_text(
            clocked.read_text()
            .replace("gpu_load,elapsed", "gpu_load,gpu_core_clock,elapsed")
            .replace(",90,", ",90,1500,")
        )
        os.utime(clocked, (160, 160))
        self.assertEqual(compare.measure(on)[1]["gpu_clock_mhz"], 1500)

    def test_fg_pair_rejects_mixed_conditions(self):
        a = self.record("off", sync=False, display="1200p")
        b = self.record("on", sync=True, display="1200p", size="1920,1080")
        c = self.record("on", sync=False, display="1000p", size="1600,900")
        with self.assertRaisesRegex(RuntimeError, "sync"):
            compare.compare([a, b])
        with self.assertRaisesRegex(RuntimeError, "only display"):
            compare.compare([a, c])
        with self.assertRaisesRegex(RuntimeError, "uncapped"):
            compare.compare([self.record("off", pace=60), self.record("on", pace=60)])

    def test_low(self):
        self.assertEqual(compare.summary([10] * 198 + [30, 50])["low1"], 25)

    def test_pacing_metrics(self):
        for pattern in ([0.58, 57.5], [57.5, 0.58]):
            timing = compare.present_timing(pattern * 50)
            self.assertEqual(timing["burst_neighbors_pct"], 100)
            self.assertEqual(timing["under_2ms_pct"], 50)
            self.assertEqual(timing["p95_ms"], 57.5)
        steady = compare.present_timing([33.3] * 100)
        self.assertEqual(steady["burst_neighbors_pct"], 0)
        self.assertEqual(steady["mean_neighbor_delta_ms"], 0)
        self.assertEqual(steady["alternating_2ms_pct"], 0)
        fast = compare.present_timing([0.5, 32.8] * 50)
        self.assertEqual(fast["burst_neighbors_pct"], 0)
        self.assertEqual(fast["alternating_2ms_pct"], 100)

    def test_pacing_pair(self):
        control = self.record("on")
        trial = self.record("on", pace=30)
        self.assertEqual(compare.compare([control])["series"][0]["process_options"], "unverified")
        result = compare.compare([trial, control])
        self.assertEqual(result["experiment"], "pace_fps")
        self.assertEqual(result["series"][0]["process_options"], "verified")
        self.assertEqual(result["burst_change_points"], 0)
        for other in (self.record("on", sync=False), self.record("on", pace=25)):
            with self.assertRaisesRegex(RuntimeError, "only pacing"):
                compare.compare([trial, other])
        log = trial / "pv-inject.log"
        original = log.read_text()
        for incorrect in (
            "pid=25 sync=1 pace=30",
            "pid=24 sync=1 pace=29",
            "pid=24 sync=0 pace=30",
        ):
            log.write_text(original.replace("pid=24 sync=1 pace=30", incorrect))
            with self.assertRaisesRegex(RuntimeError, "process options"):
                compare.measure(trial)

    def test_duplicate_metrics_rejected(self):
        runs = [self.record("on", pace=60), self.record("hud", pace=60)]
        copies = []
        for i in range(6):
            copy = self.root / str(i)
            copy.mkdir()
            for name in ("session.json", "pv-inject.log"):
                (copy / name).write_bytes((runs[i % 2] / name).read_bytes())
            copies.append(copy)
        with self.assertRaisesRegex(RuntimeError, "Duplicate metrics"):
            compare.compare(copies)

    def test_sync(self):
        a = self.record("on")
        b = self.record("on", sync=False)
        meta = b / "session.json"
        meta.write_text(json.dumps(dict(json.loads(meta.read_text()), pace_fps=None)))
        log = b / "pv-inject.log"
        evidence = (
            "PLAY_OPTIONS pid=24 sync=0 pace=unset\n"
            "PROCESS_EVIDENCE pid=24 OUR_DRIVER_LOADED (override path)\n"
        )
        log.write_text(evidence)
        result = compare.compare([b, a])
        self.assertEqual(result["experiment"], "sync_off")
        self.assertEqual(result["series"][0]["process_options"], "verified")
        log.write_text(evidence.replace("sync=0", "sync=1"))
        with self.assertRaisesRegex(RuntimeError, "process options"):
            compare.measure(b)

    def test_reject_different_scenes(self):
        with self.assertRaisesRegex(RuntimeError, "scene"):
            compare.compare([self.record("on"), self.record("on", scene="menu", sync=False)])

    def test_reject_sampled_log(self):
        with self.assertRaisesRegex(RuntimeError, "Sampled"):
            compare.measure(self.record("hud", step=100))

    def test_reject_missing_override(self):
        run = self.record("hud")
        data = run / "render-1.csv"
        data.write_text(data.read_text().replace(",1,0\n", ",1,1\n"))
        with self.assertRaisesRegex(RuntimeError, "accepted UI"):
            compare.measure(run)


if __name__ == "__main__":
    unittest.main()
