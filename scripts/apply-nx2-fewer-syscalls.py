#!/usr/bin/env python3
"""Two system-call hot spots found with the Android sampler (build 315, Hyrule Field):

1. GPUSnapshot (video_core/dma_pusher.cpp): its idle spin called sched_yield (CopierPause is
   std::this_thread::yield() off x86): 97 % of the thread's 370-460 ms/s was that system call.
   On ARM64 the pause is now the `isb` instruction; the thread sleeps after its 2,048 spins.
   EDEN_NX2_SNAPSHOT_YIELD=1 restores the system call (read once).
2. Worker wake-ups (vk_rasterizer.cpp FlushWork): Android dispatched recorded commands to the
   Vulkan worker every 4 draws, and each dispatch that finds the worker asleep wakes it with a
   system call: 12 % of the GPU back thread. Commands only reach the GPU at the next submit, so
   the dispatch is now every EDEN_NX2_DISPATCH_DRAWS draws (default 32 as on desktop; a power
   of two from 4 to 256, read once; 4 = the old cadence).
"""
from pathlib import Path
import sys

src = Path(sys.argv[1]).resolve() / "src/video_core"


def patch(path, pairs, marker):
    text = path.read_text()
    if marker in text:
        print(f"apply-nx2-fewer-syscalls: {path.name} already applied")
        return
    for old, new in pairs:
        if text.count(old) != 1:
            sys.exit(f"apply-nx2-fewer-syscalls: {path.name}: anchor found {text.count(old)} times: {old[:60]!r}")
        text = text.replace(old, new, 1)
    path.write_text(text)


patch(src / "dma_pusher.cpp", [(
    """void CopierPause() {
#if defined(_M_X64) || defined(__x86_64__)
    _mm_pause();
#else
    std::this_thread::yield();
#endif
}
""",
    """void CopierPause() {
#if defined(_M_X64) || defined(__x86_64__)
    _mm_pause();
#elif defined(__aarch64__)
    // NX2 snapshot pause (scripts/apply-nx2-fewer-syscalls.py)
    static const bool yield_call = [] {
        const char* const value = std::getenv("EDEN_NX2_SNAPSHOT_YIELD");
        return value != nullptr && value[0] == '1';
    }();
    if (yield_call) {
        std::this_thread::yield();
    } else {
        asm volatile("isb");
    }
#else
    std::this_thread::yield();
#endif
}
""")], "NX2 snapshot pause")

text = (src / "dma_pusher.cpp").read_text()
if "#include <cstdlib>" not in text:
    first = text.index("#include ")
    (src / "dma_pusher.cpp").write_text(text[:first] + "#include <cstdlib>\n" + text[first:])

patch(src / "renderer_vulkan/vk_rasterizer.cpp", [(
    """    auto action = SubmissionPolicy::Advance(draw_counter, native, android, budget, legacy_budget,
                                            pass_boundary);
""",
    """    auto action = SubmissionPolicy::Advance(draw_counter, native, android, budget, legacy_budget,
                                            pass_boundary);
#ifdef __ANDROID__
    // NX2 dispatch cadence (scripts/apply-nx2-fewer-syscalls.py): the policy asks for a dispatch
    // every 4 draws on Android; keep one in `every / 4` of them.
    if (action == SubmissionPolicy::Action::Dispatch) {
        static const u32 every = [] {
            const char* const value = std::getenv("EDEN_NX2_DISPATCH_DRAWS");
            u32 draws = value != nullptr ? static_cast<u32>(std::strtoul(value, nullptr, 10)) : 32U;
            draws = std::clamp(draws, 4U, 256U);
            u32 power = 4;
            while (power * 2 <= draws) {
                power *= 2;
            }
            return power;
        }();
        if ((draw_counter & (every - 1)) != every - 1) {
            action = SubmissionPolicy::Action::None;
        }
    }
#endif
""")], "NX2 dispatch cadence")
print("apply-nx2-fewer-syscalls: applied")
