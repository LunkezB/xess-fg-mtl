# Contributing

Start with a synthetic failing test. Install pytest, Pillow, Black, Ruff and ShellCheck. Run `python3 -m pytest -q`, `black --check src tests scripts xess-mtl`, `ruff check src tests scripts xess-mtl`, `shellcheck scripts/*.sh` and `python3 xess-mtl build`. Inspect the staged diff and run `python3 scripts/audit.py` before committing. Never stage private game files.

## Add a game

Copy profiles/generic.toml to a lowercase letters, digits and hyphens filename ending in .toml. Set name and the exact executable basename in executable. Keep paths and launcher identifiers in local config. Confirm native DX12 XeSS-FG and test the generic profile first. Only request a supported OPTIONS2 value, extension list, HUD override or display table with evidence. Include native dimensions if adding displays.

Check list-profiles, test a mismatched executable, preview all intended adapters, then verify a disposable prefix and original DLL hash after exit. Document precise compatibility evidence and limitations. Share only anonymized aggregates.
