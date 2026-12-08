#!/usr/bin/env python3
"""EDEN_NX2_VSYNC_PACING: present deadlines on the vsync timer's ticks (build 361).

A locked game counts nx2:vi2 vsync events to time itself (StartVsyncTimer: a fixed 60 Hz
CoreTiming event). The present pacer (Nx2PresentPacer) holds each present until the previous
deadline plus the swap interval, on a grid anchored at whatever time it last re-anchored, with no
relation to those ticks. At the Elder Court, Bananza had its frames ready in ~26 ms (NX2_FRAME_WORK)
yet asked for 3 vblanks instead of 2 on ~22 % of frames (1,356-1,387 vblanks per 600 presents),
with or without EDEN_NX2_ORDERED_RELEASES. A present that returns just after a tick leaves the
game waiting for the next one: it counts 3 vblanks for that frame.

Always: the steady time of each vsync timer tick; NX2_VSYNC_PHASE every 10 s, where presents
returned within the vblank (four 4.2 ms quarters after the tick) and how many of the presents
after each asked for more than 2 vblanks.

EDEN_NX2_VSYNC_PACING=<margin in us> (live; 0 or unset: off): each deadline moves to the nearest
tick minus the margin, and the pacer keeps that grid, so presents return just before a tick."""
from pathlib import Path
import sys

path = Path(sys.argv[1]).resolve() / "src/core/hle/service/nx2_gsv.h"
text = path.read_text()
if "NX2_VSYNC_PHASE" in text:
    print("apply-nx2-vsync-pacing: already applied")
    sys.exit(0)


def replace(old, new, count=1):
    global text
    if text.count(old) != count:
        raise SystemExit(f"apply-nx2-vsync-pacing: expected {count} of {old[:70]!r}, found "
                         f"{text.count(old)}")
    text = text.replace(old, new)


replace("""#include "video_core/gpu_split.h"
""", """#include "video_core/gpu_split.h"
#include "video_core/nx2_live_switch.h"
""")

# The tick times.
replace("""        std::atomic<u64> trace_present{};
    };
    std::shared_ptr<VsyncState> m_vsync = std::make_shared<VsyncState>();""", """        std::atomic<u64> trace_present{};
        /// NX2 vsync pacing: steady time of the timer's last tick (0 before the first) and its
        /// period.
        std::atomic<std::chrono::steady_clock::rep> last_tick{0};
        std::atomic<s64> period_ns{0};
    };
    std::shared_ptr<VsyncState> m_vsync = std::make_shared<VsyncState>();""")
replace("""                    VideoCore::HostVsync::TimerTick(vsync_state.get(), VblankInterval, [&] {""",
        """                    vsync_state->period_ns.store(VblankInterval.count(),
                                                 std::memory_order_relaxed);
                    vsync_state->last_tick.store(
                        std::chrono::steady_clock::now().time_since_epoch().count(),
                        std::memory_order_release);
                    VideoCore::HostVsync::TimerTick(vsync_state.get(), VblankInterval, [&] {""")

# The pacer keeps a deadline it is given.
pacer = Path(sys.argv[1]).resolve() / "src/core/hle/service/nx2_present_pacer.h"
ptext = pacer.read_text()
old = """private:
    std::optional<Clock::time_point> last_deadline;
};"""
if ptext.count(old) != 1:
    raise SystemExit("apply-nx2-vsync-pacing: nx2_present_pacer.h anchor")
pacer.write_text(ptext.replace(old, """    /// NX2 vsync pacing: the deadline just returned moved to `deadline`; the next one follows it.
    void Rebase(Clock::time_point deadline) {
        last_deadline = deadline;
    }

private:
    std::optional<Clock::time_point> last_deadline;
};"""))

