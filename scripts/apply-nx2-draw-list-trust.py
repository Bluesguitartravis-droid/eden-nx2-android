#!/usr/bin/env python3
"""EDEN_NX2_DRAW_LIST_TRUST: command list pages only draws mark written are read without a flush (build 357).

Donkey Kong Bananza binds writable storage buffers that cover command list pages to ~3,200 draws
a frame. The buffer cache takes every such bind for a write, so ~57 lists a second find their
page newer than the copy made after the dispatch that really wrote it and go the slow way: a
drain, a flush and Scheduler::Finish (~2 s of every 10 the front waits, and the host GPU is
synced in mid frame). Copying the page instead (EDEN_NX2_DRAW_LIST_COPY, 355/356) still costs a
GPU round trip per list.

Every list page now also counts the writes that are not a draw's (dispatches, DMA copies and CPU
writes). Measured always, at each slow flush of a page a draw marked: were the words the flush
brought back the ones guest memory (no other write since the last flush) or the dispatch's copy
(none since it was made) already held? NX2_DRAW_LIST_TRUST every 10 s, and the first differences.

EDEN_NX2_DRAW_LIST_TRUST=1 (live): such pages are read from guest memory or that copy, as if the
draws had not written them. 2: also without the wait for the last host sync (as pages only
dispatches write). Needs apply-nx2-draw-list-copy.py."""
from pathlib import Path
import sys

root = Path(sys.argv[1]).resolve() / "src/video_core"
header = root / "nx2_draw_list_trust.h"
if header.exists():
    print("apply-nx2-draw-list-trust: already applied")
    sys.exit(0)


def replace(path, old, new, count=1):
    text = path.read_text()
    if text.count(old) != count:
        raise SystemExit(f"apply-nx2-draw-list-trust: {path.name}: expected {count} of {old[:60]!r}, "
                         f"found {text.count(old)}")
    path.write_text(text.replace(old, new))


header.write_text("""// SPDX-License-Identifier: GPL-3.0-or-later
// EDEN_NX2_DRAW_LIST_TRUST (scripts/apply-nx2-draw-list-trust.py)
#pragma once

#include <array>
#include <atomic>
#include <chrono>
#include <cstdlib>
#include <string>

#include "common/common_types.h"
#include "common/logging.h"
#include "video_core/nx2_live_switch.h"

namespace VideoCommon::Nx2DrawListTrust {
/// 0: measure only; 1: read draw-marked list pages as if draws had not written them; 2: also
/// without the wait for the last host sync.
inline u32 Mode() {
    static std::atomic<s64> checked{-1};
    static std::atomic<u32> mode{0};
    const s64 now = std::chrono::duration_cast<std::chrono::seconds>(
                        std::chrono::steady_clock::now().time_since_epoch())
                        .count();
    if (checked.exchange(now, std::memory_order_relaxed) != now) {
        const std::string value = Nx2LiveSwitch("EDEN_NX2_DRAW_LIST_TRUST");
        mode.store(static_cast<u32>(std::strtoul(value.c_str(), nullptr, 10)),
                   std::memory_order_relaxed);
    }
    return mode.load(std::memory_order_relaxed);
}

enum Counter : size_t {
    GuestSame,   ///< Flushed page: guest memory already held the words
    GuestChanged,
    CopySame,    ///< Flushed page: the copy after the last other write held the words
    CopyChanged,
    CopyPending, ///< That copy was still on the GPU
    NoSource,    ///< Another write came since both
    ReadGuest,   ///< Trusted reads from guest memory
    ReadCopy,    ///< Trusted reads from the copy (at once or after its tick)
    Count,
};

inline std::array<std::atomic<u64>, Counter::Count>& Counters() {
    static std::array<std::atomic<u64>, Counter::Count> counters{};
    return counters;
}

inline void Add(Counter counter) {
    Counters()[counter].fetch_add(1, std::memory_order_relaxed);
    static std::atomic<s64> reported_at{};
    const s64 now = std::chrono::duration_cast<std::chrono::seconds>(
                        std::chrono::steady_clock::now().time_since_epoch())
                        .count();
    s64 last = reported_at.load(std::memory_order_relaxed);
    if (now - last >= 10 &&
        reported_at.compare_exchange_strong(last, now, std::memory_order_relaxed)) {
        auto& c = Counters();
        const auto take = [&c](Counter which) { return c[which].exchange(0); };
        LOG_INFO(HW_GPU,
                 "NX2_DRAW_LIST_TRUST 10 s (mode {}): flushed draw-marked list pages: guest memory "
                 "{} same {} changed, dispatch copy {} same {} changed, {} copy still on the GPU, "
                 "{} no source; trusted reads: {} guest memory, {} copy",
                 Mode(), take(GuestSame), take(GuestChanged), take(CopySame), take(CopyChanged),
                 take(CopyPending), take(NoSource), take(ReadGuest), take(ReadCopy));
    }
}

/// The first differences, with where.
inline void NoteChanged(const char* source, u64 page, u32 first_word, u32 words, u32 before,
                        u32 after) {
    static std::atomic<u32> logged{};
    if (logged.fetch_add(1, std::memory_order_relaxed) < 24) {
        LOG_WARNING(HW_GPU,
                    "NX2_DRAW_LIST_TRUST: page {:#x} differs from {} in {} words, first at word "
                    "{:#x}: {:#010x} -> {:#010x}",
                    page, source, words, first_word, before, after);
    }
}
} // namespace VideoCommon::Nx2DrawListTrust
""")

