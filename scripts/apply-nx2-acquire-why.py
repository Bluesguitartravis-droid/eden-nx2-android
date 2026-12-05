#!/usr/bin/env python3
"""Acquire drains by cause, and EDEN_NX2_ACQUIRE_TRUST (builds 334-337; live, 1 = on, default off).

Castle Town, Dec 4 (332, profile on): the split's front drains the back at ~8,200 equal or mask
acquires a second (most are polls of suspended channels) and ~1,850 of them wait, ~200 ms/s.
~3,200/s drain only because work sent before "may still change" the word, and for most of
those that work is just draws or dispatches whose shader stores are placed nowhere.

- NX2_ACQUIRE_WHY (every 10 s with EDEN_NX2_PROFILE or the switch set): the drains at the acquire
  method and at polls, by cause: count, time waited, word met before and after the drain.
- EDEN_NX2_ACQUIRE_TRUST=1: an acquire whose word memory already meets, with no release or
  placed write to it queued, on a page no GPU work ever wrote, passes without the drain. The back
  checks at that place that the page still is not GPU-written; one miss logs an error and turns
  the trust off until Eden restarts.
- 335: also an acquire whose last queued release meets it when only such stores follow that
  release (334 found ~5,600 of these drains per 10 s at Castle Town, ~165 ms/s of front waits;
  none of the 334 kind).
- 336: 335 found that case rare too; the cost is ~4,950 drains per 10 s (~150 ms/s) with no
  release queued to the word but other writes that might reach it, and every one whose word met
  the acquire before the drain still met it after (3,210 of 3,210). With the switch such an
  acquire passes when memory meets it; the back reads the word once the writes before it ran,
  and a value that no longer meets it turns the trust off.
- 337: 336 never passed one: diverted (mirror shadow) words were left out. They pass too, read
  through the shadow; the trust line counts every refusal by reason."""
from pathlib import Path
import sys

path = Path(sys.argv[1]).resolve() / "src/video_core/engines/puller.cpp"
text = path.read_text()
if "NX2_ACQUIRE_WHY" in text:
    print("apply-nx2-acquire-why: already applied")
    sys.exit(0)


def replace(old, new, what):
    global text
    if text.count(old) != 1:
        sys.exit(f"apply-nx2-acquire-why: {what} anchor found {text.count(old)} times")
    text = text.replace(old, new, 1)


