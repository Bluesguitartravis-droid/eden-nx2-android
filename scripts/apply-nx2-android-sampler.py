#!/usr/bin/env python3
"""NX2 sampler for Android/Linux: where Eden's own threads spend their CPU time.

The sampler (common/nx2_sampler.cpp) was Windows only. This adds a Linux implementation:
each named thread gets a POSIX timer on its own CPU clock that raises SIGPROF every
1/hz second of CPU time the thread uses (sleeping threads are not disturbed). The handler
records pc, lr and the frame-pointer chain (reads go through process_vm_readv, so a bad
frame pointer in JIT code cannot fault). The report goes to nx2_samples.txt in the app's
files folder as module+offset records, symbolized offline with the release's .nm.gz.

Trigger (live, read every 2 s from the switches file):
    EDEN_NX2_SAMPLE_NOW=<token>:<seconds>:<hz>:<names>
e.g. 1:20:250:*   A new token starts one run. Names are comma separated thread names
(/proc comm, 15 characters), a trailing * matches by prefix, * alone is every thread.
EDEN_NX2_SAMPLE / _START / _SECONDS (environment) work as on Windows.
"""
from pathlib import Path
import sys

path = Path(sys.argv[1]).resolve() / "src/common/nx2_sampler.cpp"
text = path.read_text()
if "NX2 sampler (Linux)" in text:
    print("apply-nx2-android-sampler: already applied")
    sys.exit(0)

old = """#else

namespace Nx2Sampler {
void StartFromEnvironment() {}
std::string Sample(const char*, double, const std::string&) {
    return "the sampler is Windows only";
}
} // namespace Nx2Sampler

#endif
"""
if text.count(old) != 1:
    sys.exit("apply-nx2-android-sampler: tail not as expected")

