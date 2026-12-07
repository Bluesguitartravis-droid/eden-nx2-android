#!/usr/bin/env python3
"""EDEN_NX2_DRAW_LIST_COPY=1: command lists on draw-written pages read from a host GPU copy (build 355).

Donkey Kong Bananza (Dec 6 night, EDEN_NX2_CMDPAGE_DIAG): ~45 command list entries a second are
on pages a draw wrote (140 such pages, ~87,000 draw writes a second to them). Dispatch- and
copy-written list pages get a host copy right after their writer (BufferCache::Nx2CopyListPages)
and the front reads that or waits for its tick without blocking other channels. Draw-written
pages get none: Nx2ReadListCopy answers Unknown and the front drains the split and flushes every
stale draw-written page (DmaPusher::FlushGpuWrittenCommands, Nx2FlushListPages: a download and a
wait for the GPU), 160-175 ms a second, about a third of the front's waits.

With the switch the front, past the sync, has the back (at the list's place) record a copy of
the page and submit it, then waits for that copy's tick like a dispatch-written list (Pending).
355 copied only the page asked for: ~970 copies a second, each a GPU round trip for its channel,
20.7 fps against 27 off. 356 copies every stale draw-written page at once, as the flush writes
them all out. Read live (about once a second). NX2_DRAW_LIST_COPY every 10 s: copies made, entries that waited
for one, pages that were not draw-written."""
from pathlib import Path
import sys

root = Path(sys.argv[1]).resolve() / "src/video_core"

def patch(rel, pairs, marker):
    path = root / rel
    text = path.read_text()
    if marker in text:
        return
    for old, new in pairs:
        if text.count(old) != 1:
            sys.exit(f"apply-nx2-draw-list-copy: anchor not found in {rel}: {old[:70]!r}")
        text = text.replace(old, new, 1)
    path.write_text(text)

# Buffer cache: ask for a copy of one draw-written list page.
patch("buffer_cache/buffer_cache_base.h", [(
    "    bool Nx2CopyListPages(u64 tick);\n",
    "    bool Nx2CopyListPages(u64 tick);\n"
    "    /// NX2 draw list copy: asks for a copy of a draw-written command list page whose words no\n"
    "    /// copy holds (Nx2CopyListPages records it). False for other pages.\n"
    "    bool Nx2RequestDrawListCopy(DAddr page);\n")], "Nx2RequestDrawListCopy")

patch("buffer_cache/buffer_cache.h", [(
    """template <class P>
void BufferCache<P>::Nx2NoteListSynced(DAddr page) {""",
    """template <class P>
bool BufferCache<P>::Nx2RequestDrawListCopy(DAddr page) {
    // NX2 draw list copy (scripts/apply-nx2-draw-list-copy.py)
    if constexpr (IS_OPENGL) {
        return false;
    } else {
        // Every draw-written page no copy or guest memory holds is copied, as
        // Nx2FlushListPages writes them all out: the lists after this one then find theirs.
        boost::container::small_vector<DAddr, 64> stale;
        bool asked = false;
        {
            std::scoped_lock lock{nx2_list_mutex};
            for (const auto& [addr, entry] : nx2_list_pages) {
                if (!entry.draw_written || entry.synced_writes == entry.writes ||
                    (entry.copy && entry.copy_writes == entry.writes)) {
                    continue;
                }
                stale.push_back(addr);
                asked = asked || addr == page;
            }
        }
        if (!asked) {
            return false;
        }
        constexpr DAddr page_size = DAddr{1} << Tegra::Nx2WrittenPageBits;
        for (const DAddr addr : stale) {
            const BufferId buffer_id = FindBuffer(addr, static_cast<u32>(page_size), false);
            if (buffer_id) {
                nx2_list_copy_requests.emplace_back(buffer_id, addr);
            }
        }
        return !nx2_list_copy_requests.empty();
    }
}

template <class P>
void BufferCache<P>::Nx2NoteListSynced(DAddr page) {""")], "Nx2RequestDrawListCopy")

patch("rasterizer_interface.h", [(
    "    virtual void FlushGpuWrittenCommandListPages(std::span<const DAddr> pages) {\n",
    "    /// NX2 draw list copy: the back records and submits a host copy of a draw-written command\n"
    "    /// list page. False when the page is not one (nothing recorded).\n"
    "    virtual bool Nx2CopyDrawListPage([[maybe_unused]] DAddr page) {\n"
    "        return false;\n"
    "    }\n\n"
    "    virtual void FlushGpuWrittenCommandListPages(std::span<const DAddr> pages) {\n")],
    "Nx2CopyDrawListPage")

patch("renderer_vulkan/vk_rasterizer.h", [(
    "    void FlushGpuWrittenCommandListPages(std::span<const DAddr> pages) override;\n",
    "    void FlushGpuWrittenCommandListPages(std::span<const DAddr> pages) override;\n"
    "    bool Nx2CopyDrawListPage(DAddr page) override;\n")], "Nx2CopyDrawListPage")

