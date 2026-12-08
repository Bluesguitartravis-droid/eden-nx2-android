#!/usr/bin/env python3
"""EDEN_NX2_PRESENT_BURST: 90 presents in a row, each with what the game asked (build 362).

Bananza asks for 3 vblanks instead of 2 on ~30 % of frames at the Elder Court although Eden has
them ready in ~26 ms; neither EDEN_NX2_ORDERED_RELEASES nor present deadlines on the vsync ticks
(EDEN_NX2_VSYNC_PACING) changed that. To see what it reacts to, per present:
a  vblanks the present asks (word 12)
r  ready: previous present's return -> this frame composited (ms)
g  game: previous present's return -> this present (ms)
f  GPU fence wait in this present (ms)
s  pacing sleep (ms)
t  GPU timestamps written since the previous present (query reports with a timestamp), and the
   time between the first and the last of them (ms)
v  nx2:vi2 53 (GetRecordedTimestamps) calls since the previous present

EDEN_NX2_PRESENT_BURST=1 (live): every 30 s, 90 presents, 10 per line (NX2_PRESENT_BURST)."""
from pathlib import Path
import sys

root = Path(sys.argv[1]).resolve() / "src"
header = root / "video_core/nx2_timestamp_trace.h"
if header.exists():
    print("apply-nx2-present-burst: already applied")
    sys.exit(0)


def replace(path, old, new, count=1):
    text = path.read_text()
    if text.count(old) != count:
        raise SystemExit(f"apply-nx2-present-burst: {path.name}: expected {count} of {old[:70]!r}, "
                         f"found {text.count(old)}")
    path.write_text(text.replace(old, new))


header.write_text("""// SPDX-License-Identifier: GPL-3.0-or-later
// EDEN_NX2_PRESENT_BURST (scripts/apply-nx2-present-burst.py): GPU timestamps written.
#pragma once

#include <atomic>
#include <chrono>

#include "common/common_types.h"

namespace VideoCommon::Nx2TimestampTrace {
struct State {
    std::atomic<u32> count{};
    std::atomic<s64> first_ns{0}, last_ns{0};
};

inline State& Get() {
    static State state;
    return state;
}

inline void Note() {
    auto& state = Get();
    const s64 now = std::chrono::duration_cast<std::chrono::nanoseconds>(
                        std::chrono::steady_clock::now().time_since_epoch())
                        .count();
    state.count.fetch_add(1, std::memory_order_relaxed);
    s64 none = 0;
    state.first_ns.compare_exchange_strong(none, now, std::memory_order_relaxed);
    state.last_ns.store(now, std::memory_order_relaxed);
}

struct Taken {
    u32 count;
    float span_ms;
};

inline Taken Take() {
    auto& state = Get();
    const u32 count = state.count.exchange(0, std::memory_order_relaxed);
    const s64 first = state.first_ns.exchange(0, std::memory_order_relaxed);
    const s64 last = state.last_ns.exchange(0, std::memory_order_relaxed);
    return {count, count > 1 && last > first ? static_cast<float>(last - first) / 1e6f : 0.0f};
}
} // namespace VideoCommon::Nx2TimestampTrace
""")

qc = root / "video_core/query_cache/query_cache.h"
replace(qc, """            u64 timestamp = impl->gpu.GetTicks();
            if (op_pointer_timestamp != nullptr) {""", """            u64 timestamp = impl->gpu.GetTicks();
            VideoCommon::Nx2TimestampTrace::Note();
            if (op_pointer_timestamp != nullptr) {""")
replace(qc, """        const u64 timestamp = impl->gpu.GetTicks();
""", """        const u64 timestamp = impl->gpu.GetTicks();
        VideoCommon::Nx2TimestampTrace::Note();
""")
qtext = qc.read_text()
first_include = qtext.index("#include")
qc.write_text(qtext[:first_include] + '#include "video_core/nx2_timestamp_trace.h"\n' +
              qtext[first_include:])

gsv = root / "core/hle/service/nx2_gsv.h"
replace(gsv, """#include "video_core/nx2_live_switch.h"
""", """#include "video_core/nx2_live_switch.h"
#include "video_core/nx2_timestamp_trace.h"
""")
replace(gsv, """    void GetRecordedTimestamps(HLERequestContext& ctx) {
        const auto* w = ctx.CommandBuffer();
""", """    void GetRecordedTimestamps(HLERequestContext& ctx) {
        const auto* w = ctx.CommandBuffer();
        ++m_recorded_reads;
""")
replace(gsv, """    /// NX2_FRAME_WORK (scripts/apply-nx2-frame-work.py): per present, in ms.""", """    /// EDEN_NX2_PRESENT_BURST (scripts/apply-nx2-present-burst.py).
    u32 m_recorded_reads{};
    struct PresentBurst {
        std::chrono::steady_clock::time_point last_paced{}, next_burst{};
        u32 left{}, index{};
        std::string line;
    } m_burst;

    void NotePresentBurst(std::chrono::steady_clock::time_point entered,
                          std::chrono::steady_clock::time_point waited,
                          std::chrono::steady_clock::time_point composited,
                          std::chrono::steady_clock::time_point paced, u32 asked) {
        using Clock = std::chrono::steady_clock;
        static std::atomic<s64> checked{-1};
        static std::atomic<bool> on{false};
        const s64 second = std::chrono::duration_cast<std::chrono::seconds>(
                               Clock::now().time_since_epoch())
                               .count();
        if (checked.exchange(second, std::memory_order_relaxed) != second) {
            on.store(VideoCommon::Nx2LiveSwitch("EDEN_NX2_PRESENT_BURST") == "1",
                     std::memory_order_relaxed);
        }
        auto& burst = m_burst;
        const auto timestamps = VideoCommon::Nx2TimestampTrace::Take();
        const u32 reads = std::exchange(m_recorded_reads, 0U);
        const Clock::time_point last = std::exchange(burst.last_paced, paced);
        if (!on.load(std::memory_order_relaxed) || last == Clock::time_point{}) {
            burst.left = 0;
            return;
        }
        if (burst.left == 0) {
            if (paced < burst.next_burst) {
                return;
            }
            burst.left = 90;
            burst.index = 0;
            burst.next_burst = paced + std::chrono::seconds{30};
            burst.line.clear();
        }
        const auto ms = [](Clock::duration duration) {
            return std::chrono::duration<float, std::milli>(duration).count();
        };
        burst.line += fmt::format(" | a{} r{:.1f} g{:.1f} f{:.1f} s{:.1f} t{}/{:.1f} v{}", asked,
                                  ms(composited - last), ms(entered - last), ms(waited - entered),
                                  ms(paced - composited), timestamps.count, timestamps.span_ms,
                                  reads);
        ++burst.index;
        --burst.left;
        if (burst.index % 10 == 0 || burst.left == 0) {
            LOG_INFO(Service, "NX2_PRESENT_BURST {}{}", burst.index, burst.line);
            burst.line.clear();
        }
    }

    /// NX2_FRAME_WORK (scripts/apply-nx2-frame-work.py): per present, in ms.""")
replace(gsv, """        NoteVsyncPhase(paced, std::clamp<u32>(w[12] >> 16, 1, 4));
""", """        NoteVsyncPhase(paced, std::clamp<u32>(w[12] >> 16, 1, 4));
        NotePresentBurst(entered, waited, composited, paced, w[12] >> 16);
""")
print("apply-nx2-present-burst: applied")
