#!/usr/bin/env python3
"""EDEN_NX2_GMEM_LO32 (on by default from build 311; =0 turns it off; read when shaders are built; restart): a global memory load routed to a
single candidate buffer (native pointers) skips the 64-bit range search and takes its offset from
the low 32 bits of the address and of the buffer base. The guest's 64-bit address math (the high
word of each pointer, ~20 integer ops per load) then becomes dead code the driver drops.
Kakariko, Dec 2: the vertex shader bf5b5d00 (5,400 ir3 instructions, 48 registers, spills) makes
56 such loads; its draws cost the same with no pixels (EDEN_NX2_VS_ONLY), so the vertex work is
the cost. Build 319: an address below the buffer base (32-bit offset >= 2 GiB) returns the
fallback, as the search does; before, it read out of range, and Turnip's robust access returned
buffer data, not 0 (Dec 3: the equipment menu's Link model was a black oval, fixed by =0)."""
from pathlib import Path
import sys

path = Path(sys.argv[1]).resolve() / "src/shader_recompiler/backend/spirv/spirv_emit_context.cpp"
text = path.read_text()
if "EDEN_NX2_GMEM_LO32" in text:
    print("apply-nx2-gmem-lo32: already applied")
    sys.exit(0)


def sub(old, new, count=1):
    global text
    n = text.count(old)
    if n != count:
        sys.exit(f"apply-nx2-gmem-lo32: anchor found {n} times: {old[:70]!r}")
    text = text.replace(old, new)


# 1. Route carries whether it is a lo32 single-buffer load.
sub("""    struct Route {
        std::vector<u32> candidates;
        Id route;
        Id route_base;
    };
""", """    struct Route {
        std::vector<u32> candidates;
        Id route;
        Id route_base;
        bool nx2_lo32{};
    };
    // NX2 EDEN_NX2_GMEM_LO32 (scripts/apply-nx2-gmem-lo32.py)
    static const bool nx2_lo32_enabled{[] {
        const char* const value{std::getenv("EDEN_NX2_GMEM_LO32")};
        return value == nullptr || value[0] != '0';
    }()};
    bool nx2_lo32_request{};
""")

# 2. search(): a single native candidate is taken as holding the address.
sub("""        if (info.native_global_bounds) {
            // Native pointers carry no NVN size word.""",
"""        if (nx2_lo32_request && info.native_global_bounds && buffers.size() == 1) {
            const u32 index{buffers[0]};
            candidates.push_back(index);
            // An address below the base reads the fallback, as the 64-bit search does: robust
            // access may return any word of the buffer for an out-of-range index, not 0 (the
            // equipment menu's Link model read garbage and drew nothing). The 32-bit offset of an
            // address up to 2 GiB below the base has its top bit set.
            // Build 328: without a branch (319 routed to ~0 below the base, which made every
            // load a real branch: bf5b5d00 went back to 3,385 instructions and spills). The load
            // itself selects index 0 and the fallback when the address is below the base.
            Route single{std::move(candidates), Const(index), base_address(index)};
            single.nx2_lo32 = true;
            return single;
        }
        if (info.native_global_bounds) {
            // Native pointers carry no NVN size word.""")

# 3. define_body asks for it on loads that do not select among all buffers.
sub("""        } else {
            found_route = search(addr);
        }
        const auto& [candidates, route, route_base] = found_route;""",
"""        } else {
            nx2_lo32_request = nx2_lo32_enabled && routing == Routing::Load && !select;
            found_route = search(addr);
            nx2_lo32_request = false;
        }
        const auto& [candidates, route, route_base, nx2_lo32] = found_route;""")

# 4. The offset of a lo32 route is a 32-bit difference.
sub("""            const Id ssbo_offset{OpUConvert(U32[1], OpISub(U64, addr, route_base))};
            const Id ssbo_index{OpShiftRightLogical(U32[1], ssbo_offset, Const(shift))};""",
"""            const Id ssbo_offset{
                nx2_lo32 ? OpISub(U32[1], OpUConvert(U32[1], addr), OpUConvert(U32[1], route_base))
                         : OpUConvert(U32[1], OpISub(U64, addr, route_base))};
            const Id ssbo_index{OpShiftRightLogical(U32[1], ssbo_offset, Const(shift))};""")

# 5. A lo32 load has no branch: below the base it reads element 0 and returns the fallback.
sub("""        Id value{fallback};
        Id predecessor{header_label};
        for (size_t i = 0; i < candidates.size(); ++i) {
            const Id routed{OpIEqual(U1, route, Const(candidates[i]))};""",
"""        if (nx2_lo32 && has_value && candidates.size() == 1) {
            const Id ssbo_id{ssbos[candidates[0]].*ssbo_member};
            const Id offset{
                OpISub(U32[1], OpUConvert(U32[1], addr), OpUConvert(U32[1], route_base))};
            // The 32-bit offset of an address up to 2 GiB below the base has its top bit set.
            const Id above{OpULessThan(U1, offset, Const(0x80000000U))};
            const Id ssbo_index{
                OpSelect(U32[1], above, OpShiftRightLogical(U32[1], offset, Const(shift)), zero)};
            const Id result{
                callback(element(type_def.element, ssbo_id, ssbo_index), ssbo_id, ssbo_index)};
            return OpSelect(result_type, above, result, fallback);
        }
        Id value{fallback};
        Id predecessor{header_label};
        for (size_t i = 0; i < candidates.size(); ++i) {
            const Id routed{OpIEqual(U1, route, Const(candidates[i]))};""")

path.write_text(text)
print("apply-nx2-gmem-lo32: applied")