# Alignment and the phase statistics.
replace("""    /// NX2_FRAME_WORK (scripts/apply-nx2-frame-work.py): per present, in ms.""", """    /// NX2 vsync pacing (scripts/apply-nx2-vsync-pacing.py): with EDEN_NX2_VSYNC_PACING, the
    /// deadline moves to the nearest vsync timer tick minus the margin, and the pacer keeps it.
    void AlignToVsync(Nx2PresentPacer& pacer, Nx2PresentPacer::Step& step) {
        using Clock = std::chrono::steady_clock;
        static std::atomic<s64> checked{-1};
        static std::atomic<s64> margin_us{0};
        const s64 second = std::chrono::duration_cast<std::chrono::seconds>(
                               Clock::now().time_since_epoch())
                               .count();
        if (checked.exchange(second, std::memory_order_relaxed) != second) {
            const std::string value = VideoCommon::Nx2LiveSwitch("EDEN_NX2_VSYNC_PACING");
            margin_us.store(std::strtoll(value.c_str(), nullptr, 10), std::memory_order_relaxed);
        }
        const s64 margin = margin_us.load(std::memory_order_relaxed) * 1000;
        const auto tick = m_vsync->last_tick.load(std::memory_order_acquire);
        const s64 period = m_vsync->period_ns.load(std::memory_order_relaxed);
        if (margin <= 0 || tick == 0 || period <= 0 || margin >= period) {
            return;
        }
        const s64 target = step.deadline.time_since_epoch().count() + margin - tick;
        // Nearest tick (rounded division, floor for negatives).
        const s64 half = period / 2;
        const s64 k = target >= -half ? (target + half) / period : -((-target + half) / period);
        const Clock::time_point aligned{Clock::duration{tick + k * period - margin}};
        ++m_vsync_aligned;
        m_vsync_shift_us += std::chrono::duration_cast<std::chrono::microseconds>(
                                aligned - step.deadline)
                                .count();
        step.deadline = aligned;
        pacer.Rebase(aligned);
    }
    u64 m_vsync_aligned{};
    s64 m_vsync_shift_us{};

    /// Where presents return within the vblank, and what the next present asks.
    struct VsyncPhase {
        std::array<u32, 4> presents{}, asked_more{};
        int previous_quarter{-1};
        std::chrono::steady_clock::time_point window_start{};
    } m_vsync_phase;

    void NoteVsyncPhase(std::chrono::steady_clock::time_point paced, u32 asked_vblanks) {
        auto& phase = m_vsync_phase;
        if (phase.previous_quarter >= 0) {
            ++phase.presents[phase.previous_quarter];
            phase.asked_more[phase.previous_quarter] += asked_vblanks > 2 ? 1 : 0;
        }
        phase.previous_quarter = -1;
        const auto tick = m_vsync->last_tick.load(std::memory_order_acquire);
        const s64 period = m_vsync->period_ns.load(std::memory_order_relaxed);
        if (tick != 0 && period > 0) {
            s64 offset = (paced.time_since_epoch().count() - tick) % period;
            if (offset < 0) {
                offset += period;
            }
            phase.previous_quarter = static_cast<int>(std::min<s64>(3, offset * 4 / period));
        }
        if (phase.window_start == std::chrono::steady_clock::time_point{}) {
            phase.window_start = paced;
        }
        if (paced - phase.window_start < std::chrono::seconds{10}) {
            return;
        }
        phase.window_start = paced;
        LOG_INFO(Service,
                 "NX2_VSYNC_PHASE 10 s: presents returned in each quarter of the vblank after the "
                 "tick (asked more than 2 vblanks next): {} ({}), {} ({}), {} ({}), {} ({}); "
                 "{} deadlines aligned, mean shift {} us",
                 phase.presents[0], phase.asked_more[0], phase.presents[1], phase.asked_more[1],
                 phase.presents[2], phase.asked_more[2], phase.presents[3], phase.asked_more[3],
                 m_vsync_aligned,
                 m_vsync_aligned != 0 ? m_vsync_shift_us / static_cast<s64>(m_vsync_aligned) : 0);
        phase.presents = {};
        phase.asked_more = {};
        m_vsync_aligned = 0;
        m_vsync_shift_us = 0;
    }

    /// NX2_FRAME_WORK (scripts/apply-nx2-frame-work.py): per present, in ms.""")
replace("""        NoteFrameWork(entered, waited, composited, paced, pacing);
""", """        NoteFrameWork(entered, waited, composited, paced, pacing);
        NoteVsyncPhase(paced, std::clamp<u32>(w[12] >> 16, 1, 4));
""")
replace("""            const auto step = pacer.Advance(now, pacing->interval);
            wait = std::chrono::duration_cast<std::chrono::nanoseconds>(step.deadline - now);""",
        """            auto step = pacer.Advance(now, pacing->interval);
            AlignToVsync(pacer, step);
            wait = std::chrono::duration_cast<std::chrono::nanoseconds>(
                (std::max)(step.deadline, now) - now);""")
replace("""        const auto step = m_present_pacer.Advance(now, pacing->interval);
""", """        auto step = m_present_pacer.Advance(now, pacing->interval);
        AlignToVsync(m_present_pacer, step);
""")
path.write_text(text)
print("apply-nx2-vsync-pacing: applied")
