#!/usr/bin/env python3
"""EDEN_NX2_INLINE_CNTPCT (build 323, on by default; =0 turns it off; read at game boot): guest
reads of the counter CNTPCT_EL0 are translated inline on the arm64 JIT.

Before: every MRS CNTPCT_EL0 called out (PrepareForCall spills every live register, then
GetCNTPCT -> CoreTiming::GetClockTicks -> settings reads -> WallClock::GetCNTPCT, whose host
counter read sits between two DSB ISH barriers). Castle Town profile, Dec 4 (321): ~9 % of the
game's main thread (CPUCore_0, the busiest guest core) was GetClockTicks + GetCNTPCT alone.

Now (A64, wall clock, CPU clock at the base setting, sync-core-speed off, as on the Odin): the
JIT reads CNTVCT_EL0 itself and scales it by the same Q64.64 factor WallClock uses
(host 19.2 MHz -> guest 31.25 MHz for Switch 2 titles): value = cntvct * hi + umulh(cntvct, lo).
No call, no spills. The polling pause (EDEN_NX2_CNTPCT_PAUSE, a yield for SMT siblings) is not
applied inline; the Odin has no SMT."""
from pathlib import Path
import sys

root = Path(sys.argv[1]).resolve() / "src"
dyn = root / "dynarmic/src/dynarmic"


def patch(path, pairs, marker="nx2_cntpct_factor"):
    text = path.read_text()
    if marker in text:
        print(f"apply-nx2-dynarmic-inline-cntpct: {path.name} already applied")
        return
    for old, new in pairs:
        n = text.count(old)
        if n != 1:
            sys.exit(f"apply-nx2-dynarmic-inline-cntpct: {path}: anchor found {n} times: {old[:70]!r}")
        text = text.replace(old, new)
    path.write_text(text)


patch(dyn / "interface/A64/config.h", [(
"""    bool wall_clock_cntpct = false;
""",
"""    bool wall_clock_cntpct = false;

    /// NX2 (arm64 backend): when nx2_cntpct_inline is set, MRS CNTPCT_EL0 reads the host
    /// CNTVCT_EL0 and returns cntvct * hi + umulh(cntvct, lo) (a Q64.64 scale) without a call.
    bool nx2_cntpct_inline = false;
    std::uint64_t nx2_cntpct_factor_hi = 0;
    std::uint64_t nx2_cntpct_factor_lo = 0;
""")])

patch(dyn / "backend/arm64/emit_arm64.h", [(
"""    bool wall_clock_cntpct;
    bool enable_cycle_counting;
""",
"""    bool wall_clock_cntpct;
    bool enable_cycle_counting;
    // NX2 inline CNTPCT (A64 only; false elsewhere keeps the call)
    bool nx2_cntpct_inline{};
    std::uint64_t nx2_cntpct_factor_hi{};
    std::uint64_t nx2_cntpct_factor_lo{};
""")])

patch(dyn / "backend/arm64/a64_address_space.cpp", [(
"""        .wall_clock_cntpct = conf.wall_clock_cntpct,
        .enable_cycle_counting = conf.enable_cycle_counting,
""",
"""        .wall_clock_cntpct = conf.wall_clock_cntpct,
        .enable_cycle_counting = conf.enable_cycle_counting,
        .nx2_cntpct_inline = conf.nx2_cntpct_inline && conf.wall_clock_cntpct,
        .nx2_cntpct_factor_hi = conf.nx2_cntpct_factor_hi,
        .nx2_cntpct_factor_lo = conf.nx2_cntpct_factor_lo,
""")])

patch(dyn / "backend/arm64/emit_arm64_a64.cpp", [(
"""void EmitIR<IR::Opcode::A64GetCNTPCT>(oaknut::CodeGenerator& code, EmitContext& ctx, IR::Inst* inst) {
    ctx.reg_alloc.PrepareForCall();
""",
"""void EmitIR<IR::Opcode::A64GetCNTPCT>(oaknut::CodeGenerator& code, EmitContext& ctx, IR::Inst* inst) {
    if (ctx.conf.nx2_cntpct_inline) {
        // NX2 inline CNTPCT (scripts/apply-nx2-dynarmic-inline-cntpct.py)
        auto Xvalue = ctx.reg_alloc.WriteX(inst);
        RegAlloc::Realize(Xvalue);
        code.MRS(Xscratch1, oaknut::SystemReg::CNTVCT_EL0);
        code.MOV(Xscratch0, ctx.conf.nx2_cntpct_factor_lo);
        code.UMULH(Xscratch0, Xscratch1, Xscratch0);
        if (ctx.conf.nx2_cntpct_factor_hi == 0) {
            code.MOV(Xvalue, Xscratch0);
        } else {
            code.MOV(Xvalue, ctx.conf.nx2_cntpct_factor_hi);
            code.MADD(Xvalue, Xscratch1, Xvalue, Xscratch0);
        }
        return;
    }
    ctx.reg_alloc.PrepareForCall();
""")])

patch(root / "core/arm/dynarmic/arm_dynarmic_64.cpp", [(
"""    config.wall_clock_cntpct = m_uses_wall_clock;
    config.enable_cycle_counting = !m_uses_wall_clock;
""",
"""    config.wall_clock_cntpct = m_uses_wall_clock;
    config.enable_cycle_counting = !m_uses_wall_clock;

#if defined(ARCHITECTURE_arm64) && defined(HAS_NCE)
    // NX2 inline CNTPCT (scripts/apply-nx2-dynarmic-inline-cntpct.py): only when the guest
    // counter is the plain scaled host counter (base CPU clock, no core-speed sync).
    {
        const char* const nx2_inline = std::getenv("EDEN_NX2_INLINE_CNTPCT");
        const bool nx2_cntpct_factor_allowed = nx2_inline == nullptr || nx2_inline[0] != '0';
        if (nx2_cntpct_factor_allowed && m_uses_wall_clock &&
            Settings::values.cpu_clock.GetValue() == Settings::CpuClock::Normal &&
            !Settings::values.sync_core_speed.GetValue()) {
            const auto factor = Common::g_wall_clock.GetGuestCNTFRQFactor();
            config.nx2_cntpct_inline = true;
            config.nx2_cntpct_factor_hi = static_cast<u64>(factor >> 64);
            config.nx2_cntpct_factor_lo = static_cast<u64>(factor);
        }
        LOG_INFO(Core_ARM, "NX2 inline CNTPCT on core {}: {}", m_core_index,
                 config.nx2_cntpct_inline ? "on" : "off");
    }
#endif
""")], marker="nx2_cntpct_factor_allowed")
print("apply-nx2-dynarmic-inline-cntpct: applied")
