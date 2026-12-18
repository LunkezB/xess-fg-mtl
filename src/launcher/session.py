"""DLL transaction. Caller holds the prefix lock through verified rollback."""

import hashlib
import json
import os
import shutil
import tempfile
from pathlib import Path


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def digest(path):
    require(not path.is_symlink() and path.is_file(), f"Not a regular file: {path}")
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def current(path):
    return digest(path) if path.exists() or path.is_symlink() else None


def replace(target, source, before, after):
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as tmp:
        staged = Path(tmp.name)
    try:
        shutil.copy2(source, staged)
        require(digest(staged) == after, "Bad staged DLL")
        require(current(target) == before, f"Concurrent DLL change: {target}")
        os.replace(staged, target)
        require(digest(target) == after, "DLL verification failed")
    finally:
        staged.unlink(missing_ok=True)


def install(target, candidate, old, new, journal, run, epic=False):
    require(not journal.exists(), f"Recovery pending: {journal}")
    require(current(target) == old and old != new, f"Unexpected DLL: {target}")
    backup = run / "previous.dll"
    if old is not None:
        with backup.open("xb") as dst, target.open("rb") as src:
            shutil.copyfileobj(src, dst)
            dst.flush()
            os.fsync(dst.fileno())
        shutil.copystat(target, backup)
        require(digest(backup) == old, "Backup verification failed")
    with journal.open("x") as f:
        json.dump(dict(epic=epic, target=str(target), backup=str(backup), old=old, new=new), f)
        f.flush()
        os.fsync(f.fileno())
    replace(target, candidate, old, new)


def restore(target, journal):
    entry = json.loads(journal.read_text())
    require(str(target) == entry["target"], "Wrong prefix for recovery")
    old, new = entry["old"], entry["new"]
    actual = current(target)
    if actual != old:
        require(actual == new, f"Unknown DLL, keeping backup: {entry['backup']}")
        if old is None:
            target.unlink()
        else:
            replace(target, Path(entry["backup"]), new, old)
    require(current(target) == old, "Rollback verification failed")
    journal.unlink()
    print("Restored", target, old or "(absent)")
