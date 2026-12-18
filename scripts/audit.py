"""Audit the Git index, including hidden files, before publication."""

import re
import subprocess
from pathlib import Path

ALLOWED = {".gitignore", "xess-mtl", "LICENSE", "Intel-LICENSE", "upstream-LICENSE"}
EXTENSIONS = {".py", ".md", ".c", ".h", ".sh", ".toml", ".yml", ".patch"}
PRIVATE = re.compile(
    r"/home"
    r"/[^/\s]+/|compatdata/[a-f0-9]{5,}|[A-Z]{4}[\dA-Z]{16}(?=\s|$)|"
    r"gh[pousr]_[A-Za-z0-9]{32,}|github_pat_[A-Za-z0-9_]{40,}|"
    r"-----BEGIN (?:OPENSSH |RSA |EC )?PRIVATE KEY-----|"
    r"(?i:(?:password|api_key|access_token)\s*=\s*['\"][^'\"]{6,})"
)


def audit():
    listing = subprocess.check_output(["git", "ls-files", "-s", "-z"]).decode().split("\0")
    count = 0
    for entry in filter(None, listing):
        info, path = entry.split("\t", 1)
        mode, oid, stage = info.split()
        if mode not in {"100644", "100755"} or stage != "0":
            raise ValueError(f"Unexpected mode or merge in {path}")
        file = Path(path)
        if path not in ALLOWED and file.suffix not in EXTENSIONS:
            raise ValueError(f"Unexpected file type in {path}")
        if set(file.parts) & {
            ".agents",
            ".pipeline",
            "logs",
            "kernels",
            "build",
            "vendor",
            ".env",
        } or file.name in {"config.toml", "AGENTS.md"}:
            raise ValueError(f"Excluded path {path}")
        data = subprocess.check_output(["git", "cat-file", "blob", oid])
        if len(data) > 250000 or b"\0" in data or PRIVATE.search(data.decode()):
            raise ValueError(f"Review size, private data or binary in {path}")
        count += 1
    if not count:
        raise ValueError("Empty index")
    print(f"Audited {count} staged files")


if __name__ == "__main__":
    audit()
