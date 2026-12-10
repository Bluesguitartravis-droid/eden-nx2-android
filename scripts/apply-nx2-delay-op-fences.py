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
12, Accurate 0 of 12, Balanced 0 of 12.

Build 345 with mask 7 hung Jabu-Jabu's Belly after ~10 minutes: every channel waited on a
semaphore, the host GPU idle. Delayed fence modes need the puller to release fences again while
it waits on an acquire (Puller::CanResumeAcquire): build 347 does that while any fence this switch
delayed is still in flight.

That did not help (347: mask 23 hung after ~1 min, mask 31 within seconds), while fence behavior
Balanced, which delays every fence, ran without hanging. The split's front models when the back's
writes land from the fence settings (GpuSplit::FenceLanding: QMD and compute reductions written
by a SignalFence operation land "as the back runs them" unless the settings delay fences), so a
fence delayed behind its back is a write the front takes for landed. Build 349 delays only
syncpoint fences (the guest's own signal; the front does not model them); bit 64 delays the
others too as before, and bit 32 makes FenceLanding report fenced writes.

349: no syncpoint fence ever carries anything (delayed 0 of 68,000): Ocarina's fences are
references, GPFIFO sync fences and the puller's fence releases (WaitPendingFences), whose
operations do nothing or wake a waiter. So what High and Balanced fix is that a fence release
really waits for the pending report writes and downloads. Mask 119 still hung: one channel's
semaphore word lacked a release (0x34cc) whose later neighbours had landed, a fence-flagged
release left queued with no fence coming. Build 350: a waiting puller releases fences again
whenever the switch is on, and bit 8 delays any fence while a delayed one with data is in
flight.

350: masks 87 and 119 still hang, with nothing left in the fence queue: the guest stops storing
the word channel 2 waits for. Left between this and Balanced: with delayed fence settings every
acquire drains the back (Puller::CheckWithoutDrain is off). Build 351: bit 128 does the same."""
from pathlib import Path
import sys

path = Path(sys.argv[1]).resolve() / "src/video_core/fence_manager.h"
text = path.read_text()
if "NX2 delay op fences" in text:
    print("apply-nx2-delay-op-fences: already applied")
    sys.exit(0)

header = Path(sys.argv[1]).resolve() / "src/video_core/nx2_delay_op_fences.h"
header.write_text("""// SPDX-License-Identifier: GPL-3.0-or-later
// EDEN_NX2_DELAY_OP_FENCES (scripts/apply-nx2-delay-op-fences.py)
#pragma once

#include <array>
#include <atomic>
#include <chrono>
#include <cstdlib>
#include <string>

#include "common/common_types.h"
#include "common/logging.h"
#include "video_core/nx2_live_switch.h"

namespace VideoCommon {
/// Whether SignalSyncPoint is signalling; the delayed fences the fencing thread has not released
/// yet, and those among them delayed for what lands with them.
inline thread_local bool g_nx2_signaling_syncpoint = false;
inline std::atomic<u32> g_nx2_delayed_in_flight{0};
inline std::atomic<u32> g_nx2_landing_in_flight{0};
/// For the puller's 2 s wait report: fences queued for the fencing thread, operations queued
/// with them, and operations waiting for the next fence.
inline std::atomic<s64> g_nx2_fences_queued{0};
inline std::atomic<s64> g_nx2_ops_queued{0};
inline std::atomic<s64> g_nx2_ops_uncommitted{0};

/// EDEN_NX2_DELAY_OP_FENCES: 1 waiting report writes, 2 texture downloads, 4 query flushes,
/// 8 syncpoints behind those in flight, 16 buffer downloads; 32 the split's front treats fence
/// writes as delayed (GpuSplit::FenceLanding); 64 other fences than syncpoints are delayed too;
/// 128 acquires drain the back as with delayed fence settings (Puller ReleasesLandAtOnce).
inline u32 Nx2DelayOpFences() {
    static std::atomic<s64> checked{-1};
    static std::atomic<u32> mask{0};
    const s64 now = std::chrono::duration_cast<std::chrono::seconds>(
                        std::chrono::steady_clock::now().time_since_epoch())
                        .count();
    if (checked.exchange(now, std::memory_order_relaxed) != now) {
        const std::string value = Nx2LiveSwitch("EDEN_NX2_DELAY_OP_FENCES");
        mask.store(static_cast<u32>(std::strtoul(value.c_str(), nullptr, 10)) & 255,
                   std::memory_order_relaxed);
    }
    return mask.load(std::memory_order_relaxed);
}

/// A puller waiting on an acquire releases fences again while fences this switch delayed are in
/// flight, as with delayed fence modes.
inline bool Nx2DelayedFencesInFlight() {
    // Also with none in flight: a release queued behind the last fence waits for the next one.
    return Nx2DelayOpFences() != 0;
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
""")

old_include = """#include "video_core/gpu_split.h"
"""
new_include = """#include "video_core/gpu_split.h"
#include "video_core/nx2_delay_op_fences.h" // NX2 delay op fences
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
            // Only syncpoints, unless bit 64: the split's front takes the other fences' writes
            // (reductions, GpuSplit::FenceLanding) to land as the back runs them.
            if (mask != 0 && !delay_fence &&
                (VideoCommon::g_nx2_signaling_syncpoint || (mask & 64) != 0)) {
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
                if ((mask & 8) &&
                    VideoCommon::g_nx2_landing_in_flight.load(std::memory_order_acquire) != 0) {
                    why |= 8;
                }
            }
            delay_fence |= why != 0;
            if (why != 0) {
                const bool landing = (why & ~8U) != 0;
                VideoCommon::g_nx2_delayed_in_flight.fetch_add(1, std::memory_order_acq_rel);
                if (landing) {
                    VideoCommon::g_nx2_landing_in_flight.fetch_add(1, std::memory_order_acq_rel);
                }
                func = [inner = std::move(func), landing]() mutable {
                    inner();
                    if (landing) {
                        VideoCommon::g_nx2_landing_in_flight.fetch_sub(1,
                                                                       std::memory_order_acq_rel);
                    }
                    VideoCommon::g_nx2_delayed_in_flight.fetch_sub(1, std::memory_order_acq_rel);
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
old = """        uncommitted_operations.emplace_back(std::move(func));
        HoldUncommitted();
    }

    void SignalFence("""
new = """        uncommitted_operations.emplace_back(std::move(func));
        HoldUncommitted();
        VideoCommon::g_nx2_ops_uncommitted.store(static_cast<s64>(uncommitted_operations.size()),
                                                 std::memory_order_relaxed);
    }

    void SignalFence("""
if text.count(old) != 1:
    sys.exit("apply-nx2-delay-op-fences: SyncOperation anchor not found")
text = text.replace(old, new, 1)
old = """            pending_operations.emplace_back(std::move(uncommitted_operations));
"""
new = """            VideoCommon::g_nx2_ops_queued.fetch_add(
                static_cast<s64>(uncommitted_operations.size()), std::memory_order_relaxed);
            VideoCommon::g_nx2_ops_uncommitted.store(0, std::memory_order_relaxed);
            VideoCommon::g_nx2_fences_queued.fetch_add(1, std::memory_order_relaxed);
            pending_operations.emplace_back(std::move(uncommitted_operations));
"""
if text.count(old) != 1:
    sys.exit("apply-nx2-delay-op-fences: pending anchor not found")
text = text.replace(old, new, 1)
old = """                released.hold.Release();
                released.operations.clear();
"""
new = """                released.hold.Release();
                VideoCommon::g_nx2_ops_queued.fetch_sub(
                    static_cast<s64>(released.operations.size()), std::memory_order_relaxed);
                VideoCommon::g_nx2_fences_queued.fetch_sub(1, std::memory_order_relaxed);
                released.operations.clear();
"""
if text.count(old) != 1:
    sys.exit("apply-nx2-delay-op-fences: release anchor not found")
text = text.replace(old, new, 1)
path.write_text(text)

puller = Path(sys.argv[1]).resolve() / "src/video_core/engines/puller.cpp"
ptext = puller.read_text()
old = """#include "video_core/nx2_fast_draw.h"
"""
new = """#include "video_core/nx2_fast_draw.h"
#include "video_core/nx2_delay_op_fences.h"
"""
if ptext.count(old) != 1:
    sys.exit("apply-nx2-delay-op-fences: puller include anchor not found")
ptext = ptext.replace(old, new, 1)
old = """        (delayed || Nx2LazySuspend()) &&
        now - pending_acquire->last_fences >= std::chrono::milliseconds{1}) {"""
new = """        (delayed || Nx2LazySuspend() || VideoCommon::Nx2DelayedFencesInFlight()) &&
        now - pending_acquire->last_fences >= std::chrono::milliseconds{1}) {"""
if ptext.count(old) != 1:
    sys.exit("apply-nx2-delay-op-fences: puller re-release anchor not found")
ptext = ptext.replace(old, new, 1)
old = """                    dma_pusher.memory_manager.Read<u32>((pending_acquire->address & ~GPUVAddr{0xf}) + 12));
    }
    return false;"""
new = """                    dma_pusher.memory_manager.Read<u32>((pending_acquire->address & ~GPUVAddr{0xf}) + 12));
        LOG_WARNING(HW_GPU,
                    "NX2_OP_FENCES at the wait: {} fences queued with {} operations, {} operations "
                    "wait for a fence, {} delayed fences in flight ({} with data), mask {}",
                    VideoCommon::g_nx2_fences_queued.load(), VideoCommon::g_nx2_ops_queued.load(),
                    VideoCommon::g_nx2_ops_uncommitted.load(),
                    VideoCommon::g_nx2_delayed_in_flight.load(),
                    VideoCommon::g_nx2_landing_in_flight.load(), VideoCommon::Nx2DelayOpFences());
    }
    return false;"""
if ptext.count(old) != 1:
    sys.exit("apply-nx2-delay-op-fences: puller report anchor not found")
ptext = ptext.replace(old, new, 1)
old = """    return !delay_fence && !Settings::IsGPULevelHigh();
}
"""
new = """    return !delay_fence && !Settings::IsGPULevelHigh() &&
           (VideoCommon::Nx2DelayOpFences() & 128) == 0;
}
"""
if ptext.count(old) != 1:
    sys.exit("apply-nx2-delay-op-fences: ReleasesLandAtOnce anchor not found")
ptext = ptext.replace(old, new, 1)
puller.write_text(ptext)

split = Path(sys.argv[1]).resolve() / "src/video_core/gpu_split.cpp"
stext = split.read_text()
old = """    return delayed ? Landing::Fenced : Landing::AtRun;
}
"""
new = """    return delayed || (VideoCommon::Nx2DelayOpFences() & 32) != 0 ? Landing::Fenced
                                                                  : Landing::AtRun;
}
"""
if stext.count(old) != 1:
    sys.exit("apply-nx2-delay-op-fences: FenceLanding anchor not found")
stext = stext.replace(old, new, 1)
old = """#include "video_core/gpu_split.h"
"""
if stext.count(old) != 1:
    sys.exit("apply-nx2-delay-op-fences: gpu_split include anchor not found")
stext = stext.replace(old, old + """#include "video_core/nx2_delay_op_fences.h"
""", 1)
split.write_text(stext)
print("apply-nx2-delay-op-fences: applied")
