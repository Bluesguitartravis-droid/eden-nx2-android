#!/usr/bin/env python3
"""EDEN_NX2_LIST_INDIRECT_DRAW: GPU-written indexed draw lists become host indirect draws (build 358).

Donkey Kong Bananza's culling writes ~8,500 draws a second into its command lists as the last
five parameters of 3D macro 0xe50 (method 0xe51): index count, instance count, first index,
base vertex, base instance, VkDrawIndexedIndirectCommand's exact layout. A tagged dry run of the
macro (Nx2ListIndirect::RunTagged) shows it only forwards them: index_buffer.first, the base
vertex and instance registers and constant buffer words 0x640/0x644, then one draw per instance
with index_buffer.count, then the bases back to 0. About 45 such lists a second sit on pages
draws also wrote, and the front then drains, flushes and syncs the host GPU for each (~3.6 ms,
16 % of its time at the hub's beach). The others are read from guest memory the draws may not
have reached yet (cmdpage diag: ~8,500 a second "read without a drain, but a draw sent before it
wrote those bytes").

EDEN_NX2_LIST_INDIRECT_DRAW=1 (live): every such entry; 2: only one the old path would drain and
flush for (build 359: 1 measured 2-4 fps slower than off at a fixed hub view). The front parses such an entry from guest memory as
stand-ins with the instance count set to 1 (so the macro sends exactly one draw), after arming
the back. The back, at the list's place, turns the macro's indexed draw into an indexed indirect
draw of the entry's five words (as HLE_DrawIndexedIndirect: index buffer bound from its start
for its estimated size), which the host GPU reads where the culling wrote them. The front never
waits for the words. The constant buffer's base vertex and instance (0x640/0x644) keep the
stand-ins' values, as the registers do (both 0 in every call traced).

NX2_LIST_INDIRECT_DRAW every 10 s: entries taken, refused (shape, state, place), draws turned
indirect, armed draws that were not indexed, stand-ins with a first index or base not 0.
Needs apply-nx2-list-draw-back.py (TakeGpuWrittenDrawList, FrontPrepareListCall)."""
from pathlib import Path
import sys

root = Path(sys.argv[1]).resolve() / "src/video_core"
header = root / "nx2_list_indirect_draw.h"
if header.exists():
    print("apply-nx2-list-indirect-draw: already applied")
    sys.exit(0)


def replace(path, old, new, count=1):
    text = path.read_text()
    if text.count(old) != count:
        raise SystemExit(f"apply-nx2-list-indirect-draw: {path.name}: expected {count} of "
                         f"{old[:70]!r}, found {text.count(old)}")
    path.write_text(text.replace(old, new))