patch("renderer_vulkan/vk_rasterizer.cpp", [(
    "void RasterizerVulkan::FlushGpuWrittenCommandListPages(std::span<const DAddr> pages) {\n",
    """bool RasterizerVulkan::Nx2CopyDrawListPage(DAddr page) {
    // NX2 draw list copy (scripts/apply-nx2-draw-list-copy.py): at the list's place the back ran
    // every draw that wrote the page; the copy holds its words once its tick is done.
    RENDER_LEND_RESULT(Nx2CopyDrawListPage(page))
    std::scoped_lock lock{buffer_cache.mutex};
    if (!buffer_cache.Nx2RequestDrawListCopy(page)) {
        return false;
    }
    if (!buffer_cache.Nx2CopyListPages(scheduler.CurrentTick())) {
        return false;
    }
    scheduler.Flush();
    return true;
}

void RasterizerVulkan::FlushGpuWrittenCommandListPages(std::span<const DAddr> pages) {
""")], "Nx2CopyDrawListPage(DAddr page) {")

patch("dma_pusher.cpp", [(
    """        if (where == GpuWrittenList::Unknown) {
            return false;
        }
        if (where == GpuWrittenList::Synced) {
            memory_manager.ReadBlockUnsafe(chunk, part.data(), part.size());
        }""",
    """        if (where == GpuWrittenList::Unknown && pending != nullptr && split.Active() &&
            Nx2DrawListCopy::Enabled()) {
            // NX2 draw list copy (scripts/apply-nx2-draw-list-copy.py): a page a draw wrote has no
            // copy. Past the sync, the back records one at the list's place and submits it; the
            // channel waits for its tick as for a dispatch-written list.
            if (!past_sync) {
                split.WaitForSync();
                past_sync = true;
            }
            bool copied = false;
            const DAddr page = *device & ~DAddr{0xfff};
            split.Run([rasterizer_ = rasterizer, page, copied_ = &copied] {
                *copied_ = rasterizer_->Nx2CopyDrawListPage(page);
            }, VideoCommon::DrainSite::ListFlush);
            if (copied) {
                u64 tick = 0;
                where = rasterizer->ReadGpuWrittenCommandList(*device, part, true, &tick);
                Nx2DrawListCopy::Count(where == GpuWrittenList::Pending ? 1 : 0);
                if (where == GpuWrittenList::Pending) {
                    pending_list_tick = tick;
                    *pending = true;
                    return false;
                }
            } else {
                Nx2DrawListCopy::Count(2);
            }
        }
        if (where == GpuWrittenList::Unknown) {
            return false;
        }
        if (where == GpuWrittenList::Synced) {
            memory_manager.ReadBlockUnsafe(chunk, part.data(), part.size());
        }"""), (
    "bool DmaPusher::IsGpuWrittenCommands(GPUVAddr address, size_t size) {\n",
    """namespace Nx2DrawListCopy {
// NX2 draw list copy (scripts/apply-nx2-draw-list-copy.py)
bool Enabled() {
    static std::atomic<s64> checked{-1};
    static std::atomic<bool> on{false};
    const s64 now = std::chrono::duration_cast<std::chrono::seconds>(
                        std::chrono::steady_clock::now().time_since_epoch())
                        .count();
    if (checked.exchange(now, std::memory_order_relaxed) != now) {
        on.store(VideoCommon::Nx2LiveSwitch("EDEN_NX2_DRAW_LIST_COPY") == "1",
                 std::memory_order_relaxed);
    }
    return on.load(std::memory_order_relaxed);
}

/// 0: copied, read at once; 1: copied, the channel waits for it; 2: not a draw-written page.
void Count(int what) {
    static std::array<std::atomic<u64>, 3> counts{};
    static std::atomic<s64> reported_at{};
    counts[static_cast<size_t>(what)].fetch_add(1, std::memory_order_relaxed);
    const s64 now = std::chrono::duration_cast<std::chrono::seconds>(
                        std::chrono::steady_clock::now().time_since_epoch())
                        .count();
    s64 last = reported_at.load(std::memory_order_relaxed);
    if (now - last >= 10 &&
        reported_at.compare_exchange_strong(last, now, std::memory_order_relaxed)) {
        LOG_INFO(HW_GPU,
                 "NX2_DRAW_LIST_COPY 10 s: {} copies read at once, {} waited for, {} pages not "
                 "draw-written",
                 counts[0].exchange(0), counts[1].exchange(0), counts[2].exchange(0));
    }
}
} // namespace Nx2DrawListCopy

bool DmaPusher::IsGpuWrittenCommands(GPUVAddr address, size_t size) {
""")], "NX2 draw list copy")

text = (root / "dma_pusher.cpp").read_text()
if '#include "video_core/nx2_live_switch.h"' not in text:
    first = text.index("#include")
    text = text[:first] + '#include "video_core/nx2_live_switch.h"\n' + text[first:]
for header in ("<array>", "<atomic>", "<chrono>"):
    if f"#include {header}" not in text:
        first = text.index("#include")
        text = text[:first] + f"#include {header}\n" + text[first:]
(root / "dma_pusher.cpp").write_text(text)
print("apply-nx2-draw-list-copy: applied")
