#!/usr/bin/env python3
"""ADPF: keep living threads in the performance hint sessions across game sessions.

ADPF::Shutdown (called when a game session ends) closed the hint sessions and cleared their
thread lists. Threads that outlive a game session (HostTiming: CoreTiming lives in the
process-wide System; GPUSnapshot) had joined the Render session once, at creation, and were
never added again, so every game session after the first ran them without the hint boost.
Shutdown now closes the sessions but keeps the threads that are still alive; the next
AddCurrentThread opens a new session with them. EDEN_NX2_ADPF_KEEP=0 restores the old behaviour.
"""
from pathlib import Path
import sys

path = Path(sys.argv[1]).resolve() / "src/common/adpf.cpp"
text = path.read_text()
if "NX2 ADPF keep" in text:
    print("apply-nx2-adpf-keep-threads: already applied")
    sys.exit(0)

old = """    std::scoped_lock lock{g_mutex};
    for (SessionState& state : g_sessions) {
        CloseLocked(state);
        state.threads.clear();
        state.unsupported = false;
    }
}
"""
new = """    // NX2 ADPF keep (scripts/apply-nx2-adpf-keep-threads.py): threads that outlive the game
    // session stay listed, so the next session's first AddCurrentThread includes them.
    static const bool keep = [] {
        const char* const value = std::getenv("EDEN_NX2_ADPF_KEEP");
        return value == nullptr || value[0] != '0';
    }();
    std::scoped_lock lock{g_mutex};
    size_t kept = 0;
    for (SessionState& state : g_sessions) {
        CloseLocked(state);
        if (keep) {
            std::erase_if(state.threads, [](pid_t tid) {
                char task[48];
                std::snprintf(task, sizeof(task), "/proc/self/task/%d", static_cast<int>(tid));
                return access(task, F_OK) != 0;
            });
            kept += state.threads.size();
        } else {
            state.threads.clear();
        }
        state.unsupported = false;
    }
    if (keep) {
        LOG_INFO(Common, "ADPF: game session ended, {} living threads kept for the next one", kept);
    }
}
"""
if text.count(old) != 1:
    sys.exit(f"apply-nx2-adpf-keep-threads: anchor found {text.count(old)} times")
text = text.replace(old, new, 1)
anchor = "#include <dlfcn.h>\n"
if text.count(anchor) != 1:
    sys.exit("apply-nx2-adpf-keep-threads: include anchor")
text = text.replace(anchor, "#include <cstdio>\n#include <cstdlib>\n" + anchor, 1)
path.write_text(text)
print("apply-nx2-adpf-keep-threads: applied")
