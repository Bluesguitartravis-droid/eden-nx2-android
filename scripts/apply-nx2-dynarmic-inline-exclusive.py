#!/usr/bin/env python3
"""EDEN_NX2_JIT_INLINE_EXCLUSIVE (build 320, on by default; =0 turns it off; read when code is
translated; restart): guest exclusive loads/stores (LDXR/STXR, the game's atomics and locks) are
translated inline on the arm64 backend instead of calling out for every one.

Before: the arm64 Dynarmic backend emitted every exclusive access as a callback (trampoline ->
ExclusiveMonitor ReadAndMark/CheckAndClear over all 6 cores' reservations -> Memory::Read /
WriteExclusive -> CheckMemoryAccess). Castle Town profile, Dec 3 (build 318): ~11 % of the guest
cores' time, 7.5 % of all of Eden's CPU.

Now (A64 code, 8-64 bit, when the Unsafe_IgnoreGlobalMonitor optimisation is on, as CPU accuracy
Auto sets it; the x64 backend already skips the global monitor then):
- exclusive load: page-table lookup, host load, and the address and loaded value are kept in the
  JIT state (exclusive_address / exclusive_value);
- exclusive store: fails unless this core holds a reservation for the same address; then a host
  LDAXR/STLXR loop stores the new value only if memory still holds the loaded value (the same
  compare-and-swap Memory::WriteExclusive does).
Pages the page table cannot reach (unmapped, GPU-cached) take the old callbacks."""
from pathlib import Path
import sys

root = Path(sys.argv[1]).resolve() / "src/dynarmic/src/dynarmic/backend/arm64"


def patch(name, pairs):
    path = root / name
    text = path.read_text()
    if "nx2_inline_exclusive" in text or "exclusive_address" in text:
        print(f"apply-nx2-dynarmic-inline-exclusive: {name} already applied")
        return
    for old, new in pairs:
        n = text.count(old)
        if n != 1:
            sys.exit(f"apply-nx2-dynarmic-inline-exclusive: {name}: anchor found {n} times: {old[:70]!r}")
        text = text.replace(old, new)
    path.write_text(text)


patch("a64_jitstate.h", [(
"""    u32 fpsr = 0;
    u32 fpcr = 0;
""",
"""    u32 fpsr = 0;
    u32 fpcr = 0;

    // NX2 inline exclusives (scripts/apply-nx2-dynarmic-inline-exclusive.py): the address and the
    // value of the last inline exclusive load.
    u64 exclusive_address = 0;
    u64 exclusive_value = 0;
""")])

patch("emit_arm64.h", [(
"""    std::size_t state_exclusive_state_offset;
""",
"""    std::size_t state_exclusive_state_offset;
    // NX2 inline exclusives: 0 (A32) keeps the callbacks.
    std::size_t state_exclusive_address_offset{};
    std::size_t state_exclusive_value_offset{};
""")])

patch("a64_address_space.cpp", [(
"""        .state_exclusive_state_offset = offsetof(A64JitState, exclusive_state),
""",
"""        .state_exclusive_state_offset = offsetof(A64JitState, exclusive_state),
        .state_exclusive_address_offset = offsetof(A64JitState, exclusive_address),
        .state_exclusive_value_offset = offsetof(A64JitState, exclusive_value),
""")])