header.write_text("""// SPDX-License-Identifier: GPL-3.0-or-later
// EDEN_NX2_LIST_INDIRECT_DRAW (scripts/apply-nx2-list-indirect-draw.py)
#pragma once

#include <array>
#include <atomic>
#include <chrono>
#include <string>

#include "common/common_types.h"
#include "common/logging.h"
#include "video_core/nx2_live_switch.h"

namespace VideoCommon::Nx2ListIndirectDraw {

/// Front thread; re-read about once a second. 0 off, 1 every such entry, 2 only an entry the
/// old path would drain and flush for (a draw-written page no copy or guest memory holds).
inline u32 Mode() {
    static std::atomic<s64> checked{-1};
    static std::atomic<u32> mode{0};
    const s64 now = std::chrono::duration_cast<std::chrono::seconds>(
                        std::chrono::steady_clock::now().time_since_epoch())
                        .count();
    if (checked.exchange(now, std::memory_order_relaxed) != now) {
        const std::string value = Nx2LiveSwitch("EDEN_NX2_LIST_INDIRECT_DRAW");
        mode.store(value == "1" ? 1U : value == "2" ? 2U : 0U, std::memory_order_relaxed);
    }
    return mode.load(std::memory_order_relaxed);
}

enum Counter : size_t {
    Taken,         ///< Front: entries parsed as stand-ins, the back armed
    RefusedShape,  ///< Front: the macro does not only forward an indexed indirect draw
    RefusedState,  ///< Front: no call open with its first parameter, or replay shadow RAM
    RefusedPlace,  ///< Front: mappings, page crossing
    Drawn,         ///< Back: draws turned indirect
    NotIndexed,    ///< Back: the armed draw was not indexed (drawn as sent)
    StandInBases,  ///< Front: stand-ins with a first index or base not 0
    Count,
};

inline std::array<std::atomic<u64>, Counter::Count>& Counters() {
    static std::array<std::atomic<u64>, Counter::Count> counters{};
    return counters;
}

inline void Add(Counter counter) {
    auto& c = Counters();
    c[counter].fetch_add(1, std::memory_order_relaxed);
    static std::atomic<s64> reported_at{};
    const s64 now = std::chrono::duration_cast<std::chrono::seconds>(
                        std::chrono::steady_clock::now().time_since_epoch())
                        .count();
    s64 last = reported_at.load(std::memory_order_relaxed);
    if (now - last >= 10 &&
        reported_at.compare_exchange_strong(last, now, std::memory_order_relaxed)) {
        const auto take = [&c](Counter which) { return c[which].exchange(0); };
        LOG_INFO(HW_GPU,
                 "NX2_LIST_INDIRECT_DRAW 10 s: {} entries taken, refused {} shape {} state {} "
                 "place; {} draws indirect, {} armed draws not indexed; {} stand-ins with a "
                 "first index or base not 0",
                 take(Taken), take(RefusedShape), take(RefusedState), take(RefusedPlace),
                 take(Drawn), take(NotIndexed), take(StandInBases));
    }
}
} // namespace VideoCommon::Nx2ListIndirectDraw
""")

# --- Maxwell3D: the back's arm, the front's check of the call.
m3d_h = root / "engines/maxwell_3d.h"
replace(m3d_h, """        IndirectParams indirect_state{};
    };""", """        IndirectParams indirect_state{};
        /// EDEN_NX2_LIST_INDIRECT_DRAW: the GPU address of the five words the next indexed draw
        /// reads as an indexed indirect draw, else 0 (set by the split's back at the list's place)
        u64 nx2_indirect_words{};
    };""")
replace(m3d_h, """    void FrontListCallDone();
""", """    void FrontListCallDone();
    /// EDEN_NX2_LIST_INDIRECT_DRAW (nx2_list_indirect_draw.h), the front before it parses a
    /// GPU-written list of five words that is the rest of the open call of the macro whose data
    /// method is `method`: whether that macro only forwards them as an indexed indirect draw.
    bool FrontPrepareIndirectDraw(Core::System& system, VideoCommon::GpuSplit& split, u32 method);
""")

