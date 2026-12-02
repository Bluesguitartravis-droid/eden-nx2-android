#!/usr/bin/env python3
"""EDEN_NX2_VS_ONLY=<shader hash prefixes, comma separated> (live, like EDEN_NX2_SKIP_SHADERS):
draws whose pipeline has a listed shader still run their vertex shader, but with a zero-size
scissor, so no pixel reaches the fragment shader. Splits a draw's GPU cost into vertex and pixel
work (Kakariko, Dec 2: the character draws with the 5,400-instruction vertex shader bf5b5d00)."""
from pathlib import Path
import sys

src = Path(sys.argv[1]).resolve() / "src/video_core"

header = src / "nx2_live_switch.h"
text = header.read_text()
if "Nx2VsOnlyShaderHash" in text:
    print("apply-nx2-vs-only: nx2_live_switch.h already applied")
else:
    start = text.index("/// EDEN_NX2_SKIP_SHADERS: whether")
    end = text.index("} // namespace VideoCommon", start)
    func = text[start:end]
    if func.count('"EDEN_NX2_SKIP_SHADERS"') != 1 or func.count("Nx2SkipShaderHash") != 1:
        sys.exit("apply-nx2-vs-only: Nx2SkipShaderHash not as expected")
    copy = (func.replace("Nx2SkipShaderHash", "Nx2VsOnlyShaderHash")
                .replace('"EDEN_NX2_SKIP_SHADERS"', '"EDEN_NX2_VS_ONLY"')
                .replace("/// EDEN_NX2_SKIP_SHADERS: whether",
                         "/// EDEN_NX2_VS_ONLY (scripts/apply-nx2-vs-only.py): whether"))
    header.write_text(text[:end] + copy + text[end:])

ras = src / "renderer_vulkan/vk_rasterizer.cpp"
text = ras.read_text()
if "Nx2VsOnlyShaderHash" in text:
    print("apply-nx2-vs-only: vk_rasterizer.cpp already applied")
    sys.exit(0)
anchors = [
    "            UpdateOcarinaJitter();\n            UpdateDynamicStates(pipeline);\n        }\n",
    "            UpdateOcarinaJitter();\n            UpdateDynamicStates(pipeline);\n            verify_vertex_input = false;\n",
]
inject = ("            // NX2 VS only (scripts/apply-nx2-vs-only.py)\n"
          "            Nx2ApplyVsOnly(pipeline);\n")
for anchor in anchors:
    if text.count(anchor) != 1:
        sys.exit(f"apply-nx2-vs-only: draw anchor found {text.count(anchor)} times")
    lines = anchor.split("\n")
    # after the UpdateDynamicStates line
    new = lines[0] + "\n" + lines[1] + "\n" + inject + "\n".join(lines[2:])
    text = text.replace(anchor, new, 1)

func_anchor = "void RasterizerVulkan::UpdateScissorsState(Tegra::Engines::Maxwell3D::Regs& regs) {\n"
if text.count(func_anchor) != 1:
    sys.exit("apply-nx2-vs-only: UpdateScissorsState not found")
helper = '''void RasterizerVulkan::Nx2ApplyVsOnly(const GraphicsPipeline* pipeline) {
    bool listed = false;
    for (const u64 hash : pipeline->ShaderHashes()) {
        if (hash != 0 && VideoCommon::Nx2VsOnlyShaderHash(hash)) {
            listed = true;
            break;
        }
    }
    if (!listed) {
        return;
    }
    static std::atomic<u64> nx2_vs_only_draws{};
    const u64 count = nx2_vs_only_draws.fetch_add(1, std::memory_order_relaxed);
    if ((count & 0x3fff) == 0) {
        LOG_INFO(Render_Vulkan, "NX2 VS only: {} draws with a zero scissor so far", count + 1);
    }
    RecordDynamic([this](vk::CommandBuffer cmdbuf) {
        const u32 num_scissors = std::min<u32>(device.GetMaxViewports(), Maxwell::NumViewports);
        std::array<VkRect2D, Maxwell::NumViewports> scissor_list{};
        const vk::Span<VkRect2D> scissors(scissor_list.data(), num_scissors);
        cmdbuf.SetScissor(0, scissors);
    });
    // The next draw sets its own scissors again.
    DrawEngine().dirty.flags[Dirty::Scissors] = true;
}

'''
text = text.replace(func_anchor, helper + func_anchor, 1)
ras.write_text(text)

h = src / "renderer_vulkan/vk_rasterizer.h"
t = h.read_text()
a = "    void UpdateScissorsState(Tegra::Engines::Maxwell3D::Regs& regs);\n"
if t.count(a) != 1:
    sys.exit("apply-nx2-vs-only: header anchor")
h.write_text(t.replace(a, a + "    void Nx2ApplyVsOnly(const GraphicsPipeline* pipeline);\n", 1))
print("apply-nx2-vs-only: applied")