base = root / "buffer_cache/buffer_cache_base.h"
replace(base, """        bool draw_written{};
        std::optional<Nx2Staging> copy;
    };""", """        bool draw_written{};
        std::optional<Nx2Staging> copy;
        // NX2 draw list trust (scripts/apply-nx2-draw-list-trust.py): the writes that are not a
        // draw's (dispatches, DMA copies, CPU writes), counted as `writes` is.
        u64 other_writes{};
        u64 copy_other{};
        u64 synced_other{~u64{0}};
    };""")
replace(base, """    bool nx2_collect_list_copies{};""", """    bool nx2_collect_list_copies{};
    std::vector<u8> nx2_trust_scratch; ///< Guest memory before a flush (Nx2FlushListPages)""")

cache = root / "buffer_cache/buffer_cache.h"
replace(cache, """#include "video_core/nx2_cmdpage_diag.h"
""", """#include "video_core/nx2_cmdpage_diag.h"
#include "video_core/nx2_draw_list_trust.h"
""")

# The writes that count.
replace(cache, """                    ++entry.writes;
                    if (!nx2_collect_list_copies && !entry.draw_written) {""", """                    ++entry.writes;
                    if (nx2_collect_list_copies) {
                        ++entry.other_writes;
                    }
                    if (!nx2_collect_list_copies && !entry.draw_written) {""")
replace(cache, """            entry.copy_writes = entry.writes;
            entry.copy_tick = tick;""", """            entry.copy_writes = entry.writes;
            entry.copy_other = entry.other_writes;
            entry.copy_tick = tick;""")
replace(cache, """        Nx2ListPage& entry = nx2_list_pages[page];
        entry.synced_writes = entry.writes;
    }""", """        Nx2ListPage& entry = nx2_list_pages[page];
        entry.synced_writes = entry.writes;
        entry.synced_other = entry.other_writes;
    }""")
replace(cache, """            const bool synced = entry.synced_writes == entry.writes;
            ++entry.writes;
            if (synced) {
                entry.synced_writes = entry.writes;
            }""", """            const bool synced = entry.synced_writes == entry.writes;
            const bool synced_other = entry.synced_other == entry.other_writes;
            ++entry.writes;
            ++entry.other_writes;
            if (synced) {
                entry.synced_writes = entry.writes;
            }
            if (synced_other) {
                entry.synced_other = entry.other_writes;
            }""")

