#!/usr/bin/env python3
"""NPU experiment, milestone 1 (build 321): EDEN_NX2_NPU_PROBE=1 checks whether the Hexagon NPU
(Qualcomm QNN HTP) can start inside Eden's process. See scripts/nx2-npu/nx2_npu_probe.cpp.

Usage: apply-nx2-npu-probe.py <upstream> <qnn-lib-dir>
<qnn-lib-dir> holds libQnnHtp.so, libQnnHtpV79Stub.so, libQnnHtpV79Skel.so and libQnnSystem.so
from Qualcomm's QAIRT SDK (downloaded by the workflow; Qualcomm's files are not kept in this repo).
They go into the APK next to Eden's own libraries (jniLibs, extracted at install).
Run after apply-nx2-android-sampler.py (the probe starts from Nx2Sampler::StartFromEnvironment)."""
from pathlib import Path
import shutil
import sys

root = Path(sys.argv[1]).resolve()
qnn = Path(sys.argv[2]).resolve()
here = Path(__file__).resolve().parent / "nx2-npu"
common = root / "src/common"

for name in ("nx2_npu_probe.cpp", "nx2_qnn_abi.h"):
    shutil.copyfile(here / name, common / name)

cmake = common / "CMakeLists.txt"
text = cmake.read_text()
if "nx2_npu_probe.cpp" not in text:
    old = "    nx2_sampler.h\n"
    if text.count(old) != 1:
        sys.exit("apply-nx2-npu-probe: common/CMakeLists.txt anchor not found")
    cmake.write_text(text.replace(old, old + "    nx2_npu_probe.cpp\n    nx2_qnn_abi.h\n", 1))

sampler = common / "nx2_sampler.cpp"
text = sampler.read_text()
if "Nx2NpuProbe" not in text:
    include = '#include "common/nx2_sampler.h"\n'
    trigger = "    // Live trigger: EDEN_NX2_SAMPLE_NOW=<token>:<seconds>:<hz>:<names>\n"
    if text.count(include) != 1 or text.count(trigger) != 1:
        sys.exit("apply-nx2-npu-probe: nx2_sampler.cpp anchors not found (run apply-nx2-android-sampler.py first)")
    text = text.replace(include, include + "\nnamespace Nx2NpuProbe {\nvoid StartFromEnvironment();\n}\n", 1)
    text = text.replace(trigger, "    Nx2NpuProbe::StartFromEnvironment();\n" + trigger, 1)
    sampler.write_text(text)

jni = root / "src/android/app/src/main/jniLibs/arm64-v8a"
jni.mkdir(parents=True, exist_ok=True)
for name in ("libQnnHtp.so", "libQnnHtpV79Stub.so", "libQnnHtpV79Skel.so", "libQnnSystem.so"):
    src = qnn / name
    if not src.is_file():
        sys.exit(f"apply-nx2-npu-probe: {src} missing")
    shutil.copyfile(src, jni / name)
    print(f"apply-nx2-npu-probe: {name} {src.stat().st_size} bytes")

gradle = root / "src/android/app/build.gradle.kts"
text = gradle.read_text()
if "libQnn" not in text:
    old = "        jniLibs.useLegacyPackaging = true\n"
    if text.count(old) != 1:
        sys.exit("apply-nx2-npu-probe: build.gradle.kts packaging anchor not found")
    # The Hexagon skeleton is not an ARM library: keep Qualcomm's files exactly as shipped.
    text = text.replace(old, old + '        jniLibs.keepDebugSymbols += "**/libQnn*.so"\n', 1)
    gradle.write_text(text)
manifest = root / "src/android/app/src/main/AndroidManifest.xml"
text = manifest.read_text()
if "libcdsprpc.so" not in text:
    # Android only lets an app load a vendor's public library (FastRPC, the NPU's transport)
    # when the manifest names it (build 321/322: "libcdsprpc.so not found" in clns-7).
    old = "    </application>"
    if text.count(old) != 1:
        sys.exit("apply-nx2-npu-probe: AndroidManifest </application> anchor not found")
    text = text.replace(old, '        <uses-native-library android:name="libcdsprpc.so" android:required="false" />\n' + old, 1)
    manifest.write_text(text)
print("apply-nx2-npu-probe: applied")