patch("emit_arm64_memory.cpp", [
("""template<std::size_t bitsize>
void EmitExclusiveReadMemory(oaknut::CodeGenerator& code, EmitContext& ctx, IR::Inst* inst) {
    CallbackOnlyEmitExclusiveReadMemory<bitsize>(code, ctx, inst);
}""",
"""// NX2 inline exclusives (scripts/apply-nx2-dynarmic-inline-exclusive.py)
namespace {

bool UseInlineExclusive(EmitContext& ctx, std::size_t bitsize) {
    static const bool nx2_inline_exclusive_enabled{[] {
        const char* const value{std::getenv("EDEN_NX2_JIT_INLINE_EXCLUSIVE")};
        return value == nullptr || value[0] != '0';
    }()};
    return nx2_inline_exclusive_enabled && bitsize <= 64 && ctx.conf.page_table_pointer != 0 &&
           ctx.conf.state_exclusive_address_offset != 0 &&
           ctx.conf.HasOptimization(OptimizationFlag::Unsafe_IgnoreGlobalMonitor);
}

template<std::size_t bitsize>
void InlineEmitExclusiveReadMemory(oaknut::CodeGenerator& code, EmitContext& ctx, IR::Inst* inst) {
    auto args = ctx.reg_alloc.GetArgumentInfo(inst);
    auto Xaddr = ctx.reg_alloc.ReadX(args[1]);
    auto Rvalue = ctx.reg_alloc.WriteReg<std::max<std::size_t>(bitsize, 32)>(inst);
    const bool ordered = IsOrdered(args[2].GetImmediateAccType());
    ctx.fpsr.Spill();
    ctx.reg_alloc.SpillFlags();
    RegAlloc::Realize(Xaddr, Rvalue);

    SharedLabel fallback = GenSharedLabel(), end = GenSharedLabel();

    const auto [Xbase, Xoffset] = InlinePageTableEmitVAddrLookup<bitsize>(code, ctx, Xaddr, fallback);
    EmitMemoryLdr<bitsize>(code, Rvalue->index(), Xbase, Xoffset, ordered);

    ctx.deferred_emits.emplace_back([&code, &ctx, Xaddr = *Xaddr, Rvalue = *Rvalue, ordered, fallback, end] {
        // The old callback (it marks the global monitor too), with every caller-saved register
        // but the result kept.
        code.l(*fallback);
        const RegisterList save = ABI_CALLER_SAVE & ~ToRegList(Rvalue);
        ABI_PushRegisters(code, save, 0);
        code.MOV(X1, Xaddr);
        EmitRelocation(code, ctx, ExclusiveReadMemoryLinkTarget(bitsize));
        if (ordered) {
            code.DMB(oaknut::BarrierOp::ISH);
        }
        // Only the access's bits: the value is compared with an exclusive host load later.
        if constexpr (bitsize == 8) {
            code.AND(Rvalue.toX(), X0, 0xff);
        } else if constexpr (bitsize == 16) {
            code.AND(Rvalue.toX(), X0, 0xffff);
        } else if constexpr (bitsize == 32) {
            code.MOV(Rvalue.toW(), W0);
        } else {
            code.MOV(Rvalue.toX(), X0);
        }
        ABI_PopRegisters(code, save, 0);
        code.B(*end);
    });

    code.l(*end);
    code.MOV(Wscratch0, 1);
    code.STRB(Wscratch0, Xstate, ctx.conf.state_exclusive_state_offset);
    code.STR(Xaddr->toX(), Xstate, ctx.conf.state_exclusive_address_offset);
    code.STR(Rvalue->toX(), Xstate, ctx.conf.state_exclusive_value_offset);
}

template<std::size_t bitsize>
void InlineEmitExclusiveWriteMemory(oaknut::CodeGenerator& code, EmitContext& ctx, IR::Inst* inst) {
    auto args = ctx.reg_alloc.GetArgumentInfo(inst);
    auto Xaddr = ctx.reg_alloc.ReadX(args[1]);
    auto Rvalue = ctx.reg_alloc.ReadReg<std::max<std::size_t>(bitsize, 32)>(args[2]);
    auto Wresult = ctx.reg_alloc.WriteW(inst);
    const bool ordered = IsOrdered(args[3].GetImmediateAccType());
    ctx.fpsr.Spill();
    ctx.reg_alloc.SpillFlags();
    RegAlloc::Realize(Xaddr, Rvalue, Wresult);

    SharedLabel fallback = GenSharedLabel(), end = GenSharedLabel();
    oaknut::Label retry, mismatch;

    if (ordered) {
        code.DMB(oaknut::BarrierOp::ISH);
    }
    // 1 = the store failed
    code.MOV(*Wresult, 1);
    code.LDRB(Wscratch0, Xstate, ctx.conf.state_exclusive_state_offset);
    code.CBZ(Wscratch0, *end);
    code.STRB(WZR, Xstate, ctx.conf.state_exclusive_state_offset);
    code.LDR(Xscratch0, Xstate, ctx.conf.state_exclusive_address_offset);
    code.CMP(Xscratch0, Xaddr->toX());
    code.B(NE, *end);

    const auto [Xbase, Xoffset] = InlinePageTableEmitVAddrLookup<bitsize>(code, ctx, Xaddr->toX(), fallback);
    code.ADD(Xscratch0, Xbase, Xoffset);
    code.LDR(Xscratch2, Xstate, ctx.conf.state_exclusive_value_offset);
    code.l(retry);
    switch (bitsize) {
    case 8:
        code.LDAXRB(Wscratch1, Xscratch0);
        code.CMP(Wscratch1, Wscratch2);
        break;
    case 16:
        code.LDAXRH(Wscratch1, Xscratch0);
        code.CMP(Wscratch1, Wscratch2);
        break;
    case 32:
        code.LDAXR(Wscratch1, Xscratch0);
        code.CMP(Wscratch1, Wscratch2);
        break;
    case 64:
        code.LDAXR(Xscratch1, Xscratch0);
        code.CMP(Xscratch1, Xscratch2);
        break;
    default:
        UNREACHABLE();
    }
    code.B(NE, mismatch);
    switch (bitsize) {
    case 8:
        code.STLXRB(*Wresult, oaknut::WReg{Rvalue->index()}, Xscratch0);
        break;
    case 16:
        code.STLXRH(*Wresult, oaknut::WReg{Rvalue->index()}, Xscratch0);
        break;
    case 32:
        code.STLXR(*Wresult, oaknut::WReg{Rvalue->index()}, Xscratch0);
        break;
    case 64:
        code.STLXR(*Wresult, oaknut::XReg{Rvalue->index()}, Xscratch0);
        break;
    default:
        UNREACHABLE();
    }
    code.CBNZ(*Wresult, retry);
    if (ordered) {
        code.DMB(oaknut::BarrierOp::ISH);
    }
    code.B(*end);
    code.l(mismatch);
    code.CLREX();
    code.MOV(*Wresult, 1);
    code.B(*end);

    ctx.deferred_emits.emplace_back([&code, &ctx, Xaddr = *Xaddr, Rvalue = *Rvalue, Wresult = *Wresult, ordered, fallback, end] {
        // The old callback: it checks the global monitor, so it fails unless the load went
        // through the callback too (a page the page table cannot reach).
        code.l(*fallback);
        const RegisterList save = ABI_CALLER_SAVE & ~ToRegList(Wresult);
        ABI_PushRegisters(code, save, 0);
        code.MOV(Xscratch1, Rvalue.toX());
        code.MOV(X1, Xaddr);
        code.MOV(X2, Xscratch1);
        EmitRelocation(code, ctx, ExclusiveWriteMemoryLinkTarget(bitsize));
        if (ordered) {
            code.DMB(oaknut::BarrierOp::ISH);
        }
        code.MOV(Wresult, W0);
        ABI_PopRegisters(code, save, 0);
        code.B(*end);
    });

    code.l(*end);
}

}  // namespace

template<std::size_t bitsize>
void EmitExclusiveReadMemory(oaknut::CodeGenerator& code, EmitContext& ctx, IR::Inst* inst) {
    if (UseInlineExclusive(ctx, bitsize)) {
        if constexpr (bitsize <= 64) {
            InlineEmitExclusiveReadMemory<bitsize>(code, ctx, inst);
            return;
        }
    }
    CallbackOnlyEmitExclusiveReadMemory<bitsize>(code, ctx, inst);
}"""),
("""template<std::size_t bitsize>
void EmitExclusiveWriteMemory(oaknut::CodeGenerator& code, EmitContext& ctx, IR::Inst* inst) {
    CallbackOnlyEmitExclusiveWriteMemory<bitsize>(code, ctx, inst);
}""",
"""template<std::size_t bitsize>
void EmitExclusiveWriteMemory(oaknut::CodeGenerator& code, EmitContext& ctx, IR::Inst* inst) {
    if (UseInlineExclusive(ctx, bitsize)) {
        if constexpr (bitsize <= 64) {
            InlineEmitExclusiveWriteMemory<bitsize>(code, ctx, inst);
            return;
        }
    }
    CallbackOnlyEmitExclusiveWriteMemory<bitsize>(code, ctx, inst);
}"""),
("""#include <optional>
#include <utility>
#include <cstddef>
""",
"""#include <optional>
#include <utility>
#include <cstddef>
#include <cstdlib>
"""),
])
print("apply-nx2-dynarmic-inline-exclusive: applied")