# The read.
replace(cache, """        const auto current = [&](const Nx2ListPage& entry) {
            return entry.copy && entry.copy_writes == entry.writes &&
                   offset >= entry.copy_begin && offset + out.size() <= entry.copy_end;
        };
        u64 tick{};
        u64 writes{};""", """        namespace Trust = VideoCommon::Nx2DrawListTrust;
        const u32 trust = Trust::Mode();
        const auto current = [&](const Nx2ListPage& entry) {
            return entry.copy &&
                   (entry.copy_writes == entry.writes ||
                    (trust != 0 && entry.draw_written && entry.copy_other == entry.other_writes)) &&
                   offset >= entry.copy_begin && offset + out.size() <= entry.copy_end;
        };
        bool trusted = false;
        u64 tick{};
        u64 writes{};""")
replace(cache, """                if (!past_sync) {
                    return Nx2ListRead::NeedsSync;
                }""", """                if (!past_sync && trust < 2) {
                    return Nx2ListRead::NeedsSync;
                }""")
replace(cache, """            if (entry.synced_writes == entry.writes) {
                return Nx2ListRead::Synced;
            }
            if (!current(entry)) {
                return Nx2ListRead::Unknown;
            }
            // The lists after the first of a batch find the copy done: read it at once.
            if (runtime.IsFree(entry.copy_tick)) {
                std::memcpy(out.data(), entry.copy->mapped_span.data() + offset, out.size());
                return Nx2ListRead::Copied;
            }
            tick = entry.copy_tick;
            writes = entry.copy_writes;""", """            if (entry.synced_writes == entry.writes) {
                return Nx2ListRead::Synced;
            }
            // NX2 draw list trust: no write but draws' since guest memory or the copy held it.
            if (trust != 0 && entry.draw_written && entry.synced_other == entry.other_writes) {
                Trust::Add(Trust::ReadGuest);
                return Nx2ListRead::Synced;
            }
            if (!current(entry)) {
                return Nx2ListRead::Unknown;
            }
            trusted = entry.copy_writes != entry.writes;
            // The lists after the first of a batch find the copy done: read it at once.
            if (runtime.IsFree(entry.copy_tick)) {
                std::memcpy(out.data(), entry.copy->mapped_span.data() + offset, out.size());
                if (trusted) {
                    Trust::Add(Trust::ReadCopy);
                }
                return Nx2ListRead::Copied;
            }
            if (trusted) {
                Trust::Add(Trust::ReadCopy);
            }
            tick = entry.copy_tick;
            writes = entry.copy_writes;""")
replace(cache, """        if (it == nx2_list_pages.end() || !current(it->second) || it->second.copy_tick != tick ||
            it->second.copy_writes != writes) {""", """        if (it == nx2_list_pages.end() || !current(it->second) || it->second.copy_tick != tick ||
            (!trusted && it->second.copy_writes != writes)) {""")