m3d = root / "engines/maxwell_3d.cpp"
replace(m3d, """    ListCall list_call;
""", """    ListCall list_call;
    /// EDEN_NX2_LIST_INDIRECT_DRAW: macro starts checked (FrontPrepareIndirectDraw), for the code
    /// generation `indirect_shape_generation`.
    std::vector<std::pair<u32, bool>> indirect_shapes;
    u64 indirect_shape_generation{~u64{0}};
""")
replace(m3d, """void Maxwell3D::FrontListCallDone() {""", """bool Maxwell3D::FrontPrepareIndirectDraw(Core::System& system, VideoCommon::GpuSplit& split,
                                         u32 method) {
    // NX2 list indirect draw (scripts/apply-nx2-list-indirect-draw.py)
    namespace IndirectDraw = VideoCommon::Nx2ListIndirectDraw;
    auto& fs = Front(system, split);
    if (fs.executing_macro == 0 || (method & ~1U) != fs.executing_macro ||
        fs.parameters.size() != 1 || fs.list_call.active ||
        fs.control == Regs::ShadowRamControl::Replay) {
        IndirectDraw::Add(IndirectDraw::RefusedState);
        return false;
    }
    const auto& engine = GetNativeMacroEngine();
    const auto positions = GetNativeMacroPositions();
    const u32 start =
        positions[((fs.executing_macro - MacroRegistersStart) >> 1) % positions.size()];
    if (fs.indirect_shape_generation != engine.native_code_generation) {
        fs.indirect_shapes.clear();
        fs.indirect_shape_generation = engine.native_code_generation;
    }
    auto shape = std::ranges::find(fs.indirect_shapes, start, &std::pair<u32, bool>::first);
    if (shape == fs.indirect_shapes.end()) {
        // Dry runs with the index count, first index and bases tagged and 0, 1 and 2 instances:
        // no register or data RAM read, one draw per instance with the tagged index count, and
        // the tagged words only where an indexed indirect draw puts them.
        constexpr u32 begin = 0x586;      // draw.begin
        constexpr u32 end = 0x585;        // draw.end
        constexpr u32 first = 0x5f7;      // index_buffer.first
        constexpr u32 count = 0x5f8;      // index_buffer.count
        constexpr u32 id_base = 0x446;    // vertex_id_base
        constexpr u32 base_vertex = 0x50d;
        constexpr u32 base_instance = 0x50e;
        constexpr u32 cb_offset = 0x8e3; // const_buffer.offset
        constexpr u32 cb_data0 = 0x8e4;
        constexpr u32 cb_data1 = 0x8e5;
        const u32 t_count = Nx2ListIndirect::Placeholder(0, 0);
        const u32 t_first = Nx2ListIndirect::Placeholder(0, 2);
        const u32 t_vertex = Nx2ListIndirect::Placeholder(1, 0);
        const u32 t_instance = Nx2ListIndirect::Placeholder(1, 1);
        bool forwards = true;
        std::string_view why;
        for (u32 instances = 0; instances <= 2 && forwards; ++instances) {
            const std::array<u32, 6> params{fs.parameters[0], t_count, instances,
                                            t_first,          t_vertex, t_instance};
            const std::array<u8, 6> tagged{0, 1, 0, 1, 1, 1};
            bool read_any = false;
            Nx2ListIndirect::TaggedRun run;
            std::vector<TuringMacroInterpreter::Decoded> decoded;
            Nx2ListIndirect::RunTagged(
                std::span<const u32>{engine.native_code}, start, std::span<const u32>{params},
                std::span<const u8>{tagged},
                [&read_any](u32) -> std::pair<u32, bool> {
                    read_any = true;
                    return {0U, false};
                },
                [&read_any](u32) -> std::pair<u32, bool> {
                    read_any = true;
                    return {0U, false};
                },
                decoded, run);
            if (run.status != Nx2ListIndirect::TaggedRun::Outcome::Done || read_any ||
                !run.data_ram.empty() || run.consumed != 6) {
                forwards = false;
                why = read_any ? std::string_view{"reads"} : run.why;
                break;
            }
            u32 begins = 0, ends = 0, counts = 0;
            for (const auto& emit : run.emits) {
                begins += emit.address == begin ? 1 : 0;
                ends += emit.address == end ? 1 : 0;
                if (!emit.tagged) {
                    const bool allowed = emit.address == begin || emit.address == end ||
                                         emit.address == id_base ||
                                         emit.address == base_vertex ||
                                         emit.address == base_instance ||
                                         emit.address == cb_offset || emit.address == cb_data0 ||
                                         emit.address == cb_data1;
                    if (!allowed) {
                        forwards = false;
                        why = "another method";
                    }
                    continue;
                }
                const bool placed =
                    (emit.value == t_count && emit.address == count) ||
                    (emit.value == t_first && emit.address == first) ||
                    (emit.value == t_vertex &&
                     (emit.address == id_base || emit.address == base_vertex ||
                      emit.address == cb_data0)) ||
                    (emit.value == t_instance &&
                     (emit.address == base_instance || emit.address == cb_data1));
                counts += emit.address == count ? 1 : 0;
                if (!placed) {
                    forwards = false;
                    why = "a word elsewhere";
                }
            }
            if (begins != instances || ends != instances || counts != instances) {
                forwards = false;
                why = "draws per instance";
            }
        }
        LOG_INFO(HW_GPU,
                 "Nx2 list indirect draw: 3D macro {:#x} at {:#x} {} an indexed indirect draw{}{}",
                 fs.executing_macro, start, forwards ? "only forwards" : "does not just forward",
                 forwards ? "" : ": ", why);
        fs.indirect_shapes.emplace_back(start, forwards);
        shape = fs.indirect_shapes.end() - 1;
    }
    if (!shape->second) {
        IndirectDraw::Add(IndirectDraw::RefusedShape);
        return false;
    }
    return true;
}

void Maxwell3D::FrontListCallDone() {""")
replace(m3d, """#include "video_core/gpu_split.h"
""", """#include "video_core/gpu_split.h"
#include "video_core/nx2_list_indirect_draw.h"
""")

