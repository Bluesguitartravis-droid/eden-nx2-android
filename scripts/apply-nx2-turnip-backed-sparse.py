#!/usr/bin/env python3
"""Turnip gets no unbacked sparse images (build 364).

Large images in Switch 2 sparse regions (Mario Kart World's 8192^2 and 16384^2 terrain masks,
title 1's layer pools) were left without memory where nothing had written them: unbound sparse
tiles, layers bound as they are written, and images over unwritten blocks. AMD's drivers already
fault on that ("the GPU hangs shortly after the first such draw") and were excluded.

Turnip on the Adreno 830 does the same: Mario Kart World lost the Vulkan device 30-110 s into its
title screen in 6 of 7 boots, with any mesh setting. With EDEN_NX2_SPARSE_UNBACKED=0 (sparse tiles
then share one zeroed block, the rest is backed normally) it ran 6+ minutes at the title and in
free roam without a loss. Texture cache ~8-9 GB, 15.7 GB of RAM still free. Bananza: still a
locked 30 at the Elder Court, 29.5-29.9 toward the sea.

This excludes Turnip by default. EDEN_NX2_SPARSE_UNBACKED=1 still allows unbacked images."""
from pathlib import Path
import sys

path = Path(sys.argv[1]).resolve() / "src/video_core/vulkan_common/vulkan_device.h"
text = path.read_text()
if "Turnip faults on them too" in text:
    print("apply-nx2-turnip-backed-sparse: already applied")
    sys.exit(0)
old = """        const VkDriverIdKHR id = GetDriverID();
        return id != VK_DRIVER_ID_AMD_PROPRIETARY && id != VK_DRIVER_ID_AMD_OPEN_SOURCE &&
               id != VK_DRIVER_ID_MESA_RADV;"""
new = """        const VkDriverIdKHR id = GetDriverID();
        // Turnip faults on them too: Mario Kart World lost the device at its title screen
        // (scripts/apply-nx2-turnip-backed-sparse.py).
        return id != VK_DRIVER_ID_AMD_PROPRIETARY && id != VK_DRIVER_ID_AMD_OPEN_SOURCE &&
               id != VK_DRIVER_ID_MESA_RADV && id != VK_DRIVER_ID_MESA_TURNIP;"""
if text.count(old) != 1:
    raise SystemExit("apply-nx2-turnip-backed-sparse: anchor not found")
path.write_text(text.replace(old, new))
print("apply-nx2-turnip-backed-sparse: applied")
