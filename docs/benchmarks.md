# Benchmark protocol

Plug in AC. Fix game build, prefix, driver, route, save, camera motion, display, graphics settings and thermal conditions. Use one fresh session per run. Verify MangoHud is visible. Enable XeLL. Set FG in the game to match --mode (off, on or hud). The latter two expect 2×. A scene label identifies equivalent runs.

```bash
xess-mtl benchmark --platform epic --game death-stranding-2 --scene ridge --mode on
xess-mtl benchmark --platform epic --game death-stranding-2 --scene ridge --mode on --async-fg
xess-mtl analyze /path/to/control /path/to/trial
xess-mtl analyze --output-only /path/to/session
```

Warm up, press Left Shift+F2 once, then follow the route for at least 65 seconds. MangoHud records 60 seconds. Its file modification time approximates the window end. The shim records XeLL and FG status. Sysfs samples record AC, battery, clock and throttle information when available. Missing fields mean unknown. Status SIGNAL counts positive reports. It cannot prove interpolation.

Alternate control and trial at least three times. Supply six distinct directories in order to analyze. Repeated comparisons require confirmed AC and process options. Report each pair and median deltas, render and Present FPS, 1% lows, p95 intervals, bursts, clocks and any artifacts. Keep failed runs and exclusions in your local notes. Output-only analysis lacks render evidence.

Change one control at a time. Async, image count (3–8), latency (2–16) and XeLL cap off require stock HUD, sync and no explicit pace cap. Keep capture and trace separate from performance data. For diagnostic trace CSV use `python3 src/benchmarks/gpu_times.py --help`. See [the control table](architecture.md).
