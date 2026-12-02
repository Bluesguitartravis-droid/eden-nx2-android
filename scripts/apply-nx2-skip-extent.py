#!/usr/bin/env python3
"""EDEN_NX2_SKIP_EXTENT=<W>x<H>[,<W>x<H>...] (measurement aid, live): drop every draw whose depth
target or first colour target has one of the listed sizes, e.g. 1000x1000 for Ocarina's shadow
maps. Read again from the switches file every 2 s like EDEN_NX2_SKIP_SHADERS (needs that script
first: it provides nx2_live_switch.h and the skip counters). Used to price shadows as a whole."""
from pathlib import Path
import sys

root = Path(sys.argv[1]).resolve() / "src/video_core"
raster = root / "renderer_vulkan/vk_rasterizer.cpp"
text = raster.read_text()

marker = "// NX2 skip shaders (scripts/apply-nx2-skip-shaders.py)\n        Nx2ReportSkips();\n"
if marker not in text:
    sys.exit("apply-nx2-skip-extent: skip-shaders site not found")
if "EDEN_NX2_SKIP_EXTENT" in text:
    print("apply-nx2-skip-extent: already applied")
    sys.exit(0)

helper = '''
/// EDEN_NX2_SKIP_EXTENT (scripts/apply-nx2-skip-extent.py): the listed target sizes, parsed again
/// every 2 s; empty when unset.
bool Nx2SkipExtent(u32 width, u32 height) {
    static std::mutex mutex;
    static std::string parsed_from;
    static std::vector<std::pair<u32, u32>> sizes;
    static std::atomic<bool> active{false};
    static std::atomic<s64> refreshed_at{-1};
    const s64 now = std::chrono::duration_cast<std::chrono::milliseconds>(
                        std::chrono::steady_clock::now().time_since_epoch())
                        .count();
    if (now - refreshed_at.load(std::memory_order_relaxed) < 2000 &&
        !active.load(std::memory_order_relaxed)) {
        return false;
    }
    std::scoped_lock lock{mutex};
    if (now - refreshed_at.load(std::memory_order_relaxed) >= 2000) {
        refreshed_at.store(now, std::memory_order_relaxed);
        const std::string value = VideoCommon::Nx2LiveSwitch("EDEN_NX2_SKIP_EXTENT");
        if (value != parsed_from) {
            parsed_from = value;
            sizes.clear();
            size_t start = 0;
            while (start < value.size()) {
                size_t end = value.find(',', start);
                if (end == std::string::npos) {
                    end = value.size();
                }
                const std::string item = value.substr(start, end - start);
                const size_t x = item.find('x');
                if (x != std::string::npos) {
                    sizes.emplace_back(
                        static_cast<u32>(std::strtoul(item.substr(0, x).c_str(), nullptr, 10)),
                        static_cast<u32>(std::strtoul(item.substr(x + 1).c_str(), nullptr, 10)));
                }
                start = end + 1;
            }
            LOG_INFO(Render_Vulkan, "NX2_SKIP_EXTENT: {} size(s) ({})", sizes.size(), value);
        }
        active.store(!sizes.empty(), std::memory_order_relaxed);
    }
    for (const auto& [w, h] : sizes) {
        if (w == width && h == height) {
            return true;
        }
    }
    return false;
}
'''
anchor = "} // Anonymous namespace\n\ntemplate <typename Func>\nvoid RasterizerVulkan::PrepareDraw("
if anchor not in text:
    sys.exit("apply-nx2-skip-extent: PrepareDraw anchor not found")
text = text.replace(anchor, helper + anchor, 1)

# Match the pass's render area once the draw is configured (the Maxwell registers did not
# describe Ocarina's shadow maps: build 289 matched 2 draws a frame).
site = '    TraceRenderState(is_indexed, "configured", texture_cache.GetFramebuffer());\n'
if text.count(site) != 1:
    sys.exit("apply-nx2-skip-extent: configured site not found")
check = '''    if (const Framebuffer* const nx2_fb = texture_cache.GetFramebuffer()) {
        // NX2 skip extent (scripts/apply-nx2-skip-extent.py)
        const VkExtent2D area = nx2_fb->RenderArea();
        if (Nx2SkipExtent(area.width, area.height)) {
            nx2_skipped_draws.fetch_add(1, std::memory_order_relaxed);
            return;
        }
    }
''' + site
text = text.replace(site, check, 1)
raster.write_text(text)
print("apply-nx2-skip-extent: applied")
