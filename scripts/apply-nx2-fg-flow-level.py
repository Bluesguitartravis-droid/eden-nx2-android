#!/usr/bin/env python3
"""Frame generation (optical flow) searches motion on a 5-level luma pyramid whose finest level is
half the presented size (960x540 on the Odin). That finest search reads ~1,400 luma texels per
pixel and cost ~8 ms of GPU per game frame in Ocarina (frame trace Dec 1: game busy 45.5 ms with
frame gen off, 53.3 ms on, same draws), which took the game from a locked 20 to ~17.5 fps.

EDEN_NX2_FG_FLOW_LEVEL=n stops the search at pyramid level n (default 1 = quarter size, 480x270;
0 = the original). The interpolation samples that level's motion (it divides by the motion
texture's own size, so motion stays in UV units) with its bilinear sampler. Read live each frame."""
from pathlib import Path
import sys

path = Path(sys.argv[1]).resolve() / "src/video_core/renderer_vulkan/present/optical_flow_frame_gen.cpp"
text = path.read_text()
if "EDEN_NX2_FG_FLOW_LEVEL" in text:
    print("apply-nx2-fg-flow-level: already applied")
    sys.exit(0)


def replace(old: str, new: str) -> None:
    global text
    if text.count(old) != 1:
        sys.exit(f"apply-nx2-fg-flow-level: anchor not found: {old[:60]!r}")
    text = text.replace(old, new, 1)


replace(
    "u32 GroupCount(u32 size) {\n",
    '''/// NX2 (scripts/apply-nx2-fg-flow-level.py): the finest pyramid level the motion search reaches.
size_t Nx2FlowStartLevel(size_t levels) {
    size_t level = 1;
    if (const char* const value = std::getenv("EDEN_NX2_FG_FLOW_LEVEL")) {
        char* end = nullptr;
        const unsigned long parsed = std::strtoul(value, &end, 10);
        if (end != value) {
            level = static_cast<size_t>(parsed);
        }
    }
    return (std::min)(level, levels - 1);
}

u32 GroupCount(u32 size) {
''',
)

replace(
    "    cmdbuf.BindPipeline(VK_PIPELINE_BIND_POINT_COMPUTE, *m_search_pipeline);\n"
    "    for (size_t level = FLOW_LEVELS; level-- > 0;) {\n",
    "    const size_t nx2_start = Nx2FlowStartLevel(FLOW_LEVELS);\n"
    "    cmdbuf.BindPipeline(VK_PIPELINE_BIND_POINT_COMPUTE, *m_search_pipeline);\n"
    "    for (size_t level = FLOW_LEVELS; level-- > nx2_start;) {\n",
)
replace(
    "                                 .subpixel = level == 0 ? 1 : 0,\n",
    "                                 .subpixel = level == nx2_start ? 1 : 0,\n",
)
replace(
    "        CreateWriteDescriptorSet(image_infos, *m_linear_sampler, *m_levels[0].motion_view, set, 2),\n",
    "        CreateWriteDescriptorSet(image_infos, *m_linear_sampler,\n"
    "                                 *m_levels[Nx2FlowStartLevel(FLOW_LEVELS)].motion_view, set, 2),\n",
)

if "#include <cstdlib>" not in text:
    first_include = text.index("#include")
    text = text[:first_include] + "#include <cstdlib>\n" + text[first_include:]

path.write_text(text)
print("apply-nx2-fg-flow-level: applied")
