# Eden NX2 Android

Experimental Android/ARM64 build of the Eden NX2 fork, targeting devices such as the AYN Odin 3 Ultra. The goal is to retain Eden's existing Nintendo Switch support while adding the NX2 / Switch 2 work in the same APK.

This repository is an experimental community build project. It is not an official Eden release.

## Goals

- Preserve Eden's Android frontend and Android-specific features.
- Preserve custom Adreno GPU driver loading, including Turnip support where supported by Eden.
- Integrate the NX2 / Switch 2 core work (now carried by Lichii, see below).
- Produce installable arm64-v8a APK artifacts through GitHub Actions.
- Keep diagnostic logging enabled for early Android/Odin testing.

## Which build to use

- **`main`** (releases `build-N`, marked "latest", followed by the in-app updater) is the recommended build.
  From build 178 it carries the same code as the test builds, without the test-only profilers.
- **Test builds** (`lichii-test-N` pre-releases, from the `claude/lichii-test` branch) get new changes first.
  They are not marked "latest"; download the APK from the
  [releases page](https://github.com/Bluesguitartravis-droid/eden-nx2-android/releases).

Both are built from **Lichii** (zortos293/Lichii `nx2` @ `a7c672a`, the continuation of Eglantine NX2) with:
- an ARM64 macro JIT ported from godpow's Eglantine PR #503;
- this repo's Android patches (see [docs/LICHII_BASE.md](docs/LICHII_BASE.md)) and Adreno performance work:
  host-mapped GPU buffers on unified memory, tensor-core (HMMA) emulation through workgroup memory with
  unrolled loops, NCE handling of unmapped memory accesses, reduced-size terrain texture arrays, pointer-load
  shaders that read their buffer addresses once per invocation (about 5 ms less GPU time per frame in Ocarina
  of Time), per-primitive outputs in mesh-shader emulation, and frame-threaded movie decoding;
- **Precache shaders (Switch 2 games)** and **Build all cached shaders** in Settings > Graphics (also per game):
  the precache takes every compute shader out of a Switch 2 game's files and builds it on the loading screen
  (a few minutes the first time, and after a driver change); the loading screen shows the step, a count and
  the time left;
- a flight recorder (Save report in the in-game menu): logs, memory and thermal samples and screenshots in one
  ZIP, and a dialog when a game itself aborts;
- CPU translator (Dynarmic on ARM64) speed-ups from December 2026: a fast block lookup and dispatch, the game's
  atomic operations and clock reads translated inline instead of calling out, and fewer system calls on the GPU
  threads;
- 32-bit buffer offsets for the character vertex shaders' global loads on Adreno (`EDEN_NX2_GMEM_LO32`, on by
  default): Ocarina of Time's Kakariko Village went from ~12 to ~20 FPS and Castle Town from ~16 to ~24;
- FSR 3.1 in place of Ocarina of Time's own upscaling network (`EDEN_NX2_DLSS_REPLACEMENT=fsr`);
- extra logging: every 10 s the log records frame rate and frame-time percentiles (`NX2_FRAMES`), GPU load
  (`NX2_GPU`), CPU clocks (`NX2_CPU`), memory (`NX2_PROC`) and thermal state, and at exit a one-line summary
  (`NX2_SUMMARY`).

## Game status

Measured on the AYN Odin 3 / Odin 3 Ultra (Snapdragon 8 Elite class, Adreno 830, 24 GB) with a Turnip driver.
Ocarina of Time's figures are from December 3-4, 2026 with a mild CPU underclock (2.75 / 3.07 GHz) for heat.
Figures come from the logs of single play sessions, so treat them as indicative.

