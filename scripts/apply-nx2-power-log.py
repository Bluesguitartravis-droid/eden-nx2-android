#!/usr/bin/env python3
"""NX2_POWER log line every 10 s next to NX2_GPU: what the device's power state is (memory bus and
other devfreq clocks, battery status/temperature/current, GPU power level and throttling), to
explain sessions that run slower with the same settings (Ocarina, Dec 1: ~3.5 fps)."""
from pathlib import Path
import sys

path = Path(sys.argv[1]).resolve() / "src/core/core.cpp"
text = path.read_text()
if "NX2_POWER" in text:
    print("apply-nx2-power-log: already applied")
    sys.exit(0)
anchor = '''                            LOG_INFO(Core, "NX2_GPU busy={} clk={} max={} temp={} switches=[{}]",'''
if text.count(anchor) != 1:
    sys.exit("apply-nx2-power-log: NX2_GPU line not found")
block = '''                            {
                                // NX2_POWER (scripts/apply-nx2-power-log.py)
                                std::string nx2_power;
                                const auto add = [&](const char* label, const std::string& value) {
                                    if (!value.empty() && value != "?") {
                                        nx2_power += std::string{label} + "=" + value + " ";
                                    }
                                };
                                const auto trim = [](std::string value) {
                                    while (!value.empty() && (value.back() == '\\n' || value.back() == ' ')) {
                                        value.pop_back();
                                    }
                                    return value;
                                };
                                const auto file = [&](const std::string& p) -> std::string {
                                    std::string out;
                                    if (std::FILE* f = std::fopen(p.c_str(), "r")) {
                                        char buf[128];
                                        if (std::fgets(buf, sizeof(buf), f) != nullptr) {
                                            out = trim(buf);
                                        }
                                        std::fclose(f);
                                    }
                                    return out;
                                };
                                add("bat", file("/sys/class/power_supply/battery/status"));
                                add("bat_pct", file("/sys/class/power_supply/battery/capacity"));
                                add("bat_temp", file("/sys/class/power_supply/battery/temp"));
                                add("bat_ua", file("/sys/class/power_supply/battery/current_now"));
                                add("usb", file("/sys/class/power_supply/usb/online"));
                                add("gpu_pwrlevel", file("/sys/class/kgsl/kgsl-3d0/default_pwrlevel"));
                                add("gpu_thermal_pwrlevel", file("/sys/class/kgsl/kgsl-3d0/thermal_pwrlevel"));
                                add("gpu_min_clk", file("/sys/class/kgsl/kgsl-3d0/min_clock_mhz"));
                                add("gpu_bus", file("/sys/class/kgsl/kgsl-3d0/devfreq/cur_freq"));
                                if (DIR* dir = opendir("/sys/class/devfreq")) {
                                    while (dirent* entry = readdir(dir)) {
                                        if (entry->d_name[0] == '.') {
                                            continue;
                                        }
                                        const std::string base = std::string{"/sys/class/devfreq/"} + entry->d_name;
                                        const std::string cur = file(base + "/cur_freq");
                                        if (!cur.empty()) {
                                            const std::string max = file(base + "/max_freq");
                                            nx2_power += std::string{entry->d_name} + "=" + cur +
                                                         (max.empty() ? "" : "/" + max) + " ";
                                        }
                                    }
                                    closedir(dir);
                                }
                                add("thermal_sconfig", file("/sys/class/thermal/thermal_message/sconfig"));
                                LOG_INFO(Core, "NX2_POWER {}", nx2_power.empty() ? "unreadable" : nx2_power);
                            }
'''
text = text.replace(anchor, block + anchor, 1)
if "#include <dirent.h>" not in text:
    text = text.replace("#include <cstdio>\n", "#include <cstdio>\n#include <dirent.h>\n", 1) if "#include <cstdio>\n" in text \
        else "#include <dirent.h>\n" + text
path.write_text(text)
print("apply-nx2-power-log: applied")
