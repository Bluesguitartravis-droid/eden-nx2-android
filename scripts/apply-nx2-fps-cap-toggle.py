#!/usr/bin/env python3
"""In-game quick settings: a "20 FPS cap" switch (Travis, Dec 1: a toggle for the cap he uses
with frame generation). It sets Eden's fps_limit setting to 20 or 0 for the running game (saved
per game like the other quick settings). nx2_gsv reads the setting at every present, so it
applies at once. EDEN_NX2_FPS_LIMIT, when set, still wins over the setting."""
from pathlib import Path
import sys

root = Path(sys.argv[1]).resolve() / "src/android/app/src/main"


def patch(rel, old, new):
    path = root / rel
    text = path.read_text()
    if "nx2_fps_cap_20" in text or "RENDERER_FPS_LIMIT" in text:
        print(f"apply-nx2-fps-cap-toggle: {rel} already applied")
        return
    if text.count(old) != 1:
        sys.exit(f"apply-nx2-fps-cap-toggle: {rel}: anchor found {text.count(old)} times")
    path.write_text(text.replace(old, new, 1))


patch("java/io/github/zortos293/lichii/features/settings/model/IntSetting.kt",
      '    RENDERER_RESOLUTION("resolution_setup"),\n',
      '    RENDERER_RESOLUTION("resolution_setup"),\n'
      '    RENDERER_FPS_LIMIT("fps_limit"), // NX2: quick settings 20 FPS cap\n')

patch("res/values/strings.xml",
      '    <string name="frame_limit_enable">Limit speed</string>\n',
      '    <string name="frame_limit_enable">Limit speed</string>\n'
      '    <string name="nx2_fps_cap_20">20 FPS cap (for frame generation)</string>\n')

patch("java/io/github/zortos293/lichii/fragments/EmulationFragment.kt",
      '            quickSettings.addSliderSetting(\n                R.string.frame_limit_slider,',
      '''            // NX2 (scripts/apply-nx2-fps-cap-toggle.py): 20 FPS cap on or off, live.
            quickSettings.addCustomToggle(
                R.string.nx2_fps_cap_20,
                IntSetting.RENDERER_FPS_LIMIT.getInt() == 20,
                true,
                container
            ) { enabled ->
                IntSetting.RENDERER_FPS_LIMIT.setInt(if (enabled) 20 else 0)
            }

            quickSettings.addSliderSetting(
                R.string.frame_limit_slider,''')
print("apply-nx2-fps-cap-toggle: done")
