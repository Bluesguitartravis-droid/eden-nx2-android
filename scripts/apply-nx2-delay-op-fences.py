#!/usr/bin/env python3
"""EDEN_NX2_DELAY_OP_FENCES: delay a fence's own operation behind what lands with it (builds 344-346).

Travis, Dec 6 (Zora's Domain torches, also Dodongo's Cavern): floor and wall lighting breaks into
square tiles while the camera moves. GPU accuracy High fixes it, and so do fence behaviors
Accurate and Balanced at Normal accuracy. What they share is that a fence's own operation (a
syncpoint's host increment) runs only after the host GPU passed the fence, behind the report
writes and downloads that land then, instead of at once. Balanced costs nothing in Jabu-Jabu's
Belly but 22 % at Zora's Fountain at night (37.3 -> 29 fps); Accurate 22 % in Jabu-Jabu.

EDEN_NX2_DELAY_OP_FENCES is a mask of reasons to delay a fence (the others still run at once):
  1  report writes already waiting for the host GPU (Ocarina's occlusion counts, ~48,000 a second)
  2  texture downloads committed to this fence (below High, a guest read of a GPU-written image
     does not flush it: the guest reads what these downloads land)
  4  query cache flushes
  16 buffer downloads committed to this fence
  8  a syncpoint fence while a fence delayed for 1, 2, 4 or 16 is still in flight: a syncpoint
     counted at once lets the guest read before the earlier fence's writes landed
Read live from the switches file (about once a second). NX2_OP_FENCES every 10 s: fences delayed
out of all fences, by reason.

Jabu-Jabu's Belly, 30 s camera swings, frames with floor blocks: off 4 of 20, mask 1 (build 344)
2 of 12, mask 7 (build 345, 2 and 16 together, 8 only for the same syncpoint) 1 of 24, High 0 of
12, Accurate 0 of 12, Balanced 0 of 12."""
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
/// Whether SignalSyncPoint is signalling, and the fences delayed for what lands with them that
/// the fencing thread has not released yet.
inline thread_local bool g_nx2_signaling_syncpoint = false;
inline std::atomic<u32> g_nx2_landing_in_flight{0};

/// EDEN_NX2_DELAY_OP_FENCES: 1 waiting report writes, 2 texture downloads, 4 query flushes,
/// 8 syncpoints behind those in flight, 16 buffer downloads.
inline u32 Nx2DelayOpFences() {
    static std::atomic<s64> checked{-1};
    static std::atomic<u32> mask{0};
    const s64 now = std::chrono::duration_cast<std::chrono::seconds>(
                        std::chrono::steady_clock::now().time_since_epoch())
                        .count();
    if (checked.exchange(now, std::memory_order_relaxed) != now) {
        const std::string value = Nx2LiveSwitch("EDEN_NX2_DELAY_OP_FENCES");
        mask.store(static_cast<u32>(std::strtoul(value.c_str(), nullptr, 10)) & 31,
                   std::memory_order_relaxed);
    }
    return mask.load(std::memory_order_relaxed);
}

inline void Nx2CountOpFence(u32 why, u32 mask) {
    static std::array<std::atomic<u64>, 5> reasons{};
    static std::atomic<u64> total{}, held{};
    static std::atomic<s64> reported_at{};
    total.fetch_add(1, std::memory_order_relaxed);
    if (why != 0) {
        held.fetch_add(1, std::memory_order_relaxed);
        for (size_t bit = 0; bit < reasons.size(); ++bit) {
            if (why & (1U << bit)) {
                reasons[bit].fetch_add(1, std::memory_order_relaxed);
            }
        }
    }
    const s64 now = std::chrono::duration_cast<std::chrono::seconds>(
                        std::chrono::steady_clock::now().time_since_epoch())
                        .count();
    s64 last = reported_at.load(std::memory_order_relaxed);
    if (now - last >= 10 &&
        reported_at.compare_exchange_strong(last, now, std::memory_order_relaxed)) {
        LOG_INFO(HW_GPU,
                 "NX2_OP_FENCES 10 s: delayed {} of {} fences (report writes {}, texture downloads "
                 "{}, query flushes {}, syncpoints behind {}, buffer downloads {}; "
                 "EDEN_NX2_DELAY_OP_FENCES={})",
                 held.exchange(0), total.exchange(0), reasons[0].exchange(0),
                 reasons[1].exchange(0), reasons[2].exchange(0), reasons[3].exchange(0),
                 reasons[4].exchange(0), mask);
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
"""
if text.count(old) != 1:
    sys.exit("apply-nx2-delay-op-fences: SignalFence anchor not found")
text = text.replace(old, new, 1)

old = """        auto [should_flush, committed_flushes] = CommitCacheFlushes();
"""
new = """        auto [should_flush, committed_flushes] = CommitCacheFlushes();
        // NX2 delay op fences: the fence's own operation (a syncpoint's host increment) waits
        // behind what lands when the host GPU passes the fence, and behind earlier such fences.
        {
            const u32 mask = VideoCommon::Nx2DelayOpFences();
            u32 why = 0;
            if (mask != 0 && !delay_fence) {
                if (mask & 1) {
                    std::scoped_lock lock{uncommitted_guard};
                    why |= uncommitted_operations.empty() ? 0U : 1U;
                }
                if ((mask & 2) && (committed_flushes & TextureFlushes) != 0) {
                    why |= 2;
                }
                if ((mask & 4) && query_cache.HasUncommittedFlushes()) {
                    why |= 4;
                }
                if ((mask & 16) && (committed_flushes & BufferFlushes) != 0) {
                    why |= 16;
                }
                if ((mask & 8) && VideoCommon::g_nx2_signaling_syncpoint &&
                    VideoCommon::g_nx2_landing_in_flight.load(std::memory_order_acquire) != 0) {
                    why |= 8;
                }
            }
            delay_fence |= why != 0;
            if ((why & ~8U) != 0) {
                VideoCommon::g_nx2_landing_in_flight.fetch_add(1, std::memory_order_acq_rel);
                func = [inner = std::move(func)]() mutable {
                    inner();
                    VideoCommon::g_nx2_landing_in_flight.fetch_sub(1, std::memory_order_acq_rel);
                };
            }
            VideoCommon::Nx2CountOpFence(why, mask);
        }
"""
if text.count(old) != 1:
    sys.exit("apply-nx2-delay-op-fences: CommitCacheFlushes anchor not found")
text = text.replace(old, new, 1)

old = """        std::function<void()> func([this, value] { syncpoint_manager.IncrementHost(value); });
        SignalFence(std::move(func));
"""
new = """        std::function<void()> func([this, value] { syncpoint_manager.IncrementHost(value); });
        VideoCommon::g_nx2_signaling_syncpoint = true;
        SignalFence(std::move(func));
        VideoCommon::g_nx2_signaling_syncpoint = false;
"""
if text.count(old) != 1:
    sys.exit("apply-nx2-delay-op-fences: SignalSyncPoint anchor not found")
text = text.replace(old, new, 1)
path.write_text(text)
print("apply-nx2-delay-op-fences: applied")
