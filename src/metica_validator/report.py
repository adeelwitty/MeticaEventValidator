"""Write the validation report as an .xlsx workbook."""

from __future__ import annotations

import datetime as _dt
import json
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from .checks import CheckState
from .model import ERROR, INFO, SEVERITY_ORDER, WARNING, Event, FlowResult, Issue
from .schema import Schema

FILL = {
    "header": PatternFill("solid", fgColor="1F3A5F"),
    ERROR: PatternFill("solid", fgColor="F8D7DA"),
    WARNING: PatternFill("solid", fgColor="FFF3CD"),
    INFO: PatternFill("solid", fgColor="E7F1FF"),
    "PASS": PatternFill("solid", fgColor="D4EDDA"),
    "FAIL": PatternFill("solid", fgColor="F8D7DA"),
    "WARN": PatternFill("solid", fgColor="FFF3CD"),
    "OPEN": PatternFill("solid", fgColor="E2E3E5"),
    "NOT FIRED": PatternFill("solid", fgColor="E2E3E5"),
    "UNKNOWN": PatternFill("solid", fgColor="F8D7DA"),
}
WRAP = Alignment(wrap_text=True, vertical="top")
TOP = Alignment(vertical="top")
EXCEL_CELL_MAX = 32000


@dataclass
class RunInfo:
    log_path: str
    platform: str
    schema_source: str
    rules_path: str
    lines_read: int
    first_timestamp: str
    last_timestamp: str
    device: str = ""
    notes: list[str] = field(default_factory=list)


def event_status(issues: list[Issue]) -> str:
    sev = {i.severity for i in issues}
    return "FAIL" if ERROR in sev else "WARN" if WARNING in sev else "PASS"


def write_report(path: Path, run: RunInfo, schema: Schema, events: list[Event], st: CheckState,
                 issues: list[Issue], flows: list[FlowResult]) -> None:
    issues = sorted(issues, key=lambda i: (SEVERITY_ORDER[i.severity], i.seq or 0))
    by_event: dict[str, list[Issue]] = {}
    for i in issues:
        by_event.setdefault(i.event, []).append(i)

    wb = Workbook()
    _summary(wb.active, run, schema, events, issues, flows, by_event, st)
    _coverage(wb.create_sheet("Coverage"), schema, events, by_event, st)
    _issues(wb.create_sheet("Issues"), issues)
    _events(wb.create_sheet("Events"), events, st)
    _unknown(wb.create_sheet("Unknown"), st)
    _flows(wb.create_sheet("Flows"), flows)
    _drift(wb.create_sheet("Schema drift"), schema)
    _schema(wb.create_sheet("Schema"), schema)
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)


# ---------------------------------------------------------------------------------------

def _table(ws, headers: list[str], rows: list[list], widths: list[int], start_row: int = 1,
           status_col: int | None = None, wrap_cols: tuple[int, ...] = ()) -> None:
    for c, h in enumerate(headers, 1):
        cell = ws.cell(row=start_row, column=c, value=h)
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = FILL["header"]
    for r, row in enumerate(rows, start_row + 1):
        for c, v in enumerate(row, 1):
            if isinstance(v, str) and len(v) > EXCEL_CELL_MAX:
                v = v[:EXCEL_CELL_MAX] + " …(truncated)"
            cell = ws.cell(row=r, column=c, value=v)
            cell.alignment = WRAP if c in wrap_cols else TOP
        if status_col is not None:
            key = row[status_col - 1]
            if key in FILL:
                ws.cell(row=r, column=status_col).fill = FILL[key]
    for c, w in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(c)].width = w
    ws.freeze_panes = ws.cell(row=start_row + 1, column=1)
    if rows:
        ws.auto_filter.ref = f"A{start_row}:{get_column_letter(len(headers))}{start_row + len(rows)}"


