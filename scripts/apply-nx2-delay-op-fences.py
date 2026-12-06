#!/usr/bin/env python3
"""EDEN_NX2_DELAY_OP_FENCES: a fence that follows queued report writes waits for them (build 344).

Travis, Dec 6 (Zora's Domain torches, also Dodongo's Cavern): floor and wall lighting breaks into
square tiles while the camera moves. GPU accuracy High fixes it (about 5 fps slower), and so does
fence behavior Accurate at Normal accuracy (much slower). What both change is that a fence's own
operation (the syncpoint's host increment) is queued behind the operations waiting for the host
GPU, instead of running at once.

Ocarina sends an occlusion count (report type 21) per draw, about 48,000 a second. Below High
accuracy those are written when the host GPU passes the next fence, but that fence's syncpoint is
counted at once: the game sees the syncpoint, reads the counts before they land and lights its
tiles from the previous frame's counts.

With EDEN_NX2_DELAY_OP_FENCES=1, only a fence with operations already waiting (report writes) is
delayed; the others still run at once. Read live from the switches file (about once a second).
NX2_OP_FENCES every 10 s: fences delayed this way out of all fences."""
from pathlib import Path
import sys

path = Path(sys.argv[1]).resolve() / "src/video_core/fence_manager.h"
text = path.read_text()
if "NX2 delay op fences" in text:
    print("apply-nx2-delay-op-fences: already applied")
    sys.exit(0)

old_include = """#include "video_core/gpu_split.h"
"""
new_include = """#include "video_core/gpu_split.h"
#include "video_core/nx2_live_switch.h"

namespace VideoCommon {
// NX2 delay op fences (scripts/apply-nx2-delay-op-fences.py)
inline bool Nx2DelayOpFences() {
    static std::atomic<s64> checked{-1};
    static std::atomic<bool> on{false};
    const s64 now = std::chrono::duration_cast<std::chrono::seconds>(
                        std::chrono::steady_clock::now().time_since_epoch())
                        .count();
    if (checked.exchange(now, std::memory_order_relaxed) != now) {
        on.store(Nx2LiveSwitch("EDEN_NX2_DELAY_OP_FENCES") == "1", std::memory_order_relaxed);
    }
    return on.load(std::memory_order_relaxed);
}

inline void Nx2CountOpFence(bool delayed, bool on) {
    static std::atomic<u64> total{}, held{};
    static std::atomic<s64> reported_at{};
    total.fetch_add(1, std::memory_order_relaxed);
    if (delayed) {
        held.fetch_add(1, std::memory_order_relaxed);
    }
    const s64 now = std::chrono::duration_cast<std::chrono::seconds>(
                        std::chrono::steady_clock::now().time_since_epoch())
                        .count();
    s64 last = reported_at.load(std::memory_order_relaxed);
    if (now - last >= 10 &&
        reported_at.compare_exchange_strong(last, now, std::memory_order_relaxed)) {
        LOG_INFO(HW_GPU, "NX2_OP_FENCES 10 s: delayed {} of {} fences (EDEN_NX2_DELAY_OP_FENCES={})",
                 held.exchange(0), total.exchange(0), on ? 1 : 0);
    }
}
} // namespace VideoCommon
"""
if text.count(old_include) != 1:
    sys.exit("apply-nx2-delay-op-fences: include anchor not found")
text = text.replace(old_include, new_include, 1)

old = """        const bool delay_fence = VideoCore::g_signaling_query_report_fence ||
                                 (Settings::IsGPUFenceBehaviorDefault()
                                      ? Settings::IsGPULevelHigh()
                                      : Settings::IsGPUFenceBehaviorBalanced() ||
                                            Settings::IsGPUFenceBehaviorAccurate());
"""
new = """        bool delay_fence = VideoCore::g_signaling_query_report_fence ||
                           (Settings::IsGPUFenceBehaviorDefault()
                                ? Settings::IsGPULevelHigh()
                                : Settings::IsGPUFenceBehaviorBalanced() ||
                                      Settings::IsGPUFenceBehaviorAccurate());
        // NX2 delay op fences: the fence's own operation (a syncpoint's host increment) waits
        // behind report writes already queued for the host GPU (Ocarina's occlusion counts).
        {
            const bool on = VideoCommon::Nx2DelayOpFences();
            bool carries_ops = false;
            if (on && !delay_fence) {
                std::scoped_lock lock{uncommitted_guard};
                carries_ops = !uncommitted_operations.empty();
            }
            delay_fence |= carries_ops;
            VideoCommon::Nx2CountOpFence(carries_ops, on);
        }
"""
if text.count(old) != 1:
    sys.exit("apply-nx2-delay-op-fences: SignalFence anchor not found")
text = text.replace(old, new, 1)
path.write_text(text)
print("apply-nx2-delay-op-fences: applied")
