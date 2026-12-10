#!/usr/bin/env python3
"""EDEN_NX2_FAST_DRAW_REPORTS=1|2 (builds 341-342; read at app start, default off).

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
EDEN_NX2_FAST_DRAW_VERIFY=1 still compares every delta draw with a full resolve.

342: on 341 the 0x6c3 breaks stayed (19,400/s), so those reports are not of type Payload.
`NX2_REPORTS 10 s` counts them by operation and type; =2 lets every report type keep draw
reuse."""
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
int Nx2FastDrawReportsLevel() {
    static const int level = [] {
        const char* const value = std::getenv("EDEN_NX2_FAST_DRAW_REPORTS");
        return value == nullptr ? 0 : value[0] == '1' ? 1 : value[0] == '2' ? 2 : 0;
    }();
    return level;
}
bool Nx2FastDrawReports() {
    return Nx2FastDrawReportsLevel() != 0;
}
// 342: which reports the game sends (back thread), every 10 s with the switch set.
void Nx2CountReport(u32 operation, u32 report) {
    static std::array<std::array<u32, 32>, 4> counts{};
    static std::chrono::steady_clock::time_point last{};
    static u32 calls{};
    ++counts[operation & 3][report & 31];
    if ((++calls & 1023) != 0) {
        return;
    }
    const auto now = std::chrono::steady_clock::now();
    if (last == std::chrono::steady_clock::time_point{}) {
        last = now;
        return;
    }
    if (now - last < std::chrono::seconds{10}) {
        return;
    }
    last = now;
    std::string line;
    for (u32 op = 0; op < 4; ++op) {
        for (u32 type = 0; type < 32; ++type) {
            if (counts[op][type] != 0) {
                line += fmt::format(" op {} type {}: {}", op, type, counts[op][type]);
            }
        }
    }
    counts = {};
    LOG_INFO(HW_GPU, "NX2_REPORTS 10 s:{}", line);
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
    bool nx2_payload_report = false;
    if (method == MAXWELL3D_REG_INDEX(report_semaphore.query) && Nx2FastDrawReports()) {
        const auto operation = regs.report_semaphore.query.operation.Value();
        const auto report = regs.report_semaphore.query.report.Value();
        Nx2CountReport(static_cast<u32>(operation), static_cast<u32>(report));
        // Level 2: every report type (counter reports end and begin host queries, which a delta
        // draw does not keep either; a report that leaves the render pass ends the chain).
        nx2_payload_report =
            (report == Regs::ReportSemaphore::Report::Payload || Nx2FastDrawReportsLevel() >= 2) &&
            (operation == Regs::ReportSemaphore::Operation::Release ||
             operation == Regs::ReportSemaphore::Operation::ReportOnly);
    }
    if (!DrawManager::IsInstanceLoopMethod(method) && !IsFastDrawDeltaMethod(method) &&
        !IsFastDrawQueryMethod(method) && !nx2_payload_report) {
        VideoCommon::Nx2FastDraw::Break(VideoCommon::Nx2FastDraw::Reason::Method, method);
    }
""", "ProcessMethodCall")
# 343: the macro that reads memory on the split's back (Castle Town: macro 0x142, ~20,000 calls a
# second, writes 0x154, 0x155, 0x158 and render_enable.mode) no longer ends draw reuse as a
# deferred call: its register writes go through CallMethod, which ends it where they matter.
sub("""        fs.parameters, VideoCommon::GpuSplit::Writes::Caches);
""", """        fs.parameters, VideoCommon::GpuSplit::Writes::Caches,
        Nx2FastDrawReports() ? VideoCommon::GpuSplit::FastDrawNeutral : 0);
""", "FrontRunOnBack DeferWords")
split_h = path.parent.parent / "gpu_split.h"
header = split_h.read_text()
old_h = """    void DeferWords(const Func& func, std::span<const u32> words,
                    Writes writes = Writes::Anywhere) {"""
new_h = """    void DeferWords(const Func& func, std::span<const u32> words,
                    Writes writes = Writes::Anywhere, u64 flags = 0) {"""
old_e = "        entry[0] = static_cast<u64>(Kind::Call) | (u64{payload} << 8);"
new_e = "        entry[0] = static_cast<u64>(Kind::Call) | flags | (u64{payload} << 8);"
if header.count(old_h) != 1 or header.count(old_e) != 1:
    sys.exit("apply-nx2-fast-draw-reports: gpu_split.h anchors not found")
split_h.write_text(header.replace(old_h, new_h, 1).replace(old_e, new_e, 1))
for inc in ("<array>", "<string>"):
    if f"#include {inc}" not in text:
        sub("#include <chrono>\n", f"#include {inc}\n#include <chrono>\n", "std include")
if "#include <cstdlib>" not in text:
    sub("#include <cstring>\n", "#include <cstdlib>\n#include <cstring>\n", "include")
path.write_text(text)
print("apply-nx2-fast-draw-reports: applied")
