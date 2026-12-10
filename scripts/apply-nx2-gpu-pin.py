#!/usr/bin/env python3
"""EDEN_NX2_GPU_PIN (build 333, read at app start; unset = as before):

  EDEN_NX2_GPU_PIN=0        only log on which CPUs the GPU split's front and back run (10 s lines)
  EDEN_NX2_GPU_PIN=1        front on the fastest CPU, back on the next (by cpuinfo_max_freq, the
                            higher number first), guest cores on the others
  EDEN_NX2_GPU_PIN=7,6      front on CPU 7, back on CPU 6, guest cores on the others
  EDEN_NX2_GPU_PIN=7,6,free the same, guest cores left where the kernel puts them

Castle Town, Dec 4 (330-332): the split's front thread is the critical path (parse + macros
~500 ms/s, waits for the back ~340 ms/s), the back runs ~720 ms/s. Upstream pins the two to a
physical core each on Windows and Linux; on Android PinCurrentThread did nothing. The Odin 3 has
two prime cores (CPU 6-7, own 12 MB L2) and six performance cores sharing another."""
from pathlib import Path
import sys

root = Path(sys.argv[1]).resolve()
thread_cpp = root / "src/common/thread.cpp"
thread_h = root / "src/common/thread.h"
split_cpp = root / "src/video_core/gpu_split.cpp"

text = thread_cpp.read_text()
if "EDEN_NX2_GPU_PIN" in text:
    print("apply-nx2-gpu-pin: already applied")
    sys.exit(0)

old = """#else
    (void)role;
    [[maybe_unused]] static const bool logged = [] {
        LOG_INFO(Common, "GPU thread pinning is only supported on Windows and Linux");
        return true;
    }();
#endif
}
"""
new = """#elif defined(__ANDROID__)
    // NX2 (scripts/apply-nx2-gpu-pin.py): EDEN_NX2_GPU_PIN, read once.
    struct Nx2Pin {
        s32 front{-1};
        s32 back{-1};
        bool guest{};
        cpu_set_t others{};
    };
    static const Nx2Pin pin = [] {
        Nx2Pin result;
        const char* const value{std::getenv("EDEN_NX2_GPU_PIN")};
        if (value == nullptr || value[0] == '\\0' || (value[0] == '0' && value[1] == '\\0')) {
            return result;
        }
        cpu_set_t allowed;
        CPU_ZERO(&allowed);
        if (sched_getaffinity(getpid(), sizeof(allowed), &allowed) != 0) {
            LOG_WARNING(Common, "NX2 GPU pin: could not read the process's CPUs");
            return result;
        }
        const s32 total{PossibleCpuCount()};
        s32 front{-1};
        s32 back{-1};
        bool guest{true};
        if (value[0] == '1' && value[1] == '\\0') {
            s64 front_freq{};
            s64 back_freq{};
            for (s32 cpu = total - 1; cpu >= 0; --cpu) {
                if (!CPU_ISSET(cpu, &allowed)) {
                    continue;
                }
                const s64 freq{ReadCpuScalar(cpu, "cpufreq/cpuinfo_max_freq")};
                if (freq > front_freq) {
                    back = front;
                    back_freq = front_freq;
                    front = cpu;
                    front_freq = freq;
                } else if (freq > back_freq) {
                    back = cpu;
                    back_freq = freq;
                }
            }
        } else {
            char* end{};
            front = static_cast<s32>(std::strtol(value, &end, 10));
            if (end == value || *end != ',') {
                front = -1;
            } else {
                const char* const second{end + 1};
                back = static_cast<s32>(std::strtol(second, &end, 10));
                if (end == second) {
                    back = -1;
                }
                guest = std::strcmp(end, ",free") != 0;
            }
        }
        if (front < 0 || back < 0 || front == back || front >= total || back >= total ||
            !CPU_ISSET(front, &allowed) || !CPU_ISSET(back, &allowed)) {
            LOG_WARNING(Common, "NX2 GPU pin: EDEN_NX2_GPU_PIN={} names no two CPUs of this "
                                "process, nothing pinned",
                        value);
            return result;
        }
        result.front = front;
        result.back = back;
        result.others = allowed;
        CPU_CLR(front, &result.others);
        CPU_CLR(back, &result.others);
        result.guest = guest && CPU_COUNT(&result.others) >= 4;
        LOG_INFO(Common, "NX2 GPU pin: front on CPU {}, back on CPU {}, guest cores {}", front,
                 back, result.guest ? "on the others" : "left free");
        return result;
    }();
    if (pin.front < 0) {
        return;
    }
    cpu_set_t set;
    CPU_ZERO(&set);
    if (role == PinnedRole::GpuFront) {
        CPU_SET(pin.front, &set);
    } else if (role == PinnedRole::GpuBack) {
        CPU_SET(pin.back, &set);
    } else if (pin.guest) {
        set = pin.others;
    } else {
        return;
    }
    if (sched_setaffinity(gettid(), sizeof(set), &set) != 0) {
        LOG_WARNING(Common, "NX2 GPU pin: sched_setaffinity failed: {}", GetLastErrorMsg());
    }
#else
    (void)role;
    [[maybe_unused]] static const bool logged = [] {
        LOG_INFO(Common, "GPU thread pinning is only supported on Windows and Linux");
        return true;
    }();
#endif
}

void Nx2NoteCpu(PinnedRole role) {
#if defined(__ANDROID__)
    // NX2 (scripts/apply-nx2-gpu-pin.py): where the split's threads run, with EDEN_NX2_GPU_PIN set.
    static const bool enabled{std::getenv("EDEN_NX2_GPU_PIN") != nullptr};
    if (!enabled) {
        return;
    }
    constexpr size_t Cpus{16};
    static std::array<std::array<std::atomic<u32>, Cpus>, 2> seen{};
    static std::atomic<s64> last_ns{};
    thread_local u32 calls{};
    if ((calls++ & 7) != 0) {
        return;
    }
    const size_t index{role == PinnedRole::GpuFront ? 0U : 1U};
    const int cpu{sched_getcpu()};
    if (cpu >= 0 && static_cast<size_t>(cpu) < Cpus) {
        seen[index][static_cast<size_t>(cpu)].fetch_add(1, std::memory_order_relaxed);
    }
    if (index != 0 || (calls & 1023) != 1) {
        return;
    }
    const s64 now{std::chrono::duration_cast<std::chrono::nanoseconds>(
                      std::chrono::steady_clock::now().time_since_epoch())
                      .count()};
    const s64 last{last_ns.load(std::memory_order_relaxed)};
    if (last != 0 && now - last < 10'000'000'000LL) {
        return;
    }
    last_ns.store(now, std::memory_order_relaxed);
    if (last == 0) {
        return;
    }
    std::string line;
    for (size_t which = 0; which < 2; ++which) {
        line += which == 0 ? "front" : " | back";
        for (size_t i = 0; i < Cpus; ++i) {
            if (const u32 count{seen[which][i].exchange(0, std::memory_order_relaxed)}) {
                line += " cpu" + std::to_string(i) + "=" + std::to_string(count);
            }
        }
    }
    LOG_INFO(Common, "NX2_GPU_CPUS 10 s (samples at waits): {}", line);
#else
    (void)role;
#endif
}
"""
if text.count(old) != 1:
    sys.exit("apply-nx2-gpu-pin: PinCurrentThread anchor not found")
