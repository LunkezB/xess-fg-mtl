"""Offline compiler interruption tests using a disposable fake toolchain."""

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


class ResumeTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        lab = self.root / "runtime"
        for folder in ("build", "kernels", "scripts", lab / "tools", lab / "igc"):
            (self.root / folder).mkdir(parents=True)
        self.compiler = lab / "igc/compiler"
        self.compiler.write_text("test compiler")
        (lab / "tools/cm-compile.sh").write_text("""
set -eu
echo "${1##*/}" >> calls
if [[ ${STOP_AT:-} == "${1##*/}" ]]; then exit 124; fi
cat "$1" "$2" > "$3"
""")
        (self.root / "runtime/tools/cmk_pack.py").touch()
        shutil.copy(
            Path(__file__).resolve().parents[1] / "scripts/precompile.sh", self.root / "scripts"
        )
        for index in range(92):
            for suffix in ("spv", "opt"):
                (self.root / f"kernels/{index:016x}.{suffix}").write_text(str(index))

    def build(self, *args, expected=0, stop=""):
        calls = self.root / "calls"
        calls.write_text("")
        result = subprocess.run(
            ["bash", "scripts/precompile.sh", "runtime", "kernels", "build", *args],
            cwd=self.root,
            env=dict(os.environ, HOME=str(self.root), STOP_AT=stop),
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, expected, result.stderr)
        return Path(result.stdout.strip()), calls.read_text().splitlines()

    def test_interruption_corruption_and_reuse(self):
        first, calls = self.build(expected=124, stop="0000000000000003.spv")
        self.assertEqual(len(calls), 4)
        self.assertFalse((first / "manifest.sha256").exists())
        damaged = first / "0000000000000001.cmk"
        damaged.write_text("damaged")
        second, calls = self.build("--resume", first)
        self.assertEqual(len(calls), 90)
        self.assertEqual(damaged.read_text(), "damaged")
        self.assertEqual((second / damaged.name).read_text(), "11")
        third, calls = self.build("--resume", second)
        self.assertEqual(calls, [])
        self.assertEqual(len(list(third.glob("*.cmk"))), 92)
        subprocess.run(["sha256sum", "--quiet", "-c", "manifest.sha256"], cwd=third, check=True)

    def test_changed_inputs_rejected_before_compilation(self):
        first, _ = self.build(expected=124, stop="0000000000000001.spv")
        for path in (self.compiler, self.root / "kernels/0000000000000000.opt"):
            original = path.read_bytes()
            path.write_text("changed")
            _, calls = self.build("--resume", first, expected=1)
            self.assertFalse(calls)
            path.write_bytes(original)