helpers = r'''// NX2 acquire why (scripts/apply-nx2-acquire-why.py): the front's drains for equal or mask
// acquires by cause, and EDEN_NX2_ACQUIRE_TRUST.
enum class Nx2DrainWhy : u32 {
    SettledNotMet,  ///< Nothing sent meets it
    Elsewhere,
    Unknown,
    AnywhereWrites, ///< No release queued, only unplaced shader stores could change the word
    ReleaseThenStores, ///< A release queued, then only unplaced shader stores
    NotedWrites,    ///< A release queued, then placed writes or unplaced copies
    UnplacedWrites, ///< No release queued, unplaced writes (copies, uploads) queued
    PlacedWrites,   ///< No release queued, placed writes near the word queued
    Unnoted,
    Fenced,
    Other, ///< Settings, an unmapped or GPU-written word, a reach acquire's queued release
    Count,
};

struct Nx2AcquireWhy {
    struct Cell {
        std::atomic<u64> count{};
        std::atomic<u64> waited{}; ///< Drains that took over 20 us
        std::atomic<u64> ns{};
        std::atomic<u64> met_before{};
        std::atomic<u64> met_after{};
    };
    // Front thread: the cause CheckWithoutDrain found for the drain that follows.
    Nx2DrainWhy why{Nx2DrainWhy::Other};
    bool met_before{};
    bool note_meets{};         ///< ReleaseThenStores: the release's value meets the acquire
    u64 note_position{};
    std::array<std::array<Cell, static_cast<size_t>(Nx2DrainWhy::Count)>, 2> cells{};
    std::atomic<u64> trust_passes{};
    /// 336 trust refused: not met as read, GPU-written page, syncpoint shim; [3] passed diverted
    std::array<std::atomic<u64>, 4> refused{};
    std::atomic<u64> trust_misses{};
    std::atomic<bool> trust_broken{};
    std::chrono::steady_clock::time_point last_report{};
};
Nx2AcquireWhy g_nx2_why;

// Front thread; read again about once a second.
bool Nx2AcquireTrust() {
    static bool enabled{};
    static u32 calls{};
    static std::chrono::steady_clock::time_point checked{};
    if ((calls++ & 255) == 0) {
        const auto now = std::chrono::steady_clock::now();
        if (now - checked >= std::chrono::seconds{1}) {
            checked = now;
            enabled = VideoCommon::Nx2LiveSwitch("EDEN_NX2_ACQUIRE_TRUST") == "1";
        }
    }
    return enabled && !g_nx2_why.trust_broken.load(std::memory_order_relaxed);
}

void Nx2ReportAcquireWhy() {
    auto& why = g_nx2_why;
    const auto now = std::chrono::steady_clock::now();
    if (why.last_report == std::chrono::steady_clock::time_point{}) {
        why.last_report = now;
        return;
    }
    if (now - why.last_report < std::chrono::seconds{10}) {
        return;
    }
    why.last_report = now;
    static constexpr std::array<const char*, static_cast<size_t>(Nx2DrainWhy::Count)> names{
        "nothing sent meets it", "read elsewhere", "unknown release", "unplaced stores only",
        "release then stores", "release then other writes", "unplaced writes", "placed writes near it", "unnoted release",
        "fenced release", "other"};
    std::string line;
    for (size_t poll = 0; poll < 2; ++poll) {
        line += poll == 0 ? "at the method:" : " | polls:";
        for (size_t i = 0; i < names.size(); ++i) {
            auto& cell = why.cells[poll][i];
            const u64 count = cell.count.exchange(0, std::memory_order_relaxed);
            const u64 waited = cell.waited.exchange(0, std::memory_order_relaxed);
            const u64 ns = cell.ns.exchange(0, std::memory_order_relaxed);
            const u64 before = cell.met_before.exchange(0, std::memory_order_relaxed);
            const u64 after = cell.met_after.exchange(0, std::memory_order_relaxed);
            if (count != 0) {
                line += fmt::format(" [{}: {} drains, {} waited, {:.1f} ms, met before {} after {}]",
                                    names[i], count, waited, static_cast<double>(ns) / 1e6, before,
                                    after);
            }
        }
    }
    LOG_INFO(HW_GPU, "NX2_ACQUIRE_WHY 10 s: {} | trust: {} passed ({} of them diverted words), "
             "refused {} not met, {} GPU-written, {} shim; {} misses{}", line,
             why.trust_passes.exchange(0, std::memory_order_relaxed),
             why.refused[3].exchange(0, std::memory_order_relaxed),
             why.refused[0].exchange(0, std::memory_order_relaxed),
             why.refused[1].exchange(0, std::memory_order_relaxed),
             why.refused[2].exchange(0, std::memory_order_relaxed),
             why.trust_misses.load(std::memory_order_relaxed),
             why.trust_broken.load(std::memory_order_relaxed) ? " (off)" : "");
}

// DrainBack for an acquire, counted by the cause CheckWithoutDrain just found.
void Nx2DrainForAcquire(DmaPusher& dma_pusher, const Puller::PendingAcquire& acquire, bool poll) {
    auto& why = g_nx2_why;
    const bool counting = VideoCommon::g_acquire_counting || Nx2AcquireTrust();
    if (!counting) {
        DrainBack();
        return;
    }
    const auto start = std::chrono::steady_clock::now();
    DrainBack();
    const u64 ns = static_cast<u64>(std::chrono::duration_cast<std::chrono::nanoseconds>(
                                        std::chrono::steady_clock::now() - start)
                                        .count());
    auto& cell = why.cells[poll ? 1 : 0][static_cast<size_t>(why.why)];
    cell.count.fetch_add(1, std::memory_order_relaxed);
    cell.ns.fetch_add(ns, std::memory_order_relaxed);
    if (ns > 20'000) {
        cell.waited.fetch_add(1, std::memory_order_relaxed);
    }
    if (why.met_before) {
        cell.met_before.fetch_add(1, std::memory_order_relaxed);
    }
    if (acquire.Matches(ReadSemaphoreWord(dma_pusher, acquire.address))) {
        cell.met_after.fetch_add(1, std::memory_order_relaxed);
    }
    why.why = Nx2DrainWhy::Other;
    why.met_before = false;
    Nx2ReportAcquireWhy();
}

AcquireCheck CheckWithoutDrain(DmaPusher& dma_pusher, const Puller::PendingAcquire& acquire,
                               u64& release) {
    g_nx2_why.why = Nx2DrainWhy::Other; // NX2 acquire why
    g_nx2_why.met_before = false;
    g_nx2_why.note_meets = false;
'''
replace('''AcquireCheck CheckWithoutDrain(DmaPusher& dma_pusher, const Puller::PendingAcquire& acquire,
                               u64& release) {
''', helpers, "CheckWithoutDrain")