# --- The back: the armed indexed draw reads the words as an indexed indirect draw.
dm = root / "engines/draw_manager.cpp"
replace(dm, """#include "video_core/engines/maxwell_3d.h"
""", """#include "video_core/engines/maxwell_3d.h"
#include "video_core/nx2_list_indirect_draw.h"
""")
replace(dm, """void Maxwell3D::DrawManager::ProcessDraw(Maxwell3D& maxwell3d, bool draw_indexed, u32 instance_count) {
""", """void Maxwell3D::DrawManager::ProcessDraw(Maxwell3D& maxwell3d, bool draw_indexed, u32 instance_count) {
    if (nx2_indirect_words != 0) [[unlikely]] {
        // NX2 list indirect draw (scripts/apply-nx2-list-indirect-draw.py): as
        // HLE_DrawIndexedIndirect, the index buffer from its start for its estimated size.
        namespace IndirectDraw = VideoCommon::Nx2ListIndirectDraw;
        const u64 words = std::exchange(nx2_indirect_words, 0);
        if (draw_indexed) {
            indirect_state.is_byte_count = false;
            indirect_state.is_indexed = true;
            indirect_state.include_count = false;
            indirect_state.count_start_address = 0;
            indirect_state.indirect_start_address = words;
            indirect_state.buffer_size = 5 * sizeof(u32);
            indirect_state.max_draw_counts = 1;
            indirect_state.stride = 0;
            draw_state.index_buffer.first = 0;
            draw_state.index_buffer.count = static_cast<u32>(maxwell3d.EstimateIndexBufferSize());
            maxwell3d.dirty.flags[VideoCommon::Dirty::IndexBuffer] = true;
            IndirectDraw::Add(IndirectDraw::Drawn);
            ProcessDrawIndirect(maxwell3d);
            maxwell3d.dirty.flags[VideoCommon::Dirty::IndexBuffer] = true;
            return;
        }
        IndirectDraw::Add(IndirectDraw::NotIndexed);
    }
""")

# --- The front: such an entry is parsed as stand-ins after arming the back.
dp_h = root / "dma_pusher.h"
replace(dp_h, """    bool TakeGpuWrittenDrawList(const CommandListHeader& header);
""", """    bool TakeGpuWrittenDrawList(const CommandListHeader& header);
    bool TakeGpuWrittenIndirectDraw(const CommandListHeader& header);
    bool Nx2TakeIndirectDrawWords(u32 entry_words);
""")
dp = root / "dma_pusher.cpp"
replace(dp, """#include "video_core/dma_pusher.h"
""", """#include "video_core/dma_pusher.h"
#include "video_core/nx2_list_indirect_draw.h"
""")
replace(dp, """            maxwell3d->FrontListCallDone();
        } else if (bool pending = false;""", """            maxwell3d->FrontListCallDone();
        } else if (!caches_flushed && gpu_written && TakeGpuWrittenIndirectDraw(header)) {
            // NX2 list indirect draw: the back draws from the words where they are; the front
            // parses stand-ins (one instance) that only feed the macro's register writes.
            const std::span<const CommandHeader> commands{command_headers.data(), header.size};
            command_resume_offset +=
                ProcessCommands(commands.subspan(command_resume_offset), command_resume_offset,
                                "GPU indirect draw", submitted_copy);
        } else if (bool pending = false;""")
