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

EDEN_NX2_DELAY_OP_FENCES is a mask of reasons to delay a fence (others still run at once): 1 =
operations already waiting (report writes), 2 = texture or buffer downloads committed to this
fence, 4 = query cache flushes. Read live from the switches file (about once a second).
NX2_OP_FENCES every 10 s: fences delayed this way out of all fences, by reason.

Build 344 (mask 1 only) did not fix it: in Jabu-Jabu's Belly, dark floor blocks showed in 2 of 12
frames of a 30 s camera swing (3 of 12 with it off, 0 of 12 at High). Build 345 adds 2 and 4: the
buffer and texture caches download GPU-written data at every accuracy, and below High the
syncpoint is counted before those downloads land.

A syncpoint is a counter: a later fence's increment, counted at once, also meets a wait for an
earlier delayed fence's value. So while a syncpoint has a delayed increment in flight, its later
increments are delayed too (reason 8, "behind a delayed one"), and they land in order."""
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
/// The syncpoint SignalSyncPoint is signalling (-1: another fence), and the delayed increments
/// of each syncpoint not counted yet.
inline thread_local s32 g_nx2_signaling_syncpoint = -1;
inline std::array<std::atomic<u32>, 192> g_nx2_syncpoint_held{};

/// EDEN_NX2_DELAY_OP_FENCES: 1 waiting operations, 2 committed downloads, 4 query flushes.
inline u32 Nx2DelayOpFences() {
    static std::atomic<s64> checked{-1};
    static std::atomic<u32> mask{0};
    const s64 now = std::chrono::duration_cast<std::chrono::seconds>(
                        std::chrono::steady_clock::now().time_since_epoch())
                        .count();
    if (checked.exchange(now, std::memory_order_relaxed) != now) {
        const std::string value = Nx2LiveSwitch("EDEN_NX2_DELAY_OP_FENCES");
        mask.store(static_cast<u32>(std::strtoul(value.c_str(), nullptr, 10)) & 7,
                   std::memory_order_relaxed);
    }
    return mask.load(std::memory_order_relaxed);
}

inline void Nx2CountOpFence(u32 why, u32 mask) {
    static std::atomic<u64> total{}, held{}, ops{}, downloads{}, queries{}, behind{};
    static std::atomic<s64> reported_at{};
    total.fetch_add(1, std::memory_order_relaxed);
    if (why != 0) {
        held.fetch_add(1, std::memory_order_relaxed);
        if (why & 1) {
            ops.fetch_add(1, std::memory_order_relaxed);
        }
        if (why & 2) {
            downloads.fetch_add(1, std::memory_order_relaxed);
        }
        if (why & 4) {
            queries.fetch_add(1, std::memory_order_relaxed);
        }
        if (why & 8) {
            behind.fetch_add(1, std::memory_order_relaxed);
        }
    }
    const s64 now = std::chrono::duration_cast<std::chrono::seconds>(
                        std::chrono::steady_clock::now().time_since_epoch())
                        .count();
    s64 last = reported_at.load(std::memory_order_relaxed);
    if (now - last >= 10 &&
        reported_at.compare_exchange_strong(last, now, std::memory_order_relaxed)) {
        LOG_INFO(HW_GPU,
                 "NX2_OP_FENCES 10 s: delayed {} of {} fences (waiting operations {}, downloads {}, "
                 "query flushes {}, behind a delayed one {}; EDEN_NX2_DELAY_OP_FENCES={})",
                 held.exchange(0), total.exchange(0), ops.exchange(0), downloads.exchange(0),
                 queries.exchange(0), behind.exchange(0), mask);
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
        // behind what lands when the host GPU passes the fence: report writes already queued
        // (Ocarina's occlusion counts), downloads committed here, query cache flushes.
        {
            const u32 mask = VideoCommon::Nx2DelayOpFences();
            u32 why = 0;
            if (mask != 0 && !delay_fence) {
                if (mask & 1) {
                    std::scoped_lock lock{uncommitted_guard};
                    why |= uncommitted_operations.empty() ? 0U : 1U;
                }
                if ((mask & 2) && committed_flushes != 0) {
                    why |= 2;
                }
                if ((mask & 4) && query_cache.HasUncommittedFlushes()) {
                    why |= 4;
                }
            }
            const s32 syncpoint = VideoCommon::g_nx2_signaling_syncpoint;
            if (mask != 0 && !delay_fence && syncpoint >= 0 &&
                VideoCommon::g_nx2_syncpoint_held[syncpoint].load(std::memory_order_acquire) != 0) {
                why |= 8;
            }
            delay_fence |= why != 0;
            if (mask != 0 && delay_fence && syncpoint >= 0) {
                auto& held = VideoCommon::g_nx2_syncpoint_held[syncpoint];
                held.fetch_add(1, std::memory_order_acq_rel);
                func = [inner = std::move(func), &held]() mutable {
                    inner();
                    held.fetch_sub(1, std::memory_order_acq_rel);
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
        VideoCommon::g_nx2_signaling_syncpoint = static_cast<s32>(value);
        SignalFence(std::move(func));
        VideoCommon::g_nx2_signaling_syncpoint = -1;
"""
if text.count(old) != 1:
    sys.exit("apply-nx2-delay-op-fences: SignalSyncPoint anchor not found")
text = text.replace(old, new, 1)
path.write_text(text)
print("apply-nx2-delay-op-fences: applied")
