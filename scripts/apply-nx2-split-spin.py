#!/usr/bin/env python3
"""EDEN_NX2_SPLIT_SPIN (build 332, read at app start; 0 = off, the default until measured):
the GPU split's front and back threads spin with `isb` (tens of ns) instead of `yield` (a no-op
on these cores, ~1 ns) before they block in the OS.

Castle Town, Dec 4 (330): the front (critical path) waits ~340 ms/s for the back at ~3,000 waits
a second and the back goes to sleep ~2,600 times a second; its 8,192 `yield` spins last only
~5 us, so most waits end in a futex sleep and a futex wake (tens of us each way). With `isb` the
same loops cover ~0.2-0.5 ms, at the price of more CPU time spent spinning."""
from pathlib import Path
import sys

path = Path(sys.argv[1]).resolve() / "src/video_core/gpu_split.cpp"
text = path.read_text()
if "EDEN_NX2_SPLIT_SPIN" in text:
    print("apply-nx2-split-spin: already applied")
    sys.exit(0)
old = """#elif defined(__aarch64__)
    asm volatile("yield");
"""
new = """#elif defined(__aarch64__)
    // NX2 (scripts/apply-nx2-split-spin.py)
    static const bool nx2_isb{[] {
        const char* const value{std::getenv("EDEN_NX2_SPLIT_SPIN")};
        return value != nullptr && value[0] == '1';
    }()};
    if (nx2_isb) {
        asm volatile("isb");
    } else {
        asm volatile("yield");
    }
"""
if text.count(old) != 1:
    sys.exit("apply-nx2-split-spin: Pause anchor not found")
text = text.replace(old, new, 1)
if "#include <cstdlib>" not in text:
    text = text.replace("#include <", "#include <cstdlib>\n#include <", 1)
path.write_text(text)
print("apply-nx2-split-spin: applied")
