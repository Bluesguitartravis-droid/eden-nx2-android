#!/usr/bin/env python3
"""Donkey Kong Bananza reads GPU-written memory through preflushed pages (build 363).

Native titles flush on demand when the guest CPU reads GPU-written memory: the reading thread
waits for the host GPU to reach the write and for the download. Bananza reads ~24 such 4 KiB
pages a second (0x85b6_0000-0x85c2_0000), ~25 ms/s of waits, some 12-14 ms. A long one on its main
thread makes a frame late; the game then asks for 3 vblanks instead of 2 for ~12 frames
(1,335-1,415 vblanks per 600 presents at the DK Island hub's Elder Court: 26-27 fps).

With EDEN_NX2_PREFLUSH=1 (the preflushable marks Ocarina of Time already gets: later GPU writes
to a page the guest read are downloaded at every fence) it asked 2 on every frame: a locked 30 at
the Elder Court and toward the sea (from 26.7 and 23-27). This makes that the default for Bananza
(040074A01BF12000); EDEN_NX2_PREFLUSH=0 still turns it off."""
from pathlib import Path
import sys

path = Path(sys.argv[1]).resolve() / "src/video_core/buffer_cache/buffer_cache.h"
text = path.read_text()
if "donkey_kong_bananza" in text:
    print("apply-nx2-bananza-preflush: already applied")
    sys.exit(0)
old = """    constexpr u64 ocarina_of_time = 0x0400486024DEC000ULL;
    const bool preflush = forced_preflush >= 0 ? forced_preflush == 1
                          : Settings::GetCurrentProgramID() == ocarina_of_time
                              ? true
                              : !Tegra::g_nx2_ampere.load(std::memory_order_relaxed);"""
new = """    constexpr u64 ocarina_of_time = 0x0400486024DEC000ULL;
    // Donkey Kong Bananza: on-demand flushes of its ~24 reads a second made frames late, and the
    // game then asked for 3 vblanks (scripts/apply-nx2-bananza-preflush.py).
    constexpr u64 donkey_kong_bananza = 0x040074A01BF12000ULL;
    const u64 program_id = Settings::GetCurrentProgramID();
    const bool preflush = forced_preflush >= 0 ? forced_preflush == 1
                          : program_id == ocarina_of_time || program_id == donkey_kong_bananza
                              ? true
                              : !Tegra::g_nx2_ampere.load(std::memory_order_relaxed);"""
if text.count(old) != 1:
    raise SystemExit("apply-nx2-bananza-preflush: anchor not found")
path.write_text(text.replace(old, new))
print("apply-nx2-bananza-preflush: applied")
