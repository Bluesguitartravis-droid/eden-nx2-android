#!/usr/bin/env python3
"""Ocarina FSR: say why the scene depth is unsupported (build 340).

Travis, Dec 4 23:42 (house in Castle Town): "keeps switching resolution". Reproduced Dec 5 in the
Great Fairy's fountain save: about once a second the log has "the game's upscale draws frame N
(unsupported scene depth)" for ~5 frames, then FSR 3.1 starts again with a history reset. The
message now names the property that failed."""
from pathlib import Path
import sys

path = Path(sys.argv[1]).resolve() / "src/video_core/renderer_vulkan/vk_rasterizer.cpp"
text = path.read_text()
if "NX2 oot depth why" in text:
    print("apply-nx2-oot-depth-why: already applied")
    sys.exit(0)
old = """        depth.range != VideoCommon::SubresourceRange{} || backing->info.num_samples != 1) {
        return fail("unsupported scene depth");
    }
"""
new = """        depth.range != VideoCommon::SubresourceRange{} || backing->info.num_samples != 1) {
        // NX2 oot depth why (scripts/apply-nx2-oot-depth-why.py)
        return fail("unsupported scene depth",
                    !backing ? std::string{": no backing image"}
                             : fmt::format(": format {}, rescaled {}, view {}x{} base {}/{} extent "
                                           "{}/{}, image {}x{} samples {} levels {} layers {}",
                                           static_cast<u32>(depth.format), depth.IsRescaled(),
                                           depth.size.width, depth.size.height,
                                           depth.range.base.level, depth.range.base.layer,
                                           depth.range.extent.levels, depth.range.extent.layers,
                                           backing->info.size.width, backing->info.size.height,
                                           backing->info.num_samples,
                                           backing->info.resources.levels,
                                           backing->info.resources.layers));
    }
"""
if text.count(old) != 1:
    sys.exit("apply-nx2-oot-depth-why: anchor not found")
path.write_text(text.replace(old, new, 1))
print("apply-nx2-oot-depth-why: applied")
