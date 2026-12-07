#!/usr/bin/env python3
"""EDEN_NX2_OCARINA_CUT: reset the upscaler's history on a camera cut (build 354).

Dec 6 evening, Jabu-Jabu cutscenes (Travis): after a cut a dark giant Ruto head from the previous
shot stayed over the background, and some cuts blew the picture out white with blocky noise for
about a second (also the cyan Link in the Great Fairy cutscene, Dec 6 01:50). The replaced
upscaler resets its history only when frames are not consecutive or the game's previous
view-projection is not the one it last saw. A cut keeps both, so FSR reprojects the old shot.

The switch is the relative change of the view-projection between frames (sum of |current -
previous| over sum of |previous|) above which a frame counts as a cut: default 0.3, 0 turns it
off. Read live. Each cut is logged with its change; every 10 s NX2_OCARINA_CUT logs the largest
change seen that was not a cut, to set the threshold."""
from pathlib import Path
import sys

path = Path(sys.argv[1]).resolve() / "src/video_core/renderer_vulkan/vk_ocarina_camera_motion.cpp"
text = path.read_text()
if "NX2 ocarina cut" in text:
    print("apply-nx2-ocarina-cut: already applied")
    sys.exit(0)

old = """    const bool reset = !state.last_frame || frame != *state.last_frame + 1 ||
                       !std::ranges::equal(previous, state.last_view_projection,
                                           [](f32 a, f32 b) { return std::abs(a - b) < 0.001f; });
"""
new = """    bool reset = !state.last_frame || frame != *state.last_frame + 1 ||
                 !std::ranges::equal(previous, state.last_view_projection,
                                     [](f32 a, f32 b) { return std::abs(a - b) < 0.001f; });
    {
        // NX2 ocarina cut (scripts/apply-nx2-ocarina-cut.py): a camera cut keeps the frames and
        // matrices consecutive, so measure how far the view-projection moved.
        static std::atomic<s64> checked{-1};
        static std::atomic<f32> threshold{0.3f};
        static f32 largest_kept{};
        static s64 reported_at{};
        const s64 now = std::chrono::duration_cast<std::chrono::seconds>(
                            std::chrono::steady_clock::now().time_since_epoch())
                            .count();
        if (checked.exchange(now, std::memory_order_relaxed) != now) {
            const std::string value = VideoCommon::Nx2LiveSwitch("EDEN_NX2_OCARINA_CUT");
            threshold.store(value.empty() ? 0.3f : std::strtof(value.c_str(), nullptr),
                            std::memory_order_relaxed);
        }
        f32 moved{};
        f32 size{};
        for (size_t i = 0; i < current.size(); ++i) {
            moved += std::abs(current[i] - previous[i]);
            size += std::abs(previous[i]);
        }
        const f32 change = size > 0.0f ? moved / size : 0.0f;
        const f32 limit = threshold.load(std::memory_order_relaxed);
        if (!reset && limit > 0.0f && std::isfinite(change) && change > limit) {
            reset = true;
            LOG_INFO(Render_Vulkan, "NX2_OCARINA_CUT frame={} change={:.3f} (threshold {:.3f})",
                     frame, change, limit);
        } else if (std::isfinite(change)) {
            largest_kept = std::max(largest_kept, change);
        }
        if (now - reported_at >= 10) {
            reported_at = now;
            LOG_INFO(Render_Vulkan, "NX2_OCARINA_CUT 10 s: largest change kept {:.3f}",
                     largest_kept);
            largest_kept = 0.0f;
        }
    }
"""
if text.count(old) != 1:
    sys.exit("apply-nx2-ocarina-cut: reset anchor not found")
text = text.replace(old, new, 1)
if "#include <atomic>" not in text:
    text = text.replace("#include <algorithm>\n", "#include <algorithm>\n#include <atomic>\n", 1)
if "#include <string>" not in text:
    text = text.replace("#include <algorithm>\n", "#include <algorithm>\n#include <string>\n", 1)
path.write_text(text)
print("apply-nx2-ocarina-cut: applied")