text = text.replace(old, new, 1)
# 339: EDEN_NX2_GPU_PIN_HELPERS=1 also keeps the helper threads (VulkanWorker, GPUFencingThread,
# HostTiming, GPUSnapshot) off the two CPUs, with the guest cores.
old = """void SetCurrentThreadName(const char* name) {
"""
new = """void SetCurrentThreadName(const char* name) {
#if defined(__ANDROID__)
    {
        // NX2 (scripts/apply-nx2-gpu-pin.py)
        static const bool helpers{[] {
            const char* const value{std::getenv("EDEN_NX2_GPU_PIN_HELPERS")};
            return value != nullptr && value[0] == '1';
        }()};
        if (helpers && name != nullptr &&
            (std::strcmp(name, "VulkanWorker") == 0 || std::strcmp(name, "GPUFencingThread") == 0 ||
             std::strcmp(name, "HostTiming") == 0 || std::strcmp(name, "GPUSnapshot") == 0)) {
            PinCurrentThread(PinnedRole::GuestCore);
            LOG_INFO(Common, "NX2 GPU pin: helper thread {} with the guest cores", name);
        }
    }
#endif
"""
if text.count(old) != 1:
    sys.exit("apply-nx2-gpu-pin: SetCurrentThreadName anchor not found")
text = text.replace(old, new, 1)
for header in ("<array>", "<atomic>"):
    if f"#include {header}" not in text:
        text = text.replace("#include <algorithm>\n", f"#include <algorithm>\n#include {header}\n", 1)
thread_cpp.write_text(text)

text = thread_h.read_text()
old = "void PinCurrentThread(PinnedRole role);\n"
if text.count(old) != 1:
    sys.exit("apply-nx2-gpu-pin: thread.h anchor not found")
text = text.replace(old, old + "\n/// NX2: counts the CPU the calling split thread runs on "
                    "(EDEN_NX2_GPU_PIN set), logged every 10 s.\nvoid Nx2NoteCpu(PinnedRole role);\n", 1)
thread_h.write_text(text)

text = split_cpp.read_text()
old = """void GpuSplit::Drain(DrainSite site) {
    FlushState();
"""
if text.count(old) != 1:
    sys.exit("apply-nx2-gpu-pin: Drain anchor not found")
text = text.replace(old, old + "    Common::Nx2NoteCpu(Common::PinnedRole::GpuFront); // NX2 GPU pin\n", 1)
old = """            if (g_acquire_counting) {
                Count(g_acquire_stats.back_waits);
"""
if text.count(old) != 1:
    sys.exit("apply-nx2-gpu-pin: back wait anchor not found")
text = text.replace(old, "            Common::Nx2NoteCpu(Common::PinnedRole::GpuBack); // NX2 GPU pin\n" + old, 1)
split_cpp.write_text(text)
print("apply-nx2-gpu-pin: applied")
