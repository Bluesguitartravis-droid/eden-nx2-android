#!/usr/bin/env python3
"""Dynarmic ARM64: a direct-mapped cache in front of the block table lookup.

The ARM64 backend has no fast dispatch: every indirect branch returns to the dispatcher, which
looks the next block up in block_entries (a hash map; Ocarina's holds hundreds of MiB of
blocks, so each lookup misses the CPU caches). Sampled on the Odin 3 (build 315, Hyrule Field):
AddressSpace::GetOrEmit is 17 % of the game's main guest thread (CPUCore_0), all of it in
that lookup. A 32,768-entry table per address space answers repeated lookups without the map.
EDEN_NX2_JIT_FAST_LOOKUP=0 turns it off (read once).
"""
from pathlib import Path
import sys

base = Path(sys.argv[1]).resolve() / "src/dynarmic/src/dynarmic/backend/arm64"


def patch(name, pairs):
    path = base / name
    text = path.read_text()
    if "NX2 fast block lookup" in text:
        print(f"apply-nx2-dynarmic-fast-lookup: {name} already applied")
        return
    for old, new in pairs:
        if text.count(old) != 1:
            sys.exit(f"apply-nx2-dynarmic-fast-lookup: {name}: anchor found {text.count(old)} times: {old[:60]!r}")
        text = text.replace(old, new, 1)
    path.write_text(text)


patch("address_space.h", [(
    "    ::Common::unordered_map<IR::LocationDescriptor, CodePtr> block_entries;\n",
    "    ::Common::unordered_map<IR::LocationDescriptor, CodePtr> block_entries;\n"
    "    // NX2 fast block lookup (scripts/apply-nx2-dynarmic-fast-lookup.py): a direct-mapped\n"
    "    // front of block_entries. A slot is only ever filled from block_entries and is cleared\n"
    "    // when its descriptor is erased.\n"
    "    struct Nx2FastEntry {\n"
    "        u64 key;\n"
    "        CodePtr ptr;\n"
    "    };\n"
    "    static constexpr std::size_t Nx2FastSize = std::size_t{1} << 15;\n"
    "    static std::size_t Nx2FastIndex(u64 key) {\n"
    "        return static_cast<std::size_t>((key >> 2) ^ (key >> 19) ^ (key >> 36)) & (Nx2FastSize - 1);\n"
    "    }\n"
    "    std::unique_ptr<Nx2FastEntry[]> nx2_fast{new Nx2FastEntry[Nx2FastSize]()};\n"
    "    static bool Nx2FastEnabled();\n",
), (
    "#pragma once\n",
    "#pragma once\n\n#include <cstddef>\n#include <memory>\n",
)])

patch("address_space.cpp", [(
    """    if (const auto iter = block_entries.find(descriptor); iter != block_entries.end()) {
        return iter->second;
    }
    return nullptr;
}
""",
    """    // NX2 fast block lookup
    const bool nx2_fast_on = Nx2FastEnabled();
    Nx2FastEntry& nx2_slot = nx2_fast[Nx2FastIndex(descriptor.Value())];
    if (nx2_fast_on && nx2_slot.ptr != nullptr && nx2_slot.key == descriptor.Value()) {
        return nx2_slot.ptr;
    }
    if (const auto iter = block_entries.find(descriptor); iter != block_entries.end()) {
        if (nx2_fast_on) {
            nx2_slot = Nx2FastEntry{descriptor.Value(), iter->second};
        }
        return iter->second;
    }
    return nullptr;
}

bool AddressSpace::Nx2FastEnabled() {
    static const bool enabled = [] {
        const char* const value = std::getenv("EDEN_NX2_JIT_FAST_LOOKUP");
        return value == nullptr || value[0] != '0';
    }();
    return enabled;
}
"""), (
    "        block_entries.erase(iter);\n",
    "        nx2_fast[Nx2FastIndex(descriptor.Value())] = Nx2FastEntry{};\n"
    "        block_entries.erase(iter);\n",
), (
    "    block_entries.clear();\n",
    "    block_entries.clear();\n"
    "    std::fill_n(nx2_fast.get(), Nx2FastSize, Nx2FastEntry{});\n",
)])

cpp = base / "address_space.cpp"
text = cpp.read_text()
for header in ("<algorithm>", "<cstdlib>"):
    if f"#include {header}" not in text:
        first = text.index("#include ")
        text = text[:first] + f"#include {header}\n" + text[first:]
cpp.write_text(text)
print("apply-nx2-dynarmic-fast-lookup: applied")