replace(dp, """bool DmaPusher::FlushCachedCommands(GPUVAddr address, size_t size, bool live) {""", """bool DmaPusher::TakeGpuWrittenIndirectDraw(const CommandListHeader& header) {
    // NX2 list indirect draw (scripts/apply-nx2-list-indirect-draw.py): mode 1, every such entry.
    if (header.size != 5 || VideoCommon::Nx2ListIndirectDraw::Mode() != 1) {
        return false;
    }
    return Nx2TakeIndirectDrawWords(static_cast<u32>(header.size));
}

bool DmaPusher::Nx2TakeIndirectDrawWords(u32 entry_words) {
    namespace IndirectDraw = VideoCommon::Nx2ListIndirectDraw;
    constexpr u32 count = 5;
    if (entry_words != count || dma_state.method_count != count ||
        dma_state.method < MacroRegistersStart || (dma_state.method & 1) == 0 ||
        subchannels[dma_state.subchannel] == nullptr ||
        subchannel_type[dma_state.subchannel] != Engines::EngineTypes::Maxwell3D) {
        return false;
    }
    auto& split = VideoCommon::GpuSplit::Get();
    if (rasterizer == nullptr || command_resume_offset != 0 || !split.Active() ||
        !split.FrontMacros() || split.Nx2HasRenderFollower()) {
        return false;
    }
    auto* const maxwell3d = static_cast<Engines::Maxwell3D*>(subchannels[dma_state.subchannel]);
    if (!maxwell3d->GetNativeMacroEngine().native_turing) {
        return false;
    }
    const GPUVAddr address = dma_state.dma_get;
    const u64 bytes = u64{count} * sizeof(u32);
    const auto device = memory_manager.GpuToCpuAddress(address);
    const auto last = memory_manager.GpuToCpuAddress(address + bytes - 1);
    if (!split.Ran(split.LastMappingChange()) || !device || !last ||
        *last != *device + bytes - 1 || (*device & 0xfff) + bytes > 0x1000 ||
        !Tegra::Nx2IsGpuWritten(*device)) {
        IndirectDraw::Add(IndirectDraw::RefusedPlace);
        return false;
    }
    if (!maxwell3d->FrontPrepareIndirectDraw(system, split, dma_state.method)) {
        return false;
    }
    command_headers.resize_destructive(count);
    memory_manager.ReadBlockUnsafe(address, command_headers.data(), bytes);
    if (command_headers[2].argument != 0 || command_headers[3].argument != 0 ||
        command_headers[4].argument != 0) {
        IndirectDraw::Add(IndirectDraw::StandInBases);
    }
    // One instance: the macro then sends exactly one draw, the one the back turns indirect.
    command_headers[1].argument = 1;
    split.Defer([maxwell3d, address] { maxwell3d->draw_manager.nx2_indirect_words = address; },
                VideoCommon::GpuSplit::FastDrawNeutral, VideoCommon::GpuSplit::Writes::Noted);
    IndirectDraw::Add(IndirectDraw::Taken);
    return true;
}

bool DmaPusher::FlushCachedCommands(GPUVAddr address, size_t size, bool live) {""")
# Mode 2: only where the old path would drain and flush (ReadGpuWrittenCommands found no copy
# and no synced guest memory for the page).
replace(dp, """        if (where == GpuWrittenList::Unknown && pending != nullptr && split.Active() &&
            Nx2DrawListCopy::Enabled()) {""", """        if (where == GpuWrittenList::Unknown && pending != nullptr && chunk == address &&
            count == 5 && VideoCommon::Nx2ListIndirectDraw::Mode() == 2 &&
            Nx2TakeIndirectDrawWords(count)) {
            // NX2 list indirect draw, mode 2: the old path would drain and flush here.
            return true;
        }
        if (where == GpuWrittenList::Unknown && pending != nullptr && split.Active() &&
            Nx2DrawListCopy::Enabled()) {""")
print("apply-nx2-list-indirect-draw: applied")
