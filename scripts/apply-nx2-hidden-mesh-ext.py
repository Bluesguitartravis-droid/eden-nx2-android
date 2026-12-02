#!/usr/bin/env python3
"""Android's Vulkan loader only lists the device extensions it knows, so a Turnip build that
supports VK_EXT_mesh_shader (Turnip NX2: 185 extensions in the driver, 164 reach the app) looks
as if it had none. The loader does pass feature structs and unknown extension names through, so
ask the driver for the mesh shader features directly; when it reports task and mesh shaders, treat
the extension as present. EDEN_NX2_HIDDEN_MESH_EXT=0 turns this off."""
from pathlib import Path
import sys

path = Path(sys.argv[1]).resolve() / "src/video_core/vulkan_common/vulkan_device.cpp"
text = path.read_text()
if "EDEN_NX2_HIDDEN_MESH_EXT" in text:
    print("apply-nx2-hidden-mesh-ext: already applied")
    sys.exit(0)

anchor = "    // NX2: extension list and cooperative matrix shapes, once.\n"
if text.count(anchor) != 1:
    sys.exit("apply-nx2-hidden-mesh-ext: anchor not found")
block = '''#ifdef __ANDROID__
    // NX2 (scripts/apply-nx2-hidden-mesh-ext.py): VK_EXT_mesh_shader hidden by Android's loader.
    if (!supported_extensions.contains(VK_EXT_MESH_SHADER_EXTENSION_NAME)) {
        const char* const nx2_hidden{std::getenv("EDEN_NX2_HIDDEN_MESH_EXT")};
        if (nx2_hidden == nullptr || std::string_view{nx2_hidden} != "0") {
            VkPhysicalDeviceMeshShaderFeaturesEXT nx2_mesh{
                .sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_MESH_SHADER_FEATURES_EXT,
                .pNext = nullptr,
            };
            VkPhysicalDeviceFeatures2 nx2_probe{
                .sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_FEATURES_2,
                .pNext = &nx2_mesh,
            };
            physical.GetFeatures2(nx2_probe);
            if (nx2_mesh.taskShader && nx2_mesh.meshShader) {
                supported_extensions.insert(VK_EXT_MESH_SHADER_EXTENSION_NAME);
                LOG_INFO(Render_Vulkan, "NX2: the driver reports task and mesh shaders although "
                                        "VK_EXT_mesh_shader is not listed (Android loader); using it");
            }
        }
    }
#endif
'''
text = text.replace(anchor, block + anchor, 1)
path.write_text(text)
print("apply-nx2-hidden-mesh-ext: applied")
