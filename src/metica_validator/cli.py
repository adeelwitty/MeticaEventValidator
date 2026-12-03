"""mev: capture a game's Metica events from a device and validate them against its schema sheet.

  mev gui                          open the GUI in the browser
  mev capture android|ios          capture from a USB device in the terminal
  mev validate <log>               validate a saved log
  mev schema                       show how the schema sheet is read
  mev devices                      list attached devices and log tools
"""

from __future__ import annotations

import argparse
import datetime as _dt
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

from . import __version__
from .devices import DeviceError, build_capture, list_devices
from .engine import NO_EVENTS_HINT, Capture, Validator, guess_platform
from .model import ERROR, WARNING, Event, Issue
from .schema import Schema, SchemaError, list_profiles, load_schema


class Style:
    def __init__(self, enabled: bool):
        self.on = enabled

    def _c(self, code, s):
        return f"\x1b[{code}m{s}\x1b[0m" if self.on else s

    def red(self, s): return self._c("31", s)
    def yellow(self, s): return self._c("33", s)
    def green(self, s): return self._c("32", s)
    def dim(self, s): return self._c("2", s)
    def bold(self, s): return self._c("1", s)


def print_event(ev: Event, found: list[Issue], s: Style) -> None:
    errs = [i for i in found if i.severity == ERROR]
    warns = [i for i in found if i.severity == WARNING]
    ts = ev.timestamp.split()[-1] if ev.timestamp else ""
    head = f"  #{ev.seq:<4} {s.dim(ts):<12} "
    if errs:
        line = head + s.red(f"✗ {ev.name}") + "  " + errs[0].message
        more = len(errs) + len(warns) - 1
    elif warns:
        line = head + s.yellow(f"! {ev.name}") + "  " + warns[0].message
        more = len(warns) - 1
    else:
        line = head + s.green(f"✓ {ev.name}")
        more = 0
    if more > 0:
        line += s.dim(f"  (+{more} more)")
    print(line, flush=True)


def print_summary(v: Validator, report_path: Path, s: Style) -> int:
    flows, issues = v.flows_and_issues()
    t = v.totals(issues)
    print()
    print(s.bold("Summary"))
    print(f"  events captured     {t['events']}")
    print(f"  schema coverage     {t['fired']} of {t['schema_events']} events fired")
    if t["unknown_events"]:
        print(f"  unknown events      {', '.join(t['unknown_events'])}")
    print(f"  issues              {s.red(str(t['errors']) + ' errors')}, "
          f"{s.yellow(str(t['warnings']) + ' warnings')}, {t['info']} info")
    if flows:
        counts: dict[str, int] = {}
        for f in flows:
            counts[f.result] = counts.get(f.result, 0) + 1
        print("  flow checks         " + ", ".join(f"{k} {n}" for k, n in sorted(counts.items())))
    if not t["events"]:
        print(s.yellow("  " + NO_EVENTS_HINT))
    print(f"\n  report: {report_path}")
    return 1 if t["errors"] else 0


def _schema(args, workdir: Path) -> Schema:
    schema, _ = load_schema(args.schema, args.rules, workdir, args.profile)
    return schema


# ---------------------------------------------------------------------------------------

def cmd_validate(args) -> int:
    s = Style(sys.stdout.isatty() and not args.no_color)
    log = Path(args.log).expanduser()
    if not log.is_file():
        print(f"log not found: {log}", file=sys.stderr)
        return 2
    with tempfile.TemporaryDirectory() as tmp:
        schema = _schema(args, Path(tmp))
    v = Validator(schema)
    with open(log, encoding="utf-8", errors="replace") as f:
        for line in f:
            for ev, found in v.feed(line):
                if args.verbose:
                    print_event(ev, found, s)
    v.finalize()
    out = Path(args.output).expanduser() if args.output else log.with_name(log.stem + "-report.xlsx")
    v.write_report(out, str(log), args.platform or guess_platform(v.extractor.sources))
    return print_summary(v, out, s)


def cmd_capture(args) -> int:
    s = Style(sys.stdout.isatty() and not args.no_color)
    stamp = _dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    out_dir = Path(args.out).expanduser() if args.out else Path("reports") / f"{stamp}-{args.platform}"
    try:
        cmd, device, platform = build_capture(
            args.platform, args.serial if args.platform == "android" else args.udid, adb=args.adb,
            clear=args.clear, from_buffer=args.from_buffer, all_tags=args.all_tags, process=args.process)
    except DeviceError as e:
        print(str(e), file=sys.stderr)
        return 2

    out_dir.mkdir(parents=True, exist_ok=True)
    print("Loading schema …")
    schema = _schema(args, out_dir)
    print(f"  {len(schema.events)} events ({schema.rules_path}), {len(schema.drift)} drift notes")

    log_path = out_dir / "capture.log"
    report_path = out_dir / "report.xlsx"
    print(f"Capturing from {device}. Play the game; press Ctrl-C to stop and write the report.")
    if args.duration:
        print(f"  (stops by itself after {args.duration}s)")
    print(s.dim(f"  raw log: {log_path}\n"))

    v = Validator(schema)
    done = threading.Event()

    def on_line(line: str) -> None:
        for ev, found in v.feed(line):
            if not args.quiet:
                print_event(ev, found, s)

    cap = Capture(cmd, log_path, on_line, on_exit=lambda code: done.set())
    cap.start()
    deadline = time.monotonic() + args.duration if args.duration else None
    try:
        # Short waits so Ctrl-C gets through on Windows too.
        while not done.wait(0.5):
            if deadline and time.monotonic() >= deadline:
                break
    except KeyboardInterrupt:
        pass
    finally:
        cap.stop()

    v.finalize()
    v.write_report(report_path, str(log_path), platform, device)
    return print_summary(v, report_path, s)