replace('''        VideoCommon::Count(stats.drain_operation);
        if (!settled) {
''', '''        {
            // NX2 acquire why
            auto& nx2_why = g_nx2_why;
            auto& memory = dma_pusher.memory_manager;
            const u32 now_word = memory.Read<u32>(acquire.address);
            nx2_why.met_before =
                !Nx2ListIndirect::IsPlaceholder(now_word) && acquire.Matches(now_word);
            if (settled) {
                nx2_why.why = Nx2DrainWhy::SettledNotMet;
            } else {
                switch (why) {
                case VideoCommon::AcquireUnsettled::Elsewhere:
                    nx2_why.why = Nx2DrainWhy::Elsewhere;
                    break;
                case VideoCommon::AcquireUnsettled::Unknown:
                    nx2_why.why = Nx2DrainWhy::Unknown;
                    break;
                case VideoCommon::AcquireUnsettled::Unnoted:
                    nx2_why.why = Nx2DrainWhy::Unnoted;
                    break;
                case VideoCommon::AcquireUnsettled::Fenced:
                    nx2_why.why = Nx2DrainWhy::Fenced;
                    break;
                default: {
                    // Writes::Caches entries (draws and dispatches whose shader stores are placed
                    // nowhere) are the only ones queued after the last release noted to the word,
                    // or after everything if none is queued.
                    const auto note = split.QueuedSemaphoreWriteAt(*device);
                    const u64 placed = split.OtherWritesTarget(memory, acquire.address);
                    const bool cache_only =
                        (note ? note->position >= placed : split.Ran(placed)) &&
                        !Nx2MayBeGpuWritten(*device, sizeof(u32)) &&
                        !memory.OverlapsSyncpointShim(acquire.address, sizeof(u32)) &&
                        !Nx2MirrorShadow::Get().Diverts(*device);
                    if (!cache_only) {
                        nx2_why.why = note ? Nx2DrainWhy::NotedWrites
                                      : !split.Ran(split.LastUnplacedWrite())
                                          ? Nx2DrainWhy::UnplacedWrites
                                          : Nx2DrainWhy::PlacedWrites;
                    } else if (note) {
                        nx2_why.why = Nx2DrainWhy::ReleaseThenStores;
                        nx2_why.note_meets = note->known && !note->at_least && !note->fenced &&
                                             acquire.Matches(note->payload);
                        nx2_why.note_position = note->position;
                    } else {
                        nx2_why.why = Nx2DrainWhy::AnywhereWrites;
                    }
                    break;
                }
                }
            }
            if (nx2_why.why == Nx2DrainWhy::ReleaseThenStores && nx2_why.note_meets &&
                Nx2AcquireTrust()) {
                // The last release to the word meets it and only unplaced shader stores follow
                // it: as MetByQueued, checked on the back as below.
                split.Defer(
                    [page = *device] {
                        if (Nx2IsGpuWritten(page)) {
                            g_nx2_why.trust_misses.fetch_add(1, std::memory_order_relaxed);
                            if (!g_nx2_why.trust_broken.exchange(true)) {
                                LOG_ERROR(HW_GPU,
                                          "NX2 acquire trust: the page of semaphore word {:#x} "
                                          "was GPU-written after an acquire passed on it; "
                                          "EDEN_NX2_ACQUIRE_TRUST is off until Eden restarts",
                                          page);
                            }
                        }
                    },
                    VideoCommon::GpuSplit::FastDrawNeutral, VideoCommon::GpuSplit::Writes::Noted);
                nx2_why.trust_passes.fetch_add(1, std::memory_order_relaxed);
                nx2_why.why = Nx2DrainWhy::Other;
                release = nx2_why.note_position;
                Nx2ReportAcquireWhy();
                return AcquireCheck::MetByQueued;
            }
            const bool nx2_no_note_writes = nx2_why.why == Nx2DrainWhy::UnplacedWrites ||
                                            nx2_why.why == Nx2DrainWhy::PlacedWrites;
            bool nx2_seen_met = false;
            if (nx2_no_note_writes && Nx2AcquireTrust()) {
                // What an acquire reads there now: the mirror shadow's value of a diverted word.
                const bool diverted = Nx2MirrorShadow::Get().Diverts(*device);
                const u32 seen =
                    diverted ? Nx2MirrorShadow::Get().Read(*device, now_word).value_or(now_word)
                             : now_word;
                nx2_seen_met = !Nx2ListIndirect::IsPlaceholder(seen) && acquire.Matches(seen);
                auto& refused = nx2_why.refused;
                if (!nx2_seen_met) {
                    refused[0].fetch_add(1, std::memory_order_relaxed);
                } else if (Nx2MayBeGpuWritten(*device, sizeof(u32))) {
                    refused[1].fetch_add(1, std::memory_order_relaxed);
                    nx2_seen_met = false;
                } else if (memory.OverlapsSyncpointShim(acquire.address, sizeof(u32))) {
                    refused[2].fetch_add(1, std::memory_order_relaxed);
                    nx2_seen_met = false;
                } else if (diverted) {
                    refused[3].fetch_add(1, std::memory_order_relaxed); // Passed: counted only
                }
            }
            if (nx2_seen_met) {
                // Memory (or the mirror shadow) meets it and no release to the word is queued:
                // writes queued before may still change it. The back reads the word once they
                // ran; one that no longer meets the acquire turns the trust off.
                split.Defer(
                    [memory_ptr = &memory, address = acquire.address, page = *device,
                     checked = acquire] {
                        u32 word = memory_ptr->Read<u32>(address);
                        if (Nx2MirrorShadow::Get().Diverts(page)) {
                            word = Nx2MirrorShadow::Get().Read(page, word).value_or(word);
                        }
                        if (checked.Matches(word) && !Nx2IsGpuWritten(page)) {
                            return;
                        }
                        g_nx2_why.trust_misses.fetch_add(1, std::memory_order_relaxed);
                        if (!g_nx2_why.trust_broken.exchange(true)) {
                            LOG_ERROR(HW_GPU,
                                      "NX2 acquire trust: semaphore {:#x} (op {}, {:#x}) holds "
                                      "{:#x} once the writes before it ran; "
                                      "EDEN_NX2_ACQUIRE_TRUST is off until Eden restarts",
                                      address, checked.operation, checked.value, word);
                        }
                    },
                    VideoCommon::GpuSplit::FastDrawNeutral, VideoCommon::GpuSplit::Writes::Noted);
                nx2_why.trust_passes.fetch_add(1, std::memory_order_relaxed);
                nx2_why.why = Nx2DrainWhy::Other;
                Nx2ReportAcquireWhy();
                return AcquireCheck::Met;
            }
            if (nx2_why.why == Nx2DrainWhy::AnywhereWrites && nx2_why.met_before &&
                Nx2AcquireTrust()) {
                // Memory meets it and only unplaced shader stores are queued: the back checks,
                // where they have run, that none wrote the word's page.
                split.Defer(
                    [page = *device] {
                        if (Nx2IsGpuWritten(page)) {
                            g_nx2_why.trust_misses.fetch_add(1, std::memory_order_relaxed);
                            if (!g_nx2_why.trust_broken.exchange(true)) {
                                LOG_ERROR(HW_GPU,
                                          "NX2 acquire trust: the page of semaphore word {:#x} "
                                          "was GPU-written after an acquire passed on it; "
                                          "EDEN_NX2_ACQUIRE_TRUST is off until Eden restarts",
                                          page);
                            }
                        }
                    },
                    VideoCommon::GpuSplit::FastDrawNeutral, VideoCommon::GpuSplit::Writes::Noted);
                nx2_why.trust_passes.fetch_add(1, std::memory_order_relaxed);
                Nx2ReportAcquireWhy();
                return AcquireCheck::Met;
            }
        }
        VideoCommon::Count(stats.drain_operation);
        if (!settled) {
''', "drain_operation")

replace('''    DrainBack();
    const u32 current = ReadSemaphoreWord(dma_pusher, pending_acquire->address);
''', '''    Nx2DrainForAcquire(dma_pusher, *pending_acquire, true); // NX2 acquire why
    const u32 current = ReadSemaphoreWord(dma_pusher, pending_acquire->address);
''', "poll drain")

replace('''            DrainBack();
            if (acquire.Matches(ReadSemaphoreWord(dma_pusher, acquire.address))) {
''', '''            Nx2DrainForAcquire(dma_pusher, acquire, false); // NX2 acquire why
            if (acquire.Matches(ReadSemaphoreWord(dma_pusher, acquire.address))) {
''', "method drain")

for include in ('#include "video_core/nx2_list_indirect.h"', '#include "video_core/nx2_live_switch.h"'):
    if include not in text:
        replace('#include "video_core/nx2_fast_draw.h"\n',
                '#include "video_core/nx2_fast_draw.h"\n' + include + "\n", "include")
for include in ("<array>", "<string>"):
    if f"#include {include}" not in text:
        replace("#include <atomic>\n", f"#include <atomic>\n#include {include}\n", "std include")
path.write_text(text)
print("apply-nx2-acquire-why: applied")