def _summary(ws, run, schema, events, issues, flows, by_event, st) -> None:
    ws.title = "Summary"
    ws["A1"] = "Metica event validation"
    ws["A1"].font = Font(bold=True, size=16)
    sev = Counter(i.severity for i in issues)
    fired = [n for n in schema.events if st.counts.get(n)]
    flow_counts = Counter(f.result for f in flows)
    meta = [
        ("Generated", _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
        ("Platform", run.platform),
        ("Device", run.device or "-"),
        ("Capture log", run.log_path),
        ("Capture window", f"{run.first_timestamp or '?'}  →  {run.last_timestamp or '?'}"),
        ("Log lines read", run.lines_read),
        ("Schema", run.schema_source),
        ("Rules", run.rules_path),
        ("Events captured", len(events)),
        ("Unreadable events", sum(1 for e in events if e.parse_error)),
        ("Schema events fired", f"{len(fired)} of {len(schema.events)}"),
        ("Unknown event names", len(st.unknown_events)),
        ("Errors", sev.get(ERROR, 0)),
        ("Warnings", sev.get(WARNING, 0)),
        ("Info", sev.get(INFO, 0)),
        ("Flow checks", ", ".join(f"{k} {v}" for k, v in sorted(flow_counts.items())) or "-"),
    ]
    for r, (k, v) in enumerate(meta, 3):
        ws.cell(row=r, column=1, value=k).font = Font(bold=True)
        cell = ws.cell(row=r, column=2, value=v)
        cell.alignment = Alignment(horizontal="left")
        if k == "Errors" and v:
            cell.fill = FILL[ERROR]
        elif k == "Warnings" and v:
            cell.fill = FILL[WARNING]
    r = 3 + len(meta) + 1
    for note in run.notes:
        ws.cell(row=r, column=1, value="Note").font = Font(bold=True)
        ws.cell(row=r, column=2, value=note).alignment = WRAP
        r += 1
    r += 1
    ws.cell(row=r, column=1, value="Per event").font = Font(bold=True, size=13)
    rows = []
    names = list(schema.events) + sorted(n for n in st.counts if n not in schema.events)
    for n in names:
        count = st.counts.get(n, 0)
        evi = by_event.get(n, [])
        if n not in schema.events:
            status = "UNKNOWN" if n in st.unknown_events else event_status(evi)
        elif count == 0:
            status = "NOT FIRED"
        else:
            status = event_status(evi)
        c = Counter(i.severity for i in evi)
        top = next((i.message for i in evi if i.severity == ERROR), next((i.message for i in evi if i.severity == WARNING), ""))
        rows.append([n, count, status, c.get(ERROR, 0), c.get(WARNING, 0), top])
    _table(ws, ["Event", "Captured", "Status", "Errors", "Warnings", "First problem"], rows,
           [24, 10, 12, 8, 10, 100], start_row=r + 1, status_col=3, wrap_cols=(6,))
    ws.column_dimensions["A"].width = 24
    ws.column_dimensions["B"].width = 60


def _coverage(ws, schema, events, by_event, st) -> None:
    first_seen: dict[str, Event] = {}
    for e in events:
        first_seen.setdefault(e.name, e)
    rows = []
    for name, spec in schema.events.items():
        count = st.counts.get(name, 0)
        status = "NOT FIRED" if count == 0 else event_status(by_event.get(name, []))
        fs = first_seen.get(name)
        rows.append([name, spec.category, ", ".join(s for s in spec.sheet_names if s != name), count, status,
                     fs.seq if fs else None, fs.line_no if fs else None, spec.description])
    for name in sorted(n for n in st.counts if n not in schema.events):
        fs = first_seen.get(name)
        rows.append([name, "-", "", st.counts[name], "UNKNOWN" if name in st.unknown_events else "PASS",
                     fs.seq if fs else None, fs.line_no if fs else None, "not on the schema sheet"])
    _table(ws, ["Event", "Category", "Sheet spelling", "Captured", "Status", "First event #", "First log line", "Description"],
           rows, [24, 10, 22, 10, 12, 12, 13, 80], status_col=5, wrap_cols=(8,))


def _issues(ws, issues: list[Issue]) -> None:
    rows = [[i.severity, i.check, i.event, i.prop or "", i.message,
             "" if i.value is None else json.dumps(i.value, ensure_ascii=False) if not isinstance(i.value, str) else i.value,
             i.seq, i.line_no] for i in issues]
    _table(ws, ["Severity", "Check", "Event", "Property", "Message", "Value", "Event #", "Log line"],
           rows, [10, 16, 22, 20, 90, 22, 9, 9], status_col=1, wrap_cols=(5,))


def _events(ws, events: list[Event], st: CheckState) -> None:
    rows = []
    for e in events:
        evi = st.issues_by_seq.get(e.seq, [])
        payload = json.dumps(e.fields(), ensure_ascii=False) if e.payload is not None or e.header else (e.raw if e.parse_error else "null")
        rows.append([e.seq, e.timestamp, e.line_no, e.method, e.name, event_status(evi),
                     "; ".join(i.message for i in evi if i.severity != INFO), payload])
    _table(ws, ["#", "Time", "Log line", "Method", "Event", "Status", "Problems", "Payload"],
           rows, [6, 20, 9, 22, 22, 9, 60, 120], status_col=6, wrap_cols=(7,))


def _unknown(ws, st: CheckState) -> None:
    rows = [["event", name, "", count, "", ""] for name, count in sorted(st.unknown_events.items())]
    for (ev, prop), info in sorted(st.unknown_props.items()):
        types = ", ".join(f"{t} ×{n}" for t, n in info["types"].items())
        rows.append(["property", ev, prop, info["count"], types, json.dumps(info["example"], ensure_ascii=False)])
    _table(ws, ["Kind", "Event", "Property", "Times seen", "JSON types", "Example value"],
           rows, [10, 24, 24, 11, 20, 50])


def _flows(ws, flows: list[FlowResult]) -> None:
    rows = [[f.flow, f.subject, f.result, f.details, ", ".join(map(str, f.seqs))] for f in flows]
    _table(ws, ["Flow", "Subject", "Result", "Details", "Event #s"], rows, [16, 24, 9, 90, 40],
           status_col=3, wrap_cols=(4, 5))


def _drift(ws, schema: Schema) -> None:
    rows = [[d.kind, d.event, d.prop or "", d.sheet, d.tool, d.note] for d in schema.drift]
    _table(ws, ["Kind", "Event", "Property", "Sheet says", "Validator uses", "Note"], rows,
           [18, 22, 20, 45, 45, 55], wrap_cols=(4, 5, 6))


def _schema(ws, schema: Schema) -> None:
    rows = []
    for f in schema.base_fields:
        req = "yes" if f in schema.base_required else ("all-or-none" if f in schema.base_all_or_none else "no")
        rows.append(["(all events)", f, "string", "", req, "", ", ".join(schema.base_examples.get(f, [])), "", "base field"])
    for ev in schema.events.values():
        for p in ev.props.values():
            if p.not_logged:
                req = "not in log"
            elif not p.required:
                req = "no"
            elif p.required_when:
                req = "when " + ", ".join(f"{k}={v}" for k, v in p.required_when.items())
            else:
                req = "yes"
            rng = ""
            if p.min is not None or p.max is not None:
                rng = f"{'' if p.min is None else p.min} .. {'' if p.max is None else p.max}"
            rows.append([ev.name, p.name, p.type or "?", p.sheet_type or "?", req,
                         " | ".join(map(str, p.allowed)) if p.allowed is not None else "",
                         " | ".join(map(str, p.examples)), rng, p.rule_source])
    _table(ws, ["Event", "Property", "Type", "Sheet type", "Required", "Allowed (strict)", "Sheet examples", "Range", "Rules applied"],
           rows, [22, 22, 8, 10, 14, 36, 40, 12, 50], wrap_cols=(6, 7))
