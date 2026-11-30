#!/usr/bin/env python3
"""Turnip NX2: one logcat line (tag MESA) at physical-device setup saying what the driver decided
(chip, compute shared memory, mesh shader on/off), and one when the extension list is enumerated."""
from pathlib import Path

p = Path("src/freedreno/vulkan/tu_device.cc")
t = p.read_text()
old = "   get_device_extensions(device, &device->vk.supported_extensions);\n   tu_get_features(device, &device->vk.supported_features);\n"
new = old + ('   mesa_logi("NX2 turnip: %s chip_id=0x%llx chip=%d cs_shared_mem=%u mesh_ext=%d "\n'
             '             "mesh_feature=%d",\n'
             '             device->name, (unsigned long long) device->dev_id.chip_id,\n'
             '             (int) device->info->chip, (unsigned) device->info->cs_shared_mem_size,\n'
             '             (int) device->vk.supported_extensions.EXT_mesh_shader,\n'
             '             (int) device->vk.supported_features.meshShader);\n')
assert t.count(old) == 1
t = t.replace(old, new)
if '#include "util/log.h"' not in t:
    t = t.replace('#include "util/hex.h"\n', '#include "util/hex.h"\n#include "util/log.h"\n', 1)
p.write_text(t)

p = Path("src/vulkan/runtime/vk_physical_device.c")
t = p.read_text()
old = "   return vk_outarray_status(&out);\n}\n\nVKAPI_ATTR void VKAPI_CALL"
new = ('   if (pProperties) {\n'
       '      mesa_logi("NX2 turnip: device extensions enumerated: %u (mesh_shader %d)",\n'
       '                (unsigned) *pPropertyCount,\n'
       '                (int) pdevice->supported_extensions.EXT_mesh_shader);\n'
       '   }\n' + old)
assert t.count(old) == 1
t = t.replace(old, new)
if '#include "util/log.h"' not in t:
    t = t.replace('#include "vk_util.h"\n', '#include "vk_util.h"\n#include "util/log.h"\n', 1)
p.write_text(t)
print("nx2 probe log: applied")
