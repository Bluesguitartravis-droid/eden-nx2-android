#!/usr/bin/env python3
"""EDEN_NX2_GPU_PIN: pin the split's threads again when Android moved them (build 353).

Dec 6 evening, Jabu-Jabu: the GPU was only ~45 % busy at 30 fps and NX2_GPU_CPUS showed the front
and back on every CPU, although the log said "front on CPU 7, back on CPU 6". Travis had left Eden
and come back: Android moves the app between cpusets when it leaves and returns to the front, and
that resets every thread's affinity. The pin was only set when the threads started.

Nx2NoteCpu samples where the front and back run at their waits; when a sample is off the pinned
CPU it pins the thread again (at most once a second per thread) and also gives the guest cores'
mask back to the guest core threads it knows. NX2_GPU_CPUS adds the count of re-pins.
Needs apply-nx2-gpu-pin.py."""
from pathlib import Path
import sys

root = Path(sys.argv[1]).resolve()
path = root / "src/common/thread.cpp"
text = path.read_text()
if "NX2 GPU re-pin" in text:
    print("apply-nx2-gpu-repin: already applied")
    sys.exit(0)

def rep(old, new):
    global text
    if text.count(old) != 1:
        sys.exit(f"apply-nx2-gpu-repin: anchor not found: {old[:60]!r}")
    text = text.replace(old, new, 1)

rep("""void PinCurrentThread(PinnedRole role) {
""", """// NX2 GPU re-pin (scripts/apply-nx2-gpu-repin.py): the pinned CPUs, and the guest core threads.
namespace {
std::atomic<s32> g_nx2_pin_front{-1};
std::atomic<s32> g_nx2_pin_back{-1};
std::atomic<u32> g_nx2_repins{0};
#if defined(__ANDROID__)
std::mutex g_nx2_guest_tids_mutex;
std::vector<pid_t> g_nx2_guest_tids;
#endif
} // namespace

void PinCurrentThread(PinnedRole role) {
""")
rep("""        result.front = front;
        result.back = back;
""", """        result.front = front;
        result.back = back;
        g_nx2_pin_front.store(front, std::memory_order_relaxed);
        g_nx2_pin_back.store(back, std::memory_order_relaxed);
""")
rep("""    } else if (pin.guest) {
        set = pin.others;
    } else {
        return;
    }
    if (sched_setaffinity(gettid(), sizeof(set), &set) != 0) {""", """    } else if (pin.guest) {
        set = pin.others;
        std::scoped_lock lock{g_nx2_guest_tids_mutex};
        const pid_t tid{gettid()};
        if (std::find(g_nx2_guest_tids.begin(), g_nx2_guest_tids.end(), tid) ==
            g_nx2_guest_tids.end()) {
            g_nx2_guest_tids.push_back(tid);
        }
    } else {
        return;
    }
    if (sched_setaffinity(gettid(), sizeof(set), &set) != 0) {""")
rep("""    if (cpu >= 0 && static_cast<size_t>(cpu) < Cpus) {
        seen[index][static_cast<size_t>(cpu)].fetch_add(1, std::memory_order_relaxed);
    }
""", """    if (cpu >= 0 && static_cast<size_t>(cpu) < Cpus) {
        seen[index][static_cast<size_t>(cpu)].fetch_add(1, std::memory_order_relaxed);
    }
    {
        // NX2 GPU re-pin: Android resets affinities when the app returns to the front.
        const s32 pinned{(index == 0 ? g_nx2_pin_front : g_nx2_pin_back)
                             .load(std::memory_order_relaxed)};
        thread_local s64 last_repin_ns{};
        if (pinned >= 0 && cpu >= 0 && cpu != pinned) {
            const s64 now_ns{std::chrono::duration_cast<std::chrono::nanoseconds>(
                                 std::chrono::steady_clock::now().time_since_epoch())
                                 .count()};
            if (now_ns - last_repin_ns >= 1'000'000'000LL) {
                last_repin_ns = now_ns;
                PinCurrentThread(role);
                g_nx2_repins.fetch_add(1, std::memory_order_relaxed);
                if (index == 0) {
                    // The guest cores were moved with it: give them their CPUs back too.
                    cpu_set_t process;
                    CPU_ZERO(&process);
                    if (sched_getaffinity(getpid(), sizeof(process), &process) == 0) {
                        CPU_CLR(g_nx2_pin_front.load(std::memory_order_relaxed), &process);
                        CPU_CLR(g_nx2_pin_back.load(std::memory_order_relaxed), &process);
                        if (CPU_COUNT(&process) >= 4) {
                            std::scoped_lock lock{g_nx2_guest_tids_mutex};
                            for (const pid_t tid : g_nx2_guest_tids) {
                                sched_setaffinity(tid, sizeof(process), &process);
                            }
                        }
                    }
                }
            }
        }
    }
""")
rep("""    LOG_INFO(Common, "NX2_GPU_CPUS 10 s (samples at waits): {}", line);""",
    """    LOG_INFO(Common, "NX2_GPU_CPUS 10 s (samples at waits): {}; re-pinned {}", line,
             g_nx2_repins.exchange(0, std::memory_order_relaxed));""")
for header in ("<mutex>", "<atomic>", "<vector>"):
    if f"#include {header}" not in text:
        text = text.replace("#include <algorithm>\n", f"#include <algorithm>\n#include {header}\n", 1)
path.write_text(text)
print("apply-nx2-gpu-repin: applied")
