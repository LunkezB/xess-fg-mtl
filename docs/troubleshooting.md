# Troubleshooting

- If doctor shows target false or accessible false, check your PCI ID, render-node access and sandbox visibility. Driver is the kernel module. Verify Vulkan and vkd3d versions separately.
- If checksums fail, quarantine the suspect cache file and rebuild from the pinned source. A tools-only build lacks ANV and IGC. Use build --full for the same platform. Check shared-library availability inside the game runtime.
- If private driver evidence is absent, exclude the session. Check the game executable, container path mapping and ICD environment. A nested runtime may regenerate its driver list. Never replace system Mesa.
- If interrupted, close every client using the prefix. Run `xess-mtl recover --dry-run --prefix /absolute/pfx` and then the same command without --dry-run. With one pending journal the prefix is optional. Recovery needs the same state directory. A changed target or corrupt backup requires manual inspection. Preserve both the pending journal and the session directory. Do not retry by approving the changed DLL.
- To inspect captures locally, run `python3 src/diagnostics/classify_frames.py --help`, `python3 src/diagnostics/compare_hud.py --help` or `python3 src/diagnostics/decode-cap.py --help`. Pillow supports HUD comparison and NumPy is optional for surface analysis.

## Share a minimal report

Start with doctor output and inspect it. Add project revision, game and runner versions, GPU PCI ID, mode, return code, aggregate statistics and a short description of artifacts and rollback. Replace user paths, hostnames, IDs, game URIs and scene labels with placeholders. Never upload complete session folders, environment dumps, dry-run commands, journals, DLLs, shaders, captures or screenshots. Remove sensitive paths even from error excerpts.
