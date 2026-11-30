# Turnip NX2: a Turnip (Mesa) Vulkan driver build for Eden NX2 on Adreno 8xx

Built by `.github/workflows/turnip-build.yml` from upstream Mesa with the A8xx recipe and patches of
[StevenMXZ/Adreno-Tools-Drivers](https://github.com/StevenMXZ/Adreno-Tools-Drivers) (GPL-3.0; see its CREDITS.md
for the patch authors), pinned in `turnip/config.env`. Our own patches go in `turnip/patches/*.patch` and are applied
on top, in name order.

Releases: `turnip-nx2-<n>` (an adrenotools zip: install it in Eden under GPU driver).
