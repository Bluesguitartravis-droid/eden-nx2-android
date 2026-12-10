#!/usr/bin/env python3
"""EDEN_NX2_UPLOAD_AFTER_PRIOR (build 338; live, 1 = on, default off) and NX2_UPLOAD_REORDER counts.

Castle Town, Dec 4 (337, EDEN_NX2_PROFILE=1): ~8,000 Vulkan render passes a second (~330 a
frame, ~150 of them with 1-9 draws). The top cause, 3,115 a second, is a buffer upload that may
not run ahead in the submission's upload command buffer (vk_buffer_cache.cpp CopyBuffer ->
OutsideRenderPass) because the destination range was used before. That use tracking is reset only
once the host GPU has *completed* the buffer's last use (TickFrame), so a buffer used every frame
never resets and its uploads always end the render pass.

With the switch, an upload into a used range goes to the upload command buffer anyway when the
buffer's last use went into a submission already made: a barrier (all earlier work -> transfer)
before the copy orders it after those uses. Uploads into ranges used in the submission being
recorded keep the old in-order path. Every 10 s (switch set or profile on) NX2_UPLOAD_REORDER
counts: free ranges, taken after an earlier submission, kept (used in this submission), kept
(use not mapped yet)."""
from pathlib import Path
import sys

root = Path(sys.argv[1]).resolve() / "src/video_core/renderer_vulkan"
arena_h = root / "vk_buffer_arena.h"
arena_cpp = root / "vk_buffer_arena.cpp"
cache_h = root / "vk_buffer_cache.h"
cache_cpp = root / "vk_buffer_cache.cpp"

text = cache_cpp.read_text()
if "EDEN_NX2_UPLOAD_AFTER_PRIOR" in text:
    print("apply-nx2-upload-after-prior: already applied")
    sys.exit(0)


def sub(path, text, old, new, what):
    if text.count(old) != 1:
        sys.exit(f"apply-nx2-upload-after-prior: {what} anchor found {text.count(old)} times")
    return text.replace(old, new, 1)


# Arena: a copy mode for the upload command buffer behind a barrier.
h = arena_h.read_text()
h = sub(arena_h, h, "enum class CopyMode : u8 { Plain, Batched, UploadBuffer };",
        "enum class CopyMode : u8 { Plain, Batched, UploadBuffer, UploadBufferAfterPrior };",
        "CopyMode")
arena_h.write_text(h)

c = arena_cpp.read_text()
c = sub(arena_cpp, c, """    if (body.mode == CopyMode::UploadBuffer) {
        scheduler.RecordWithUploadBuffer(""", """    if (body.mode == CopyMode::UploadBufferAfterPrior) {
        // NX2 upload after prior (scripts/apply-nx2-upload-after-prior.py): the range was used by
        // submissions already made; their work comes first.
        scheduler.RecordWithUploadBuffer(
            [src = body.src, dst = body.dst, copies = std::move(copies)](
                vk::CommandBuffer, vk::CommandBuffer upload_cmdbuf) {
                static constexpr VkMemoryBarrier AFTER_PRIOR{
                    .sType = VK_STRUCTURE_TYPE_MEMORY_BARRIER,
                    .pNext = nullptr,
                    .srcAccessMask = VK_ACCESS_MEMORY_WRITE_BIT,
                    .dstAccessMask = VK_ACCESS_TRANSFER_WRITE_BIT,
                };
                upload_cmdbuf.PipelineBarrier(VK_PIPELINE_STAGE_ALL_COMMANDS_BIT,
                                              VK_PIPELINE_STAGE_TRANSFER_BIT, 0, AFTER_PRIOR);
                upload_cmdbuf.CopyBuffer(src, dst, copies);
            });
        return;
    }
    if (body.mode == CopyMode::UploadBuffer) {
        scheduler.RecordWithUploadBuffer(""", "Exec copy")
arena_cpp.write_text(c)

# Runtime: the decision and its counters.
h = cache_h.read_text()
h = sub(cache_h, h, "    BufferArena arena;\n",
        "    BufferArena arena;\n    bool nx2_after_prior{}; ///< CanReorderUpload: the copy goes behind a barrier\n",
        "arena member")
