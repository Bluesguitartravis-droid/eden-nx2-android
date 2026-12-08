#!/usr/bin/env python3
"""Guest cores poll 100 us before sleeping on Android too, for Switch 2 titles (build 368).

PhysicalCore::Idle polls the interrupt flag (Common::WaitForFlag) before blocking, so a job-system
handoff between guest cores doesn't pay the host's thread wake-up latency. Upstream does that for
Switch 2 titles (100 us, adaptive: Common::NextPollWindow) everywhere but Android, where it was 0.

Ocarina of Time at Travis's Zora's Domain save (Odin 3, Turnip, build 367), each guest thread works
6-7 ms of a 27 ms frame and waits ~20 ms on the others; every guest core goes idle ~4,500 times a
second and a blocked wake took 15 us (p50) to 65-120 us (p99). Back to back, restart each:
  off 36.6 fps, 100 us 38.4-38.6 (70-84 % of idles woken while polling), 200 us 38.6-38.8,
  off again 36.5-36.6. Guest cores' CPU 430-550 -> 540-685 ms/s each; thermal status 0 -> 1.
Donkey Kong Bananza (GPU-bound at a locked 30): unchanged.

EDEN_NX2_IDLE_SPIN_US=<n> still overrides it (0 turns it off)."""
from pathlib import Path
import sys

path = Path(sys.argv[1]).resolve() / "src/core/hle/kernel/physical_core.cpp"
text = path.read_text()
if "apply-nx2-idle-poll-android" in text:
    print("apply-nx2-idle-poll-android: already applied")
    sys.exit(0)
old = """    if (spin_us < 0) {
#ifdef __ANDROID__
        spin_us = 0;
#else
        const KProcess* process = kernel.ApplicationProcess();
        spin_us = process != nullptr && process->IsSwitch2() ? 100 : 0;
#endif
    }"""
new = """    if (spin_us < 0) {
        // Android too since build 368 (scripts/apply-nx2-idle-poll-android.py): Ocarina of Time
        // 36.6 -> 38.5 fps on an Odin 3, its threads handing work over ~120 times a frame per core.
        const KProcess* process = kernel.ApplicationProcess();
        spin_us = process != nullptr && process->IsSwitch2() ? 100 : 0;
    }"""
if text.count(old) != 1:
    raise SystemExit("apply-nx2-idle-poll-android: anchor not found")
path.write_text(text.replace(old, new))
print("apply-nx2-idle-poll-android: applied")
