# Meteor Lake observations

Prior offline work covered 92 kernels on 8086:7d55 revision 8. The 35 upscaling kernels used 128 GRF. Of 57 FG kernels, 48 requested 256 GRF. Static decoding found DP4a in 12 upscaling and 31 FG kernels and no DPAS. Instruction widths and counts do not measure SIMD utilization. Missing finalizer options triggered scratch requirements for output_filter. Preserving `-Xfinalizer '-presched'` allowed all 92 to compile and pack offline.

A prior Epic/UMU DS2 session at a 1600×1000 surface reported a 1600×900 color tag and 1,429 positive signals across 58 complete intervals. About 24.16 render FPS and 48.30 Present FPS coexisted with alternating 40.88 and 0.51 ms intervals. Clock and power conditions were insufficiently controlled. Inspect frame pacing, HUD composition and motion artifacts separately. These results belong to the earlier setup.

## Developer tools

Supply your own local inputs. The offline helper targets 0x7d55 revision 8 and 32-byte GRF. Use a full runtime build and paired .spv and .opt files. Never commit inputs or generated files.

```bash
bash scripts/precompile.sh /path/to/current /path/to/inputs /path/to/output
bash scripts/precompile.sh /path/to/current /path/to/inputs /path/to/output --resume /path/to/output/mtl-cmk.XXXXXXXX
python3 src/diagnostics/make-kernel-map.py --help
python3 src/diagnostics/kernels.py /path/to/inventory --packed /path/to/packed
```

Resume verifies compiler, script, packer and input fingerprints, copies valid hits and rebuilds damaged or missing outputs in a fresh directory. It never activates this cache. Inventory expects igdext_trace.log, kernel-map.csv, kernels/, optional captures/ and scan-currentflags.txt plus scan-allflags.txt. Each scan line has five whitespace-separated fields such as `kernel 0123456789abcdef info grf=128 ptmb=none`. Use iga64 for optional CMK2 disassembly. Correlation by first-seen order is an estimate.