new = r'''#elif defined(__linux__) && (defined(__aarch64__) || defined(__x86_64__))

// NX2 sampler (Linux) (scripts/apply-nx2-android-sampler.py)
#include <algorithm>
#include <atomic>
#include <cerrno>
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <map>
#include <mutex>
#include <string>
#include <thread>
#include <tuple>
#include <utility>
#include <vector>

#include <dirent.h>
#include <signal.h>
#include <sys/syscall.h>
#include <sys/uio.h>
#include <time.h>
#include <ucontext.h>
#include <unistd.h>

#include "common/logging/log.h"
#include "video_core/nx2_live_switch.h"

#ifndef sigev_notify_thread_id
#define sigev_notify_thread_id _sigev_un._tid
#endif

namespace Nx2Sampler {
namespace {

constexpr int MaxFrames = 20;
struct RawSample {
    std::uint32_t tid;
    std::uint32_t depth;
    std::uint64_t lr;
    std::uint64_t frames[MaxFrames];
};

RawSample* g_buffer = nullptr;
std::uint32_t g_capacity = 0;
std::atomic<std::uint32_t> g_next{0};
std::atomic<bool> g_active{false};
std::atomic<bool> g_readv_ok{true};
pid_t g_pid = 0;

void Handler(int, siginfo_t*, void* raw) {
    if (!g_active.load(std::memory_order_relaxed)) {
        return;
    }
    const int saved_errno = errno;
    const std::uint32_t index = g_next.fetch_add(1, std::memory_order_relaxed);
    if (index < g_capacity) {
        const auto* const uc = static_cast<const ucontext_t*>(raw);
        const auto& mc = uc->uc_mcontext;
        RawSample& sample = g_buffer[index];
        sample.tid = static_cast<std::uint32_t>(syscall(SYS_gettid));
#if defined(__aarch64__)
        sample.lr = mc.regs[30];
        sample.frames[0] = mc.pc;
        std::uint64_t fp = mc.regs[29];
        std::uint64_t low = mc.sp;
#else
        sample.lr = 0;
        sample.frames[0] = static_cast<std::uint64_t>(mc.gregs[REG_RIP]);
        std::uint64_t fp = static_cast<std::uint64_t>(mc.gregs[REG_RBP]);
        std::uint64_t low = static_cast<std::uint64_t>(mc.gregs[REG_RSP]);
#endif
        std::uint32_t depth = 1;
        while (depth < MaxFrames && g_readv_ok.load(std::memory_order_relaxed)) {
            if ((fp & 7) != 0 || fp < low || fp - low > (std::uint64_t{4} << 20)) {
                break;
            }
            std::uint64_t record[2];
            struct iovec local{record, sizeof(record)};
            struct iovec remote{reinterpret_cast<void*>(fp), sizeof(record)};
            const long got = syscall(SYS_process_vm_readv, g_pid, &local, 1, &remote, 1, 0);
            if (got != static_cast<long>(sizeof(record))) {
                if (got < 0 && (errno == EPERM || errno == ENOSYS)) {
                    g_readv_ok.store(false, std::memory_order_relaxed);
                }
                break;
            }
            if (record[1] == 0) {
                break;
            }
            sample.frames[depth++] = record[1];
            low = fp + 16;
            fp = record[0];
        }
        sample.depth = depth;
    }
    errno = saved_errno;
}

struct Module {
    std::uint64_t begin;
    std::uint64_t end;
    std::uint64_t base; // lowest mapping of the same file
    int id;
    bool file;
};

struct Target {
    pid_t tid;
    std::string name;
    int timer{};
    bool armed{};
};

bool Matches(const std::vector<std::string>& patterns, const std::string& name) {
    for (const std::string& pattern : patterns) {
        if (!pattern.empty() && pattern.back() == '*') {
            if (name.compare(0, pattern.size() - 1, pattern, 0, pattern.size() - 1) == 0) {
                return true;
            }
        } else if (pattern == name) {
            return true;
        }
    }
    return false;
}

std::vector<std::string> SplitNames(const char* names) {
    std::vector<std::string> out;
    std::string current;
    for (const char* p = names != nullptr ? names : ""; ; ++p) {
        if (*p == ',' || *p == '\0') {
            if (!current.empty()) {
                out.push_back(current);
            }
            current.clear();
            if (*p == '\0') {
                break;
            }
        } else {
            current.push_back(*p);
        }
    }
    return out;
}

std::string SampleThreads(const std::vector<std::string>& patterns, double seconds, int hz,
                          const std::string& out) {
    static std::mutex run_mutex;
    std::scoped_lock run_lock{run_mutex};
    g_pid = getpid();
    hz = std::clamp(hz, 10, 2000);
    seconds = std::clamp(seconds, 1.0, 120.0);

    std::vector<Target> targets;
    const pid_t self = static_cast<pid_t>(syscall(SYS_gettid));
    if (DIR* const dir = opendir("/proc/self/task")) {
        while (const dirent* const entry = readdir(dir)) {
            const pid_t tid = static_cast<pid_t>(std::atoi(entry->d_name));
            if (tid <= 0 || tid == self) {
                continue;
            }
            char path[64];
            std::snprintf(path, sizeof(path), "/proc/self/task/%d/comm", tid);
            char comm[32]{};
            if (std::FILE* const file = std::fopen(path, "r")) {
                if (std::fgets(comm, sizeof(comm), file) != nullptr) {
                    comm[std::strcspn(comm, "\n")] = '\0';
                }
                std::fclose(file);
            }
            if (Matches(patterns, comm)) {
                targets.push_back(Target{tid, comm});
            }
        }
        closedir(dir);
    }
    if (targets.empty()) {
        return "no thread matches";
    }

    const std::uint32_t capacity =
        static_cast<std::uint32_t>(std::min<double>(seconds * hz * 16.0, 400000.0));
    std::vector<RawSample> buffer(capacity);
    g_buffer = buffer.data();
    g_capacity = capacity;
    g_next.store(0);

    static bool installed = false;
    if (!installed) {
        struct sigaction action {};
        action.sa_sigaction = Handler;
        action.sa_flags = SA_SIGINFO | SA_RESTART;
        sigemptyset(&action.sa_mask);
        sigaction(SIGPROF, &action, nullptr);
        installed = true;
    }
    g_active.store(true);
    const long interval_ns = 1000000000L / hz;
    int armed = 0;
    for (Target& target : targets) {
        // The thread's own CPU clock: MAKE_THREAD_CPUCLOCK(tid, CPUCLOCK_SCHED).
        const clockid_t clock = static_cast<clockid_t>(((~static_cast<unsigned>(target.tid)) << 3) | 2 | 4);
        struct sigevent event {};
        event.sigev_notify = SIGEV_THREAD_ID;
        event.sigev_signo = SIGPROF;
        event.sigev_notify_thread_id = target.tid;
        if (syscall(SYS_timer_create, clock, &event, &target.timer) != 0) {
            continue;
        }
        struct itimerspec spec {};
        spec.it_interval.tv_nsec = interval_ns;
        spec.it_value.tv_nsec = interval_ns;
        if (syscall(SYS_timer_settime, target.timer, 0, &spec, nullptr) == 0) {
            target.armed = true;
            ++armed;
        } else {
            syscall(SYS_timer_delete, target.timer);
        }
    }
    std::this_thread::sleep_for(std::chrono::duration<double>(seconds));
    for (Target& target : targets) {
        if (target.armed) {
            syscall(SYS_timer_delete, target.timer);
        }
    }
    std::this_thread::sleep_for(std::chrono::milliseconds{100});
    g_active.store(false);
    std::this_thread::sleep_for(std::chrono::milliseconds{50});
    const std::uint32_t taken = std::min(g_next.load(), capacity);

    // Modules: executable mappings.
    std::vector<Module> modules;
    std::vector<std::string> module_names;
    std::map<std::string, std::uint64_t> file_base;
    if (std::FILE* const maps = std::fopen("/proc/self/maps", "r")) {
        char line[1024];
        std::map<std::string, int> ids;
        while (std::fgets(line, sizeof(line), maps) != nullptr) {
            unsigned long long begin = 0, end = 0, offset = 0;
            char perms[8]{};
            int consumed = 0;
            if (std::sscanf(line, "%llx-%llx %7s %llx %*s %*s %n", &begin, &end, perms, &offset,
                            &consumed) < 4) {
                continue;
            }
            std::string name = consumed > 0 ? line + consumed : "";
            while (!name.empty() && (name.back() == '\n' || name.back() == ' ')) {
                name.pop_back();
            }
            const bool file = !name.empty() && name[0] == '/';
            if (file) {
                const auto it = file_base.find(name);
                if (it == file_base.end()) {
                    file_base.emplace(name, begin - offset);
                }
            }
            if (perms[2] != 'x') {
                continue;
            }
            if (name.empty()) {
                name = "[anon exec]";
            }
            auto [it, added] = ids.try_emplace(name, static_cast<int>(module_names.size()));
            if (added) {
                module_names.push_back(name);
            }
            modules.push_back(Module{begin, end, file ? file_base[name] : 0, it->second, file});
        }
        std::fclose(maps);
    }
    const auto locate = [&](std::uint64_t address) -> std::pair<int, std::uint64_t> {
        for (const Module& module : modules) {
            if (address >= module.begin && address < module.end) {
                return {module.id, module.file ? address - module.base : 0};
            }
        }
        return {-1, 0};
    };

    std::map<pid_t, int> thread_index;
    std::vector<std::uint32_t> thread_samples(targets.size());
    for (size_t i = 0; i < targets.size(); ++i) {
        thread_index[targets[i].tid] = static_cast<int>(i);
    }
    using Location = std::pair<int, std::uint64_t>;
    std::map<std::vector<Location>, int> chains;
    struct Key {
        int thread;
        int chain;
        Location pc;
        Location lr;
        bool operator<(const Key& other) const {
            return std::tie(thread, chain, pc, lr) <
                   std::tie(other.thread, other.chain, other.pc, other.lr);
        }
    };
    std::map<Key, std::uint32_t> counts;
    for (std::uint32_t i = 0; i < taken; ++i) {
        const RawSample& sample = buffer[i];
        const auto found = thread_index.find(static_cast<pid_t>(sample.tid));
        if (found == thread_index.end() || sample.depth == 0) {
            continue;
        }
        ++thread_samples[found->second];
        std::vector<Location> chain;
        for (std::uint32_t frame = 1; frame < sample.depth; ++frame) {
            chain.push_back(locate(sample.frames[frame]));
        }
        const int chain_id =
            chains.try_emplace(std::move(chain), static_cast<int>(chains.size())).first->second;
        ++counts[Key{found->second, chain_id, locate(sample.frames[0]), locate(sample.lr)}];
    }

    std::FILE* const file = std::fopen(out.c_str(), "w");
    if (file == nullptr) {
        g_buffer = nullptr;
        g_capacity = 0;
        return "cannot write " + out;
    }
    std::fprintf(file, "NX2SAMPLES 1 seconds=%.1f hz=%d taken=%u capacity=%u armed=%d readv=%d\n",
                 seconds, hz, taken, capacity, armed, g_readv_ok.load() ? 1 : 0);
    for (size_t i = 0; i < module_names.size(); ++i) {
        std::fprintf(file, "M %zu %s\n", i, module_names[i].c_str());
    }
    for (size_t i = 0; i < targets.size(); ++i) {
        if (thread_samples[i] != 0) {
            std::fprintf(file, "T %zu %d %u %s\n", i, targets[i].tid, thread_samples[i],
                         targets[i].name.c_str());
        }
    }
    for (const auto& [chain, id] : chains) {
        std::fprintf(file, "C %d", id);
        for (const Location& location : chain) {
            std::fprintf(file, " %d.%llx", location.first,
                         static_cast<unsigned long long>(location.second));
        }
        std::fputc('\n', file);
    }
    for (const auto& [key, count] : counts) {
        std::fprintf(file, "S %d %d %d.%llx %d.%llx %u\n", key.thread, key.chain, key.pc.first,
                     static_cast<unsigned long long>(key.pc.second), key.lr.first,
                     static_cast<unsigned long long>(key.lr.second), count);
    }
    std::fclose(file);
    g_buffer = nullptr;
    g_capacity = 0;
    LOG_INFO(Common, "NX2_SAMPLE done: {} samples of {} threads ({} timers) over {:.0f} s at {} Hz -> {}",
             taken, targets.size(), armed, seconds, hz, out);
    return "written " + out;
}

double EnvSeconds(const char* name, double fallback) {
    const char* const value = std::getenv(name);
    return value != nullptr && *value != '\0' ? std::atof(value) : fallback;
}

constexpr const char* DefaultOut =
    "/storage/emulated/0/Android/data/dev.eden.eden_emulator/files/nx2_samples.txt";

} // Anonymous namespace

std::string Sample(const char* names, double seconds, const std::string& out) {
    return SampleThreads(SplitNames(names), seconds, 250, out);
}

void StartFromEnvironment() {
    static std::atomic<bool> started{false};
    if (started.exchange(true)) {
        return;
    }
    // Live trigger: EDEN_NX2_SAMPLE_NOW=<token>:<seconds>:<hz>:<names>
    std::thread{[] {
        std::string last = VideoCommon::Nx2LiveSwitch("EDEN_NX2_SAMPLE_NOW");
        for (;;) {
            std::this_thread::sleep_for(std::chrono::seconds{2});
            const std::string value = VideoCommon::Nx2LiveSwitch("EDEN_NX2_SAMPLE_NOW");
            if (value.empty() || value == last) {
                continue;
            }
            last = value;
            const size_t a = value.find(':');
            const size_t b = a == std::string::npos ? a : value.find(':', a + 1);
            const size_t c = b == std::string::npos ? b : value.find(':', b + 1);
            if (c == std::string::npos) {
                continue;
            }
            const double seconds = std::atof(value.substr(a + 1, b - a - 1).c_str());
            const int hz = std::atoi(value.substr(b + 1, c - b - 1).c_str());
            SampleThreads(SplitNames(value.substr(c + 1).c_str()), seconds, hz, DefaultOut);
        }
    }}.detach();
    const char* const names = std::getenv("EDEN_NX2_SAMPLE");
    if (names == nullptr || *names == '\0') {
        return;
    }
    std::thread{[patterns = SplitNames(names), start = EnvSeconds("EDEN_NX2_SAMPLE_START", 60.0),
                 seconds = EnvSeconds("EDEN_NX2_SAMPLE_SECONDS", 30.0)] {
        std::this_thread::sleep_for(std::chrono::duration<double>(start));
        SampleThreads(patterns, seconds, 250, DefaultOut);
    }}.detach();
}

} // namespace Nx2Sampler

#else

namespace Nx2Sampler {
void StartFromEnvironment() {}
std::string Sample(const char*, double, const std::string&) {
    return "the sampler is not available on this platform";
}
} // namespace Nx2Sampler

#endif
'''
path.write_text(text.replace(old, new, 1))
print("apply-nx2-android-sampler: applied")