# The flush: sync marks, and the measurement.
replace(cache, """    boost::container::small_vector<std::pair<DAddr, u64>, 16> drawn;
    if constexpr (!IS_OPENGL) {
        std::scoped_lock lock{nx2_list_mutex};
        for (const auto& [page, entry] : nx2_list_pages) {
            if (entry.draw_written && entry.synced_writes != entry.writes) {
                ranges.emplace_back(page, page_size);
                drawn.emplace_back(page, entry.writes);
            }
        }
    }
    DownloadRangesMemory(ranges);
    if constexpr (!IS_OPENGL) {
        std::scoped_lock lock{nx2_list_mutex};
        for (const auto& [page, writes] : drawn) {
            const auto it = nx2_list_pages.find(page);
            if (it != nx2_list_pages.end() && it->second.writes == writes) {
                it->second.synced_writes = writes;
            }
        }
    }""", """    boost::container::small_vector<std::pair<DAddr, u64>, 16> drawn;
    // NX2 draw list trust: what the pages asked for would have been read from without the flush.
    namespace Trust = VideoCommon::Nx2DrawListTrust;
    struct Checked {
        DAddr page;
        bool guest;     ///< Else the copy
        u32 begin, end; ///< Bytes of the page compared
        size_t scratch; ///< Their bytes before the flush, in nx2_trust_scratch
    };
    boost::container::small_vector<Checked, 4> checked;
    if constexpr (!IS_OPENGL) {
        std::scoped_lock lock{nx2_list_mutex};
        for (const auto& [page, entry] : nx2_list_pages) {
            if (entry.draw_written && entry.synced_writes != entry.writes) {
                ranges.emplace_back(page, page_size);
                drawn.emplace_back(page, entry.writes);
            }
        }
        nx2_trust_scratch.clear();
        for (const DAddr page : pages) {
            const auto it = nx2_list_pages.find(page);
            if (it == nx2_list_pages.end() || !it->second.draw_written ||
                it->second.synced_writes == it->second.writes) {
                continue;
            }
            const Nx2ListPage& entry = it->second;
            if (entry.synced_other == entry.other_writes) {
                checked.push_back({page, true, 0, static_cast<u32>(page_size),
                                   nx2_trust_scratch.size()});
                nx2_trust_scratch.resize(nx2_trust_scratch.size() + page_size);
            } else if (entry.copy && entry.copy_other == entry.other_writes &&
                       entry.copy_end > entry.copy_begin) {
                if (!runtime.IsFree(entry.copy_tick)) {
                    Trust::Add(Trust::CopyPending);
                    continue;
                }
                checked.push_back({page, false, entry.copy_begin, entry.copy_end,
                                   nx2_trust_scratch.size()});
                nx2_trust_scratch.resize(nx2_trust_scratch.size() + page_size);
                std::memcpy(nx2_trust_scratch.data() + checked.back().scratch + entry.copy_begin,
                            entry.copy->mapped_span.data() + entry.copy_begin,
                            entry.copy_end - entry.copy_begin);
            } else {
                Trust::Add(Trust::NoSource);
            }
        }
        for (const Checked& check : checked) {
            if (check.guest) {
                device_memory.ReadBlockUnsafe(check.page,
                                              nx2_trust_scratch.data() + check.scratch, page_size);
            }
        }
    }
    DownloadRangesMemory(ranges);
    if constexpr (!IS_OPENGL) {
        std::array<u8, page_size> after;
        for (const Checked& check : checked) {
            device_memory.ReadBlockUnsafe(check.page, after.data(), page_size);
            const u8* const before = nx2_trust_scratch.data() + check.scratch;
            u32 words = 0;
            u32 first = 0;
            for (u32 at = check.begin & ~3U; at + 4 <= check.end; at += 4) {
                if (std::memcmp(before + at, after.data() + at, 4) != 0 && words++ == 0) {
                    first = at;
                }
            }
            if (words == 0) {
                Trust::Add(check.guest ? Trust::GuestSame : Trust::CopySame);
            } else {
                Trust::Add(check.guest ? Trust::GuestChanged : Trust::CopyChanged);
                u32 old_word, new_word;
                std::memcpy(&old_word, before + first, 4);
                std::memcpy(&new_word, after.data() + first, 4);
                Trust::NoteChanged(check.guest ? "guest memory" : "the dispatch's copy",
                                   check.page, first / 4, words, old_word, new_word);
            }
        }
        std::scoped_lock lock{nx2_list_mutex};
        for (const auto& [page, writes] : drawn) {
            const auto it = nx2_list_pages.find(page);
            if (it != nx2_list_pages.end() && it->second.writes == writes) {
                it->second.synced_writes = writes;
                it->second.synced_other = it->second.other_writes;
            }
        }
    }""")
print("apply-nx2-draw-list-trust: applied")
