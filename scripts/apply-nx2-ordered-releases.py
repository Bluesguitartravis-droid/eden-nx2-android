#!/usr/bin/env python3
"""EDEN_NX2_ORDERED_RELEASES: a payload release lands behind the report writes queued before it (build 352).

Ocarina's lighting breaks into square tiles while the camera moves (Dec 6). Below High GPU
accuracy a payload release without the fence flag is written to guest memory as the back runs
it (QueryCacheBase::CounterReport, WriteImmediate), while the counter reports sent before it
(occlusion counts, one per draw) are written by fence operations once the host GPU passed them.
The game polls the release word, sees its frame done and reads counts that have not landed yet.
High and fence behaviors Balanced and Accurate avoid that by making everything wait (22 % slower
at Zora's Fountain at night).

With EDEN_NX2_ORDERED_RELEASES=1 such a release takes the fence-flagged path (a fence operation
of its own, as the puller's semaphore releases do at every accuracy) while report writes are
queued, so it lands after them; with none queued it is written at once as before. 2: always.
The split's front then takes every payload release for fenced (GpuSplit::ReportLanding).
Read live (about once a second); set it before the game starts. NX2_ORDERED_RELEASES every 10 s:
releases ordered behind reports out of those without the fence flag.
Needs apply-nx2-delay-op-fences.py (the queued operation counts)."""
from pathlib import Path
import sys

root = Path(sys.argv[1]).resolve() / "src/video_core"
header = root / "nx2_ordered_releases.h"
if header.exists():
    print("apply-nx2-ordered-releases: already applied")
    sys.exit(0)
header.write_text("""// SPDX-License-Identifier: GPL-3.0-or-later
// EDEN_NX2_ORDERED_RELEASES (scripts/apply-nx2-ordered-releases.py)
#pragma once

#include <atomic>
#include <chrono>
#include <cstdlib>
#include <string>

#include "common/common_types.h"
#include "common/logging.h"
#include "video_core/nx2_delay_op_fences.h"
#include "video_core/nx2_live_switch.h"

namespace VideoCommon {
/// 0 off, 1 while report writes are queued, 2 always.
inline u32 Nx2OrderedReleases() {
    static std::atomic<s64> checked{-1};
    static std::atomic<u32> mode{0};
    const s64 now = std::chrono::duration_cast<std::chrono::seconds>(
                        std::chrono::steady_clock::now().time_since_epoch())
                        .count();
    if (checked.exchange(now, std::memory_order_relaxed) != now) {
        const std::string value = Nx2LiveSwitch("EDEN_NX2_ORDERED_RELEASES");
        mode.store(static_cast<u32>(std::strtoul(value.c_str(), nullptr, 10)),
                   std::memory_order_relaxed);
    }
    return mode.load(std::memory_order_relaxed);
}

/// Back thread, for a payload release without the fence flag: whether it lands as a fence
/// operation, behind the report writes still queued.
inline bool Nx2OrderRelease() {
    static std::atomic<u64> ordered{}, total{};
    static std::atomic<s64> reported_at{};
    const u32 mode = Nx2OrderedReleases();
    const bool queued = g_nx2_ops_uncommitted.load(std::memory_order_relaxed) > 0 ||
                        g_nx2_ops_queued.load(std::memory_order_relaxed) > 0;
    const bool order = mode >= 2 || (mode == 1 && queued);
    total.fetch_add(1, std::memory_order_relaxed);
    if (order) {
        ordered.fetch_add(1, std::memory_order_relaxed);
    }
    const s64 now = std::chrono::duration_cast<std::chrono::seconds>(
                        std::chrono::steady_clock::now().time_since_epoch())
                        .count();
    s64 last = reported_at.load(std::memory_order_relaxed);
    if (now - last >= 10 &&
        reported_at.compare_exchange_strong(last, now, std::memory_order_relaxed)) {
        LOG_INFO(HW_GPU,
                 "NX2_ORDERED_RELEASES 10 s: {} of {} payload releases without the fence flag "
                 "ordered behind report writes (EDEN_NX2_ORDERED_RELEASES={})",
                 ordered.exchange(0), total.exchange(0), mode);
    }
    return order;
}
} // namespace VideoCommon
""")

path = root / "query_cache/query_cache.h"
text = path.read_text()
old = """#include "video_core/nx2.h"
"""
if text.count(old) != 1:
    sys.exit("apply-nx2-ordered-releases: query cache include anchor not found")
text = text.replace(old, old + """#include "video_core/nx2_ordered_releases.h"
""", 1)
old = """    const bool is_fence =
        fence_bit && !(nx2_early_fence_reports >= 2 ||"""
new = """    bool is_fence =
        fence_bit && !(nx2_early_fence_reports >= 2 ||"""
if text.count(old) != 1:
    sys.exit("apply-nx2-ordered-releases: is_fence anchor not found")
text = text.replace(old, new, 1)
old = """    if (!is_fence && !Settings::IsGPULevelHigh() && counter_type == QueryType::Payload) {
"""
new = """    // NX2 ordered releases: behind the report writes queued before it.
    if (!is_fence && !posted && !Settings::IsGPULevelHigh() &&
        counter_type == QueryType::Payload && VideoCommon::Nx2OrderRelease()) {
        is_fence = true;
    }
    if (!is_fence && !Settings::IsGPULevelHigh() && counter_type == QueryType::Payload) {
"""
if text.count(old) != 1:
    sys.exit("apply-nx2-ordered-releases: immediate write anchor not found")
text = text.replace(old, new, 1)
path.write_text(text)

path = root / "gpu_split.cpp"
text = path.read_text()
old = """    return fence_flagged || Settings::IsGPULevelHigh() ? Landing::Fenced : Landing::AtRun;
"""
new = """    return fence_flagged || Settings::IsGPULevelHigh() || VideoCommon::Nx2OrderedReleases() != 0
               ? Landing::Fenced
               : Landing::AtRun;
"""
if text.count(old) != 1:
    sys.exit("apply-nx2-ordered-releases: ReportLanding anchor not found")
text = text.replace(old, new, 1)
old = """#include "video_core/nx2_delay_op_fences.h"
"""
if text.count(old) != 1:
    sys.exit("apply-nx2-ordered-releases: gpu_split include anchor not found (delay op fences first)")
text = text.replace(old, old + """#include "video_core/nx2_ordered_releases.h"
""", 1)
path.write_text(text)
print("apply-nx2-ordered-releases: applied")
