#!/usr/bin/env python3
"""EDEN_NX2_DMA_COPY_FINISH=0: fence behavior Balanced without its wait in DMA copies (build 348).

Ocarina's blocky lighting (Dec 6) goes away with GPU accuracy High and with fence behaviors
Balanced and Accurate: all three run a fence's operation only after the host GPU passed it.
Balanced (and Accurate) also wait for the host GPU (runtime.Finish) after every DMA copy that
reads GPU-written buffer data. High does not, and still fixes the lighting, so that wait is not
part of the fix. Balanced costs nothing in Jabu-Jabu's Belly but 22 % at Zora's Fountain at night
(37.3 -> 29 fps). With this switch at 0 the DMA copy does not wait. Read live from the switches
file (about once a second)."""
from pathlib import Path
import sys

path = Path(sys.argv[1]).resolve() / "src/video_core/buffer_cache/buffer_cache.h"
text = path.read_text()
if "NX2 dma copy finish" in text:
    print("apply-nx2-dma-copy-finish: already applied")
    sys.exit(0)

old = """#include "video_core/nx2_profile.h"
"""
new = """#include "video_core/nx2_profile.h"
#include "video_core/nx2_live_switch.h"

namespace VideoCommon {
// NX2 dma copy finish (scripts/apply-nx2-dma-copy-finish.py)
/// EDEN_NX2_DMA_COPY_FINISH=0: Balanced and Accurate fences skip the wait after DMA copies of
/// GPU-written data.
inline bool Nx2DmaCopyFinish() {
    static std::atomic<s64> checked{-1};
    static std::atomic<bool> finish{true};
    const s64 now = std::chrono::duration_cast<std::chrono::seconds>(
                        std::chrono::steady_clock::now().time_since_epoch())
                        .count();
    if (checked.exchange(now, std::memory_order_relaxed) != now) {
        finish.store(Nx2LiveSwitch("EDEN_NX2_DMA_COPY_FINISH") != "0", std::memory_order_relaxed);
    }
    return finish.load(std::memory_order_relaxed);
}
} // namespace VideoCommon
"""
if text.count(old) != 1:
    sys.exit("apply-nx2-dma-copy-finish: include anchor not found")
text = text.replace(old, new, 1)

old = """        const bool should_sync = Settings::IsGPUFenceBehaviorBalanced() || Settings::IsGPUFenceBehaviorAccurate();
        if (should_sync) {
            runtime.Finish();
        }
"""
new = """        const bool should_sync = Settings::IsGPUFenceBehaviorBalanced() || Settings::IsGPUFenceBehaviorAccurate();
        if (should_sync && VideoCommon::Nx2DmaCopyFinish()) {
            runtime.Finish();
        }
"""
if text.count(old) != 1:
    sys.exit("apply-nx2-dma-copy-finish: DMA copy anchor not found")
text = text.replace(old, new, 1)
path.write_text(text)
print("apply-nx2-dma-copy-finish: applied")