cache_h.write_text(h)

text = sub(cache_cpp, text, """    const bool can_use_upload_cmdbuf =
        std::ranges::all_of(copies, [&](const VideoCommon::BufferCopy& copy) {
            return !buffer.IsRegionUsed(copy.dst_offset, copy.size);
        });
    return can_use_upload_cmdbuf;
}
""", """    const bool can_use_upload_cmdbuf =
        std::ranges::all_of(copies, [&](const VideoCommon::BufferCopy& copy) {
            return !buffer.IsRegionUsed(copy.dst_offset, copy.size);
        });
    nx2_after_prior = false;
    // NX2 upload after prior (scripts/apply-nx2-upload-after-prior.py)
    static bool nx2_on{};
    static u32 nx2_calls{};
    static std::chrono::steady_clock::time_point nx2_checked{};
    static std::array<u64, 4> nx2_counts{};
    static std::chrono::steady_clock::time_point nx2_reported{};
    const auto now = (nx2_calls++ & 255) == 0 ? std::chrono::steady_clock::now()
                                               : std::chrono::steady_clock::time_point{};
    if (now != std::chrono::steady_clock::time_point{}) {
        if (now - nx2_checked >= std::chrono::seconds{1}) {
            nx2_checked = now;
            nx2_on = VideoCommon::Nx2LiveSwitch("EDEN_NX2_UPLOAD_AFTER_PRIOR") == "1";
        }
        if (nx2_reported == std::chrono::steady_clock::time_point{}) {
            nx2_reported = now;
        } else if (now - nx2_reported >= std::chrono::seconds{10}) {
            if (nx2_on || VideoCommon::Nx2Profile::Enabled()) {
                LOG_INFO(Render_Vulkan,
                         "NX2_UPLOAD_REORDER 10 s: {} free ranges, {} after an earlier "
                         "submission ({}), {} kept (used in this submission), {} kept (use not "
                         "mapped yet)",
                         nx2_counts[0], nx2_counts[1], nx2_on ? "taken" : "switch off",
                         nx2_counts[2], nx2_counts[3]);
            }
            nx2_counts.fill(0);
            nx2_reported = now;
        }
    }
    if (can_use_upload_cmdbuf) {
        ++nx2_counts[0];
        return true;
    }
    const std::optional<u64> used_tick = arena.TickOf(buffer.LastUsageTick());
    if (!used_tick) {
        ++nx2_counts[3];
        return false;
    }
    // Uploads recorded now go in the current tick or a later one; a smaller tick is a
    // submission already made.
    if (*used_tick >= scheduler.CurrentTick()) {
        ++nx2_counts[2];
        return false;
    }
    ++nx2_counts[1];
    if (!nx2_on) {
        return false;
    }
    nx2_after_prior = true;
    return true;
}
""", "CanReorderUpload")

text = sub(cache_cpp, text, """    const bool stream = src_buffer == UploadPool().StreamBuf();
    if (stream && can_reorder_upload) {
        arena.Copy(src_buffer, dst_buffer, span, BufferArena::CopyMode::UploadBuffer, false);
        return;
    }
""", """    const bool stream = src_buffer == UploadPool().StreamBuf();
    const bool after_prior = std::exchange(nx2_after_prior, false); // NX2 upload after prior
    if (stream && can_reorder_upload) {
        arena.Copy(src_buffer, dst_buffer, span,
                   after_prior ? BufferArena::CopyMode::UploadBufferAfterPrior
                               : BufferArena::CopyMode::UploadBuffer,
                   false);
        return;
    }
""", "CopyBuffer")

for inc in ('#include "video_core/nx2_live_switch.h"',):
    if inc not in text:
        text = sub(cache_cpp, text, '#include "video_core/nx2_profile.h"\n',
                   '#include "video_core/nx2_profile.h"\n' + inc + "\n", "include")
for inc in ("<chrono>", "<optional>", "<utility>"):
    if f"#include {inc}" not in text:
        text = sub(cache_cpp, text, "#include <array>\n", f"#include <array>\n#include {inc}\n",
                   "std include")
cache_cpp.write_text(text)
print("apply-nx2-upload-after-prior: applied")
