#!/usr/bin/env python3
"""EDEN_NX2_FAST_DRAW_REPORTS=1 (build 341; read at app start, default off).

Castle Town, Dec 5 (340, EDEN_NX2_PROFILE=1): of ~69,000 draws a second only ~15,500 take the
fast (delta) path; ~46,000 resolve in full because "state changed", and for ~20,000 of them the
last change was 3D method 0x6c3 (report_semaphore.query): the game releases a payload semaphore
(report type Payload) between draws, ~800 times a frame. ~7,000 more end on 0x155, the address
of a macro's DMA read.

Neither is state a delta draw keeps (pipeline, image views, samplers, texture buffer bindings):
a payload report writes its payload to guest memory (RasterizerVulkan::Query notes the sync, and
a submit, a left render pass or a released fence end the delta chain by themselves), and
0x154/0x155 only say where a macro reads its parameters. With the switch
- report_semaphore's address, payload and query words and 0x154/0x155 are draw parameters, and
- a report of type Payload does not end draw reuse (other report types do, as before).
EDEN_NX2_FAST_DRAW_VERIFY=1 still compares every delta draw with a full resolve."""
from pathlib import Path
import sys

path = Path(sys.argv[1]).resolve() / "src/video_core/engines/maxwell_3d.cpp"
text = path.read_text()
if "EDEN_NX2_FAST_DRAW_REPORTS" in text:
    print("apply-nx2-fast-draw-reports: already applied")
    sys.exit(0)


def sub(old, new, what):
    global text
    if text.count(old) != 1:
        sys.exit(f"apply-nx2-fast-draw-reports: {what} anchor found {text.count(old)} times")
    text = text.replace(old, new, 1)


sub("""bool Maxwell3D::IsFastDrawParameter(u32 method) {
    switch (method) {
""", """namespace {
// NX2 (scripts/apply-nx2-fast-draw-reports.py): EDEN_NX2_FAST_DRAW_REPORTS=1, read once.
bool Nx2FastDrawReports() {
    static const bool on = [] {
        const char* const value = std::getenv("EDEN_NX2_FAST_DRAW_REPORTS");
        return value != nullptr && value[0] == '1';
    }();
    return on;
}
} // Anonymous namespace

bool Maxwell3D::IsFastDrawParameter(u32 method) {
    if (Nx2FastDrawReports()) {
        constexpr u32 report = MAXWELL3D_REG_INDEX(report_semaphore);
        // Address high and low, payload, query; a macro's DMA read address.
        if ((method >= report && method < report + 4) || method == 0x154 || method == 0x155) {
            return true;
        }
    }
    switch (method) {
""", "IsFastDrawParameter")

sub("""    if (!DrawManager::IsInstanceLoopMethod(method) && !IsFastDrawDeltaMethod(method) &&
        !IsFastDrawQueryMethod(method)) {
        VideoCommon::Nx2FastDraw::Break(VideoCommon::Nx2FastDraw::Reason::Method, method);
    }
""", """    // NX2 fast draw reports: a payload report keeps draw reuse (the register holds the query).
    const bool nx2_payload_report =
        method == MAXWELL3D_REG_INDEX(report_semaphore.query) && Nx2FastDrawReports() &&
        regs.report_semaphore.query.report.Value() == Regs::ReportSemaphore::Report::Payload &&
        (regs.report_semaphore.query.operation == Regs::ReportSemaphore::Operation::Release ||
         regs.report_semaphore.query.operation == Regs::ReportSemaphore::Operation::ReportOnly);
    if (!DrawManager::IsInstanceLoopMethod(method) && !IsFastDrawDeltaMethod(method) &&
        !IsFastDrawQueryMethod(method) && !nx2_payload_report) {
        VideoCommon::Nx2FastDraw::Break(VideoCommon::Nx2FastDraw::Reason::Method, method);
    }
""", "ProcessMethodCall")
if "#include <cstdlib>" not in text:
    sub("#include <cstring>\n", "#include <cstdlib>\n#include <cstring>\n", "include")
path.write_text(text)
print("apply-nx2-fast-draw-reports: applied")
