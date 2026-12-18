"""Exercise patched release hook bodies with local SDK stubs."""

import subprocess
import sys
import tempfile
from pathlib import Path


def main():
    source = Path(sys.argv[1])
    fg = (source / "XefgHook.cpp").read_text()
    ll = (source / "XellHook.cpp").read_text()
    hook = fg[
        fg.index("typedef int32_t (*PFN_XefgUiState") : fg.index("// xefgSwapChainSetEnabled(ctx")
    ]
    read = next(line for line in fg.splitlines() if "g_interpolateHud = GetEnvironment" in line)
    sample = ll[ll.index("static void SampleFrame") : ll.index("static uint32_t Hook_Sleep")]
    status = ll[ll.index("volatile LONG g_generatedSignals") : ll.index("// One record per game")]
    tag = fg[fg.index("static void RecordColorExtent") : fg.index("static int32_t Hook_XefgTagRes")]
    harness = (
        r"""
#include <cassert>
#include <cstdint>
#include <cstdio>
#include <cstring>
using LONG = long;
using SRWLOCK = int;
constexpr int MAX_PATH = 260, SRWLOCK_INIT = 0;
struct FILETIME { uint32_t dwLowDateTime, dwHighDateTime; };
void GetSystemTimePreciseAsFileTime(FILETIME* t) { *t = {123, 1}; }
void AcquireSRWLockExclusive(int*) {}
void ReleaseSRWLockExclusive(int*) {}
unsigned long GetCurrentProcessId() { return 7; }
const char g_metricsDir[] = "test";
LONG g_fgState = 1, g_uiAccepted = -1;
using ULONGLONG = unsigned long long;
ULONGLONG now = 100;
ULONGLONG GetTickCount64() { return now; }
LONG InterlockedExchange(volatile LONG* p, LONG value) { LONG old = *p; *p = value; return old; }
void FLog(const char*, ...) {}
const char *option;
size_t GetEnvironmentVariableA(const char*, char* buf, size_t n) {
    return snprintf(buf, n, "%s", option);
}
struct XefgResData { uint32_t type, w, h; };
"""
        + hook
        + sample
        + status
        + tag
        + r"""
int main() {
    assert(!g_perFrameMetrics);
    SampleStatus();
    g_generatedSignals = 25;
    XefgResData color{0,1920,1080}, motion{2,640,360};
    RecordColorExtent(0, &color);
    for (unsigned i = 0; i < 25; ++i) { now += 40; SampleStatus(); }
    RecordColorExtent(0, &motion);
    RecordColorExtent(-1, &color);
    RecordColorExtent(0, nullptr);
    for (unsigned i = 0; i < 25; ++i) { now += 40; SampleStatus(); }
    int result = 0;
    g_fgUiState = [](void* p, uint32_t value) { return value == 9 ? -1 : (*static_cast<int*>(p) = value, 0); };
    const char* options[] = {"", "0", "1", "10", "true", "1111111111"};
    for (auto v : options) {
        option = v;
        char b[8];
"""
        + read
        + r"""
        assert(Hook_XefgUiState(&result, 1) == 0);
        assert(result == (strcmp(v, "1") != 0) && result == g_uiAccepted);
        assert(Hook_XefgUiState(&result, 0) == 0 && result == 0);
        assert(Hook_XefgUiState(&result, 9) == -1 && g_uiAccepted == -1);
    }
    for (unsigned i = 0; i < 65; ++i) SampleFrame(i);
}
"""
    )
    with tempfile.TemporaryDirectory() as tmp:
        subprocess.run(
            ["g++", "-std=c++17", "-Wall", "-Werror", "-x", "c++", "-", "-o", "hook"],
            cwd=tmp,
            input=harness,
            text=True,
            check=True,
        )
        subprocess.run(["./hook"], cwd=tmp, check=True)
        rows = (Path(tmp) / r"test\render-7.csv").read_text().splitlines()
        assert rows == [f"4294967419,{i},1,-1" for i in range(64)]
        rows = (Path(tmp) / r"test\signals.csv").read_text().splitlines()
        assert rows == ["1000,25,1,25,-1,1920,1080,4294967419", "1000,25,1,0,-1,0,0,4294967419"]


if __name__ == "__main__":
    main()
