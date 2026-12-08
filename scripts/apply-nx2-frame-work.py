#!/usr/bin/env python3
"""NX2_FRAME_WORK: how long each frame really takes, before the wait for the screen (build 360).

Frames are shown at the emulated vblank: 33 or 50 ms at 30 fps. A frame that needs 32 ms shows at
33, one that needs 34 ms at 50. So NX2_FRAMES jumps between a locked 30 and ~26 fps for a few
percent of work, and an A/B can read "no change" or "+4 fps" for the same real gain.

At each nx2:vi2 present, on the present thread, always on (a few timestamps a frame):
- ready: from the previous present's return (the game got its frame back) until this frame is
  composited (its fence reached). Not rounded to a vblank: what the frame cost.
- game: from that return until the game presents again (its CPU side).
- gpu: from the present's entry until its fence is reached (Eden's GPU side still to finish).
Every 10 s: NX2_FRAME_WORK with p50 / p90 / p99 and the mean of each, the fps the mean ready time
would give unpaced, the vblank target and how many frames missed it."""
from pathlib import Path
import sys

path = Path(sys.argv[1]).resolve() / "src/core/hle/service/nx2_gsv.h"
text = path.read_text()
if "NX2_FRAME_WORK" in text:
    print("apply-nx2-frame-work: already applied")
    sys.exit(0)


def replace(old, new):
    global text
    if text.count(old) != 1:
        raise SystemExit(f"apply-nx2-frame-work: expected 1 of {old[:60]!r}, found {text.count(old)}")
    text = text.replace(old, new)


replace("""    } m_fence_trace;
""", """    } m_fence_trace;

    /// NX2_FRAME_WORK (scripts/apply-nx2-frame-work.py): per present, in ms.
    struct FrameWork {
        std::chrono::steady_clock::time_point last_paced{}, window_start{};
        std::vector<float> ready, game, gpu;
        float target_ms{};
        u32 over{};
    } m_frame_work;

    void NoteFrameWork(std::chrono::steady_clock::time_point entered,
                       std::chrono::steady_clock::time_point waited,
                       std::chrono::steady_clock::time_point composited,
                       std::chrono::steady_clock::time_point paced,
                       const std::optional<PresentPacing>& pacing) {
        using Clock = std::chrono::steady_clock;
        auto& work = m_frame_work;
        const auto ms = [](Clock::duration duration) {
            return std::chrono::duration<float, std::milli>(duration).count();
        };
        if (work.last_paced != Clock::time_point{} && entered >= work.last_paced) {
            const float ready = ms(composited - work.last_paced);
            // Not across a load or a pause.
            if (ready < 1000.0f) {
                work.ready.push_back(ready);
                work.game.push_back(ms(entered - work.last_paced));
                work.gpu.push_back(ms(waited - entered));
                if (pacing) {
                    work.target_ms = ms(pacing->interval);
                    work.over += ready > work.target_ms ? 1 : 0;
                }
            }
        }
        work.last_paced = paced;
        if (work.window_start == Clock::time_point{}) {
            work.window_start = paced;
        }
        if (paced - work.window_start < std::chrono::seconds{10}) {
            return;
        }
        work.window_start = paced;
        if (work.ready.empty()) {
            return;
        }
        struct Summary {
            float p50, p90, p99, mean;
        };
        const auto summarize = [](std::vector<float>& values) {
            std::ranges::sort(values);
            const auto at = [&values](double fraction) {
                return values[std::min(values.size() - 1,
                                       static_cast<size_t>(fraction * values.size()))];
            };
            double sum = 0;
            for (const float value : values) {
                sum += value;
            }
            return Summary{at(0.5), at(0.9), at(0.99), static_cast<float>(sum / values.size())};
        };
        const size_t frames = work.ready.size();
        const Summary ready = summarize(work.ready);
        const Summary game = summarize(work.game);
        const Summary gpu = summarize(work.gpu);
        LOG_INFO(Service,
                 "NX2_FRAME_WORK 10 s: {} frames, ready ms p50 {:.1f} p90 {:.1f} p99 {:.1f} mean "
                 "{:.1f} (unpaced {:.1f} fps); game ms p50 {:.1f} p90 {:.1f} mean {:.1f}; GPU "
                 "fence ms p50 {:.1f} p90 {:.1f} mean {:.1f}; vblank target {:.1f} ms, {} frames "
                 "over it",
                 frames, ready.p50, ready.p90, ready.p99, ready.mean,
                 ready.mean > 0 ? 1000.0f / ready.mean : 0.0f, game.p50, game.p90, game.mean,
                 gpu.p50, gpu.p90, gpu.mean, work.target_ms, work.over);
        work.ready.clear();
        work.game.clear();
        work.gpu.clear();
        work.over = 0;
    }
""")
replace("""        const auto paced = std::chrono::steady_clock::now();
""", """        const auto paced = std::chrono::steady_clock::now();
        NoteFrameWork(entered, waited, composited, paced, pacing);
""")
path.write_text(text)
print("apply-nx2-frame-work: applied")
