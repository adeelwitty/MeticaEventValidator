"""The validation engine shared by the CLI and the GUI.

Validator: feeds log lines through the extractor and per-event checks, keeps everything
captured so far, and gives snapshots (coverage, totals, live flow results) at any time.
Capture:   runs a device log tool (adb logcat / idevicesyslog) and hands each line over.
"""

from __future__ import annotations

import subprocess
import threading
from collections import Counter
from pathlib import Path
from typing import Callable

from .checks import CheckState, check_event
from .flows import run_flows
from .logparse import EventExtractor
from .model import ERROR, INFO, WARNING, Event, FlowResult, Issue
from .report import RunInfo, write_report
from .schema import Schema

NO_EVENTS_HINT = (
    "No [Metica] events found. Event logs only exist in a development build or with the game's "
    "debug logging turned on, and only for events sent while the capture was running."
)
NO_SESSION_START_NOTE = (
    "No sessionStart / install in this capture: the app was already running, or logs were turned on "
    "after launch. To cover start-up events, keep logs on and relaunch the app while capturing."
)


def status_of(issues: list[Issue]) -> str:
    sev = {i.severity for i in issues}
    return "FAIL" if ERROR in sev else "WARN" if WARNING in sev else "PASS"


class Validator:
    """Thread-safe: a capture thread feeds lines while the GUI reads snapshots."""

    def __init__(self, schema: Schema):
        self.schema = schema
        self.extractor = EventExtractor()
        self.state = CheckState()
        self.events: list[Event] = []
        self.issues: list[Issue] = []
        self.flows: list[FlowResult] | None = None    # set by finalize()
        self.lock = threading.RLock()

    # -- feeding ------------------------------------------------------------------------
    def feed(self, line: str) -> list[tuple[Event, list[Issue]]]:
        with self.lock:
            return [self._handle(ev) for ev in self.extractor.feed(line)]

    def close(self) -> list[tuple[Event, list[Issue]]]:
        with self.lock:
            return [self._handle(ev) for ev in self.extractor.finish()]

    def _handle(self, ev: Event) -> tuple[Event, list[Issue]]:
        found = check_event(ev, self.schema, self.state)
        self.events.append(ev)
        self.issues.extend(found)
        return ev, found

    def finalize(self) -> list[FlowResult]:
        """End of input: flush partial events and add flow results and their issues."""
        with self.lock:
            if self.flows is not None:
                return self.flows
            self.close()
            flows, flow_issues = run_flows(self.events, self.schema.flows)
            self.issues.extend(flow_issues)
            for i in flow_issues:
                if i.seq is not None:
                    self.state.issues_by_seq[i.seq].append(i)
            self.flows = flows
            return flows

    # -- snapshots ----------------------------------------------------------------------
    def flows_and_issues(self) -> tuple[list[FlowResult], list[Issue]]:
        """Flow results plus all issues; flows computed on the fly while still capturing."""
        with self.lock:
            if self.flows is not None:
                return self.flows, list(self.issues)
            flows, flow_issues = run_flows(list(self.events), self.schema.flows)
            return flows, self.issues + flow_issues

    def coverage(self, issues: list[Issue]) -> list[dict]:
        """One row per schema event (then unknown events): count, status, problem counts."""
        with self.lock:
            by_event: dict[str, list[Issue]] = {}
            for i in issues:
                by_event.setdefault(i.event, []).append(i)
            counts = self.state.counts
            rows = []
            names = list(self.schema.events) + sorted(n for n in counts if n not in self.schema.events)
            for n in names:
                evi = by_event.get(n, [])
                count = counts.get(n, 0)
                spec = self.schema.events.get(n)
                if spec is None:
                    status = "UNKNOWN" if n in self.state.unknown_events else status_of(evi)
                elif count == 0:
                    status = "NOT FIRED"
                else:
                    status = status_of(evi)
                sev = Counter(i.severity for i in evi)
                first = next((i.message for i in evi if i.severity == ERROR),
                             next((i.message for i in evi if i.severity == WARNING), ""))
                rows.append({"name": n, "category": spec.category if spec else "unknown", "count": count,
                             "status": status, "errors": sev.get(ERROR, 0), "warnings": sev.get(WARNING, 0),
                             "first_problem": first})
            return rows

    def totals(self, issues: list[Issue]) -> dict:
        with self.lock:
            sev = Counter(i.severity for i in issues)
            fired = sum(1 for n in self.schema.events if self.state.counts.get(n))
            return {"events": len(self.events), "unreadable": sum(1 for e in self.events if e.parse_error),
                    "errors": sev.get(ERROR, 0), "warnings": sev.get(WARNING, 0), "info": sev.get(INFO, 0),
                    "fired": fired, "schema_events": len(self.schema.events),
                    "unknown_events": sorted(self.state.unknown_events), "lines_read": self.extractor.lines_read}

    def notes(self) -> list[str]:
        notes = []
        for ev in self.schema.events.values():
            hidden = [p.name for p in ev.props.values() if p.not_logged]
            if hidden:
                notes.append(f"{ev.name}: {', '.join(hidden)} not printed in the log, so not checked.")
        if not self.events:
            notes.append(NO_EVENTS_HINT)
        elif not any(e.name in ("sessionStart", "install") for e in self.events):
            notes.append(NO_SESSION_START_NOTE)
        return notes

    def write_report(self, path: Path, log_path: str, platform: str, device: str = "") -> Path:
        """Write the .xlsx report; a mid-capture snapshot if not finalized yet."""
        with self.lock:
            flows, issues = self.flows_and_issues()
            ex = self.extractor
            run = RunInfo(log_path=log_path, platform=platform, schema_source=self.schema.source,
                          rules_path=self.schema.rules_path, lines_read=ex.lines_read,
                          first_timestamp=ex.first_timestamp, last_timestamp=ex.last_timestamp,
                          device=device, notes=self.notes())
            write_report(path, run, self.schema, list(self.events), self.state, issues, flows)
        return path


def guess_platform(sources: set[str]) -> str:
    if "logcat" in sources:
        return "Android (logcat)"
    if "syslog" in sources:
        return "iOS (syslog)"
    return "plain log"


class Capture:
    """Runs a log tool, saves its raw output, and hands each line to on_line on a thread."""

    def __init__(self, cmd: list[str], raw_path: Path, on_line: Callable[[str], None],
                 on_exit: Callable[[int | None], None] | None = None):
        self.cmd = cmd
        self.raw_path = raw_path
        self.on_line = on_line
        self.on_exit = on_exit
        self.proc: subprocess.Popen | None = None
        self.thread: threading.Thread | None = None
        self.stopping = False

    def start(self) -> None:
        self.raw_path.parent.mkdir(parents=True, exist_ok=True)
        self.proc = subprocess.Popen(self.cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                     encoding="utf-8", errors="replace", bufsize=1)
        self.thread = threading.Thread(target=self._run, name="capture", daemon=True)
        self.thread.start()

    def _run(self) -> None:
        assert self.proc and self.proc.stdout
        with open(self.raw_path, "w", encoding="utf-8") as raw:
            for line in self.proc.stdout:
                raw.write(line)
                raw.flush()
                self.on_line(line)
        code = self.proc.wait()
        if self.on_exit:
            self.on_exit(None if self.stopping else code)

    def stop(self, timeout: float = 5.0) -> None:
        self.stopping = True
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        if self.thread and self.thread is not threading.current_thread():
            self.thread.join(timeout=timeout)
