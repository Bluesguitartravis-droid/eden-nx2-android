#!/usr/bin/env python3
"""Dynarmic ARM64 (A64 guests): look the next block up in the dispatcher's own machine code.

Build 316 put a direct-mapped table (nx2_fast) in front of the block map, but every indirect
branch still left generated code for a C++ call (register save/restore, GetOrEmit's prologue):
GetOrEmit + Get stayed ~12 % of the game's main guest thread. The dispatcher stub now builds
the location descriptor from the JIT state, probes nx2_fast and branches straight to the block
on a hit; a miss takes the C++ path as before, which fills the slot.
Needs apply-nx2-dynarmic-fast-lookup.py. EDEN_NX2_JIT_FAST_DISPATCH=0 turns the stub probe off
(read once); EDEN_NX2_JIT_FAST_LOOKUP=0 turns both off.
"""
from pathlib import Path
import sys

path = Path(sys.argv[1]).resolve() / "src/dynarmic/src/dynarmic/backend/arm64/a64_address_space.cpp"
text = path.read_text()
if "NX2 fast dispatch" in text:
    print("apply-nx2-dynarmic-fast-dispatch: already applied")
    sys.exit(0)

old = """        code.LDR(X0, l_this);
        code.MOV(X1, Xstate);
        code.LDR(Xscratch0, l_addr);
        code.BLR(Xscratch0);
        code.BR(X0);

        const auto fn = [](A64AddressSpace& self, A64JitState& context) -> CodePtr {
            return self.GetOrEmit(context.GetLocationDescriptor());
        };

        code.align(8);
        code.l(l_this);
        code.dx(std::bit_cast<u64>(this));
        code.l(l_addr);
        code.dx(std::bit_cast<u64>(Common::FptrCast(fn)));
"""
new = """        // NX2 fast dispatch (scripts/apply-nx2-dynarmic-fast-dispatch.py): probe nx2_fast here.
        // X0-X4 are free: the C++ call below clobbers them anyway.
        static const bool nx2_fast_dispatch = [] {
            const char* const value = std::getenv("EDEN_NX2_JIT_FAST_DISPATCH");
            return (value == nullptr || value[0] != '0') && Nx2FastEnabled();
        }();
        oaknut::Label l_table, l_slow;
        if (nx2_fast_dispatch) {
            static_assert(sizeof(Nx2FastEntry) == 16);
            static_assert(offsetof(Nx2FastEntry, key) == 0 && offsetof(Nx2FastEntry, ptr) == 8);
            // key = (pc & pc_mask) | ((fpcr & fpcr_mask) << fpcr_shift), as GetLocationDescriptor
            code.LDR(X0, Xstate, offsetof(A64JitState, pc));
            code.LDR(W1, Xstate, offsetof(A64JitState, fpcr));
            code.AND(X0, X0, A64::LocationDescriptor::pc_mask);
            code.MOV(W2, A64::LocationDescriptor::fpcr_mask);
            code.AND(W1, W1, W2);
            code.ORR(X0, X0, X1, LSL, static_cast<int>(A64::LocationDescriptor::fpcr_shift));
            // index = ((key >> 2) ^ (key >> 19) ^ (key >> 36)) & (size - 1), as Nx2FastIndex
            code.LSR(X1, X0, 2);
            code.EOR(X1, X1, X0, LSR, 19);
            code.EOR(X1, X1, X0, LSR, 36);
            code.AND(X1, X1, static_cast<u64>(Nx2FastSize - 1));
            code.LDR(X2, l_table);
            code.ADD(X2, X2, X1, LSL, 4);
            code.LDP(X3, X4, X2, 0);
            code.CMP(X3, X0);
            code.B(NE, l_slow);
            code.CBZ(X4, l_slow);
            code.BR(X4);
        }
        code.l(l_slow);

        code.LDR(X0, l_this);
        code.MOV(X1, Xstate);
        code.LDR(Xscratch0, l_addr);
        code.BLR(Xscratch0);
        code.BR(X0);

        const auto fn = [](A64AddressSpace& self, A64JitState& context) -> CodePtr {
            return self.GetOrEmit(context.GetLocationDescriptor());
        };

        code.align(8);
        code.l(l_this);
        code.dx(std::bit_cast<u64>(this));
        code.l(l_addr);
        code.dx(std::bit_cast<u64>(Common::FptrCast(fn)));
        code.l(l_table);
        code.dx(std::bit_cast<u64>(nx2_fast.get()));
"""
if text.count(old) != 1:
    sys.exit(f"apply-nx2-dynarmic-fast-dispatch: anchor found {text.count(old)} times")
text = text.replace(old, new, 1)
for header in ("<cstddef>", "<cstdlib>"):
    if f"#include {header}" not in text:
        first = text.index("#include ")
        text = text[:first] + f"#include {header}\n" + text[first:]
path.write_text(text)
print("apply-nx2-dynarmic-fast-dispatch: applied")