| Game | Status | Performance |
| --- | --- | --- |
| Donkey Kong Bananza | Playable in levels; some fur flicker/stretching | 15-20 FPS in busy areas, 25-29 in lighter ones (NCE); 17-20 on Dynarmic. 60 FPS title screen. Was ~4 FPS on build 99. |
| Mario Kart World | Races run; mesh-shader scenery is drawn since build 162. Large flat stripes appear on every Turnip version tested (not on Qualcomm's driver, which has black ground instead) | ~20 FPS in a race, 60 in the fly-over and menus |
| The Legend of Zelda: Ocarina of Time (.nup) | Playable on Dynarmic (NCE is slower). Played from Kokiri Forest through Dodongo's Cavern and its boss. Open glitches: ground shimmer and shadow flicker on Death Mountain, an occasional white/purple glow over Link. A session reached 16.5 GB of memory without being closed | Odin 3, build 330, no frame cap, FSR on: 30-40 FPS in Dodongo's Cavern and on Death Mountain trail, 27-30 at Lon Lon Ranch, 22-26 in Hyrule Field at night, ~24 in Castle Town market by day, ~20 in Kakariko at night (measured on 318). 60 FPS video and menus |
| Mario Tennis Fever | Playable: a full match plays through; some textures pop in and out | Never below 50 FPS in a full match (builds 120-127; not re-measured) |
| The Legend of Zelda: Tears of the Kingdom (Switch 1) | Playable | Locked 30 FPS (build 145) |
| Star Fox | Gets in-game; dialogue stutters while shaders build for the first time; some texture flashing | 30 FPS between shader stalls |
| Yoshi and the Mysterious Book | The 3D world renders since build 160 (Lichii base) | - |
| Fire Emblem: Fortune's Weave | Under test | - |

Known open problems: Mario Kart World's stripes on Turnip, Ocarina of Time's glitches above and its busy towns
(the frame there is spread over the game's main thread, two GPU emulation threads and the GPU, none of them
saturated), the GameChat and camera services are placeholders. NPU upscaling (as in Winlator-NeuralScale) was
tried: the Odin 3's firmware gives apps no access to the NPU, so it is not in the build.

## GPU driver

The figures above use **Turnip NX2 3**, this repo's own build of Mesa's open-source Turnip driver for the
Adreno 8xx (A830 in the Odin 3):

- Download: [`Turnip_NX2_3.zip`](https://github.com/Bluesguitartravis-droid/eden-nx2-android/releases/tag/turnip-nx2-3)
  (release `turnip-nx2-3`). Install it in Eden from Settings > GPU Driver Manager, then pick it for the game
  (Ocarina of Time uses it through its own per-game settings).
- Built from Mesa `ea263eeb80f3` (main of Nov 29, 2026, Vulkan 1.4.368) with the A8xx recipe of
  [StevenMXZ/Adreno-Tools-Drivers](https://github.com/StevenMXZ/Adreno-Tools-Drivers) at `a4255176`, Android's
  strict mode off (so `VK_EXT_mesh_shader` is exposed), by `.github/workflows/turnip-build.yml`
  (settings in `turnip/config.env`).
- For Ocarina of Time keep `EDEN_NX2_FORCE_MESH_FALLBACK=1` in the switches file: Eden's own mesh-shader
  emulation ran ~4 % faster than the driver's mesh shaders on this driver.
- Turnip Gen8 V39 also works; Qualcomm's stock driver does not draw Mario Kart World's ground.

## Tips

- Launch Switch 2 games as loose folders (or .nup); Switch 2 games inside NSPs are not detected. Folder games
  can be started from the game list since build 145.
- After changing the Turnip driver version, a game rebuilds its shaders. For Switch 2 games, turn on
  Precache shaders (per game) to do that on the loading screen instead of during play.
- Settings > Graphics > Hacks > Pipeline Worker Threads (default 2) speeds up shader building; some Turnip
  versions lose the device with many threads, so go back to 2 if that happens.
- Fully close the app before switching a game's CPU backend (NCE / Dynarmic).
- Test switches for debugging live in `Android/data/dev.eden.eden_emulator/files/nx2_switches.txt`
  (`Download/nx2_switches.txt` is read only when that file is absent).
- Build 330's speed fixes each have an off switch if a game misbehaves: `EDEN_NX2_JIT_INLINE_EXCLUSIVE=0`,
  `EDEN_NX2_INLINE_CNTPCT=0`, `EDEN_NX2_GMEM_LO32=0`.

## History

- The previous Eglantine base (builds 80-85) is documented in [docs/EGLANTINE_BASE.md](docs/EGLANTINE_BASE.md).
- The previous SX2A v0.3.2 baseline (build 69) is documented in [docs/SX2A_BASE.md](docs/SX2A_BASE.md).
- Original NX2 source: https://git.eden-emu.dev/Takoroka/eden-nx2