def cmd_schema(args) -> int:
    with tempfile.TemporaryDirectory() as tmp:
        schema = _schema(args, Path(tmp))
    print(f"Schema: {schema.source}\nRules:  {schema.rules_path}\n")
    for ev in schema.events.values():
        print(f"{ev.name}  [{ev.category}]")
        for p in ev.props.values():
            bits = [p.type or "?"]
            if p.allowed is not None:
                bits.append("one of " + "|".join(map(str, p.allowed)))
            if p.not_logged:
                bits.append("not in log")
            elif p.required_when:
                bits.append("required when " + ", ".join(f"{k}={v}" for k, v in p.required_when.items()))
            elif not p.required:
                bits.append("optional")
            print(f"    {p.name:<24} {', '.join(bits)}")
    if schema.drift:
        print(f"\nSchema drift ({len(schema.drift)}):")
        for d in schema.drift:
            print(f"  [{d.kind}] {d.event}{'.' + d.prop if d.prop else ''}: sheet {d.sheet!r} → {d.tool!r}  {d.note}")
    return 0


def cmd_devices(args) -> int:
    info = list_devices()
    print(f"adb: {info['adb'] or 'not found'}")
    print(f"idevicesyslog: {info['idevicesyslog'] or 'not found (brew install libimobiledevice)'}")
    for d in info["devices"]:
        print(f"  {d['platform']:<8} {d['id']}  {d['label']}")
    if not info["devices"]:
        print("  (no devices attached)")
    print("\nProfiles: " + ", ".join(f"{p['name']} ({p['title']})" for p in list_profiles()))
    return 0


def cmd_gui(args) -> int:
    from .gui.server import serve
    return serve(host=args.host, port=args.port, open_browser=not args.no_browser,
                 reports_dir=Path(args.reports).expanduser())


# ---------------------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="mev", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--version", action="version", version=f"mev {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    def schema_opts(sp):
        sp.add_argument("--schema", help="event-schema .xlsx path or Google Sheet URL (required unless the profile has one)")
        sp.add_argument("--profile", help="built-in profile: generic (default), idle_game_example; see `mev devices`")
        sp.add_argument("--rules", help="custom rules .toml (instead of a built-in profile)")
        sp.add_argument("--no-color", action="store_true", help="plain output")

    g = sub.add_parser("gui", help="open the GUI in the browser (local only)")
    g.add_argument("--port", type=int, default=8765, help="port (default 8765; a free one if taken)")
    g.add_argument("--host", default="127.0.0.1", help=argparse.SUPPRESS)
    g.add_argument("--reports", default="reports", help="folder for session folders (default ./reports)")
    g.add_argument("--no-browser", action="store_true", help="don't open the browser")
    g.set_defaults(func=cmd_gui)

    c = sub.add_parser("capture", help="capture events live from a USB device, then write the report")
    c.add_argument("platform", choices=["android", "ios"])
    schema_opts(c)
    c.add_argument("--out", help="session folder (default: ./reports/<time>-<platform>)")
    c.add_argument("--duration", type=int, help="stop after this many seconds instead of waiting for Ctrl-C")
    c.add_argument("--quiet", action="store_true", help="don't print each event as it arrives")
    c.add_argument("--serial", help="Android: device serial when several are attached")
    c.add_argument("--adb", help="Android: path to adb (default: PATH, Android SDK, then Unity's bundled SDK)")
    c.add_argument("--clear", action="store_true", help="Android: clear the device log buffer first")
    c.add_argument("--from-buffer", action="store_true", help="Android: include what's already in the log buffer")
    c.add_argument("--all-tags", action="store_true", help="Android: keep every logcat tag, not just Unity")
    c.add_argument("--udid", help="iOS: device UDID when several are attached")
    c.add_argument("--process", help="iOS: only this process's syslog (e.g. the app's executable name)")
    c.set_defaults(func=cmd_capture)

    v = sub.add_parser("validate", help="validate a saved log (logcat, idevicesyslog, or plain Unity log)")
    v.add_argument("log")
    schema_opts(v)
    v.add_argument("-o", "--output", help="report path (default: <log>-report.xlsx next to the log)")
    v.add_argument("--platform", help="label for the report (default: guessed from the log)")
    v.add_argument("-v", "--verbose", action="store_true", help="print each event")
    v.set_defaults(func=cmd_validate)

    sc = sub.add_parser("schema", help="show the schema as the validator reads it, and its drift notes")
    schema_opts(sc)
    sc.set_defaults(func=cmd_schema)

    d = sub.add_parser("devices", help="list attached devices, log tools and profiles")
    d.set_defaults(func=cmd_devices)
    return p


def main(argv: list[str] | None = None) -> int:
    # Line-buffer stdout so status lines show up promptly when piped (e.g. into a file), and
    # don't crash on ✓/✗ in a console with a legacy code page.
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(line_buffering=True, errors="replace")
    if os.name == "nt":
        os.system("")  # turns on ANSI colours in the Windows console
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except SchemaError as e:
        print(f"schema: {e}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130
