"""The GUI's local web server.

Serves a single page plus a small JSON API, and streams live updates to the page with
server-sent events (GET /api/stream). It binds to 127.0.0.1 only: captures contain device
and ad ids. POSTs must carry the X-MEV header (blocks cross-site form posts) and the Host
header must be local (blocks DNS rebinding).

Stream messages (JSON, field "type"):
  schema  the loaded schema (or loading / error state)
  reset   a new session started; clear the page's event list
  event   one captured event with its per-event issues
  status  session state, totals, coverage per schema event, grouped issues, flow results
  toast   a one-off message for the user
"""

from __future__ import annotations

import datetime as _dt
import json
import mimetypes
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from pathlib import Path
from urllib.parse import urlparse

from ..devices import DeviceError, build_capture, list_devices
from ..engine import Capture, Validator, guess_platform, status_of
from ..model import SEVERITY_ORDER, Event, Issue
from ..schema import Schema, SchemaError, is_url, list_profiles, load_schema

CONFIG_DIR = Path(os.environ.get("MEV_HOME", Path.home() / ".mev"))
MAX_UPLOAD = 512 * 1024 * 1024


# ---------------------------------------------------------------------------------------
# Session and app state
# ---------------------------------------------------------------------------------------

class Session:
    def __init__(self, mode: str, out_dir: Path, validator: Validator, platform: str, device: str, source: str):
        self.mode = mode                 # live | file
        self.out_dir = out_dir
        self.validator = validator
        self.platform = platform
        self.device = device
        self.source = source             # device label or uploaded log name
        self.state = "running"           # running | done | error
        self.started = time.time()
        self.ended: float | None = None
        self.capture: Capture | None = None
        self.log_path = out_dir / "capture.log"
        self.report_path = out_dir / "report.xlsx"
        self.report_ready = False
        self.message = ""


class App:
    def __init__(self, reports_dir: Path):
        self.reports_dir = reports_dir.resolve()
        self.lock = threading.RLock()
        self.clients: list[queue.Queue] = []
        self.settings = self._load_settings()
        self.schema: Schema | None = None
        self.schema_local: Path | None = None
        self.schema_state = {"loading": False, "error": ""}
        self.session: Session | None = None
        self.dirty = threading.Event()
        threading.Thread(target=self._ticker, name="status", daemon=True).start()

    # -- settings -----------------------------------------------------------------------
    def _load_settings(self) -> dict:
        try:
            return json.loads((CONFIG_DIR / "settings.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def save_settings(self, **changes) -> None:
        self.settings.update(changes)
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        (CONFIG_DIR / "settings.json").write_text(json.dumps(self.settings, indent=2), encoding="utf-8")

    # -- broadcasting -------------------------------------------------------------------
    def broadcast(self, msg: dict) -> None:
        with self.lock:
            for q in list(self.clients):
                q.put(msg)

    def subscribe(self) -> queue.Queue:
        q: queue.Queue = queue.Queue()
        with self.lock:
            q.put(self.schema_msg())
            s = self.session
            if s is not None:
                q.put({"type": "reset"})
                for ev in list(s.validator.events):
                    q.put({**event_msg(ev, s.validator.state.issues_by_seq.get(ev.seq, [])), "replay": True})
            q.put(self.status_msg())
            self.clients.append(q)
        return q

    def unsubscribe(self, q: queue.Queue) -> None:
        with self.lock:
            if q in self.clients:
                self.clients.remove(q)

    def _ticker(self) -> None:
        while True:
            self.dirty.wait()
            time.sleep(0.4)          # batch bursts of events into one status update
            self.dirty.clear()
            try:
                self.broadcast(self.status_msg())
            except Exception as e:   # keep the ticker alive whatever happens
                print(f"status update failed: {e}", file=sys.stderr)

    # -- schema -------------------------------------------------------------------------
    def load_schema(self, source: str | None = None, profile: str | None = None,
                    rules_path: str | None = None, *, background: bool = False) -> None:
        source = source if source is not None else self.settings.get("schema_source")
        profile = profile if profile is not None else self.settings.get("profile", "generic")
        rules_path = rules_path if rules_path is not None else self.settings.get("rules_path")
        self.save_settings(schema_source=source, profile=profile, rules_path=rules_path)

        def work():
            try:
                cache = CONFIG_DIR / "schema-cache"
                schema, local = load_schema(source or None, rules_path or None, cache, profile)
                with self.lock:
                    self.schema, self.schema_local = schema, local
                    self.schema_state = {"loading": False, "error": ""}
            except (SchemaError, OSError, ValueError) as e:
                with self.lock:
                    self.schema_state = {"loading": False, "error": str(e)}
            except Exception as e:  # a malformed sheet can fail anywhere in openpyxl
                with self.lock:
                    self.schema_state = {"loading": False, "error": f"couldn't read the schema: {e}"}
            self.broadcast(self.schema_msg())
            self.dirty.set()

        with self.lock:
            self.schema_state = {"loading": True, "error": ""}
        self.broadcast(self.schema_msg())
        if background:
            threading.Thread(target=work, daemon=True).start()
        else:
            work()

    def schema_msg(self) -> dict:
        s = self.schema
        st = self.settings
        msg = {"type": "schema", "loading": self.schema_state["loading"], "error": self.schema_state["error"],
               "source": st.get("schema_source") or "", "profile": st.get("profile", "generic"),
               "rules_path": st.get("rules_path") or "", "profiles": list_profiles(), "loaded": s is not None}
        if s is not None:
            msg.update({
                "loaded_source": s.source,
                "source_name": _source_name(s.source),
                "rules": s.rules_path,
                "events": [{"name": e.name, "category": e.category, "description": e.description,
                            "props": [{"name": p.name, "type": p.type or "?",
                                       "required": "not in log" if p.not_logged else
                                       ("when " + ", ".join(f"{k}={v}" for k, v in p.required_when.items())
                                        if p.required_when else ("yes" if p.required else "no")),
                                       "allowed": p.allowed} for p in e.props.values()]}
                           for e in s.events.values()],
                "drift": [d.__dict__ for d in s.drift],
                "flows_enabled": [k for k, v in s.flows.items() if v is True],
            })
        return msg

    # -- status -------------------------------------------------------------------------
    def status_msg(self) -> dict:
        with self.lock:
            s = self.session
            if s is None:
                cov = [{"name": e.name, "category": e.category, "count": 0, "status": "NOT FIRED",
                        "errors": 0, "warnings": 0, "first_problem": ""}
                       for e in (self.schema.events.values() if self.schema else [])]
                n = len(cov)
                return {"type": "status", "session": None, "coverage": cov, "issues": [], "flows": [], "notes": [],
                        "totals": {"events": 0, "unreadable": 0, "errors": 0, "warnings": 0, "info": 0,
                                   "fired": 0, "schema_events": n, "unknown_events": [], "lines_read": 0}}
            v = s.validator
            flows, issues = v.flows_and_issues()
            return {
                "type": "status",
                "session": {"mode": s.mode, "state": s.state, "platform": s.platform, "device": s.device,
                            "source": s.source, "started": s.started, "ended": s.ended, "now": time.time(),
                            "out_dir": str(s.out_dir), "report_ready": s.report_ready, "message": s.message},
                "totals": v.totals(issues),
                "coverage": v.coverage(issues),
                "issues": group_issues(issues),
                "flows": [{"flow": f.flow, "subject": f.subject, "result": f.result, "details": f.details,
                           "seqs": f.seqs} for f in flows],
                "notes": v.notes() if s.state != "running" else [],
            }

    # -- sessions -----------------------------------------------------------------------
    def _new_session_dir(self, label: str) -> Path:
        stamp = _dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        d = self.reports_dir / f"{stamp}-{label}"
        n = 2
        while d.exists():
            d = self.reports_dir / f"{stamp}-{label}-{n}"
            n += 1
        d.mkdir(parents=True)
        if self.schema_local and self.schema_local.is_file():
            shutil.copy(self.schema_local, d / "schema.xlsx")
        return d

    def start_live(self, platform: str, device_id: str | None, clear: bool, from_buffer: bool) -> Session:
        with self.lock:
            self._require_idle()
            schema = self._require_schema()
        cmd, device, platform_label = build_capture(platform, device_id, clear=clear, from_buffer=from_buffer)
        with self.lock:
            self._require_idle()
            out_dir = self._new_session_dir(platform)
            s = Session("live", out_dir, Validator(schema), platform_label, device, device)
            self.session = s

            def on_line(line: str) -> None:
                with self.lock:
                    for ev, found in s.validator.feed(line):
                        self.broadcast(event_msg(ev, found))
                self.dirty.set()

            def on_exit(code: int | None) -> None:
                if code is not None and s.state == "running":
                    # The log tool ended without Stop: usually the device was unplugged.
                    self.finish(s, message=f"The log tool stopped (exit code {code}): device disconnected? "
                                           f"The report covers what was captured.")

            s.capture = Capture(cmd, s.log_path, on_line, on_exit)
            self.broadcast({"type": "reset"})
            s.capture.start()
        self.dirty.set()
        return s

    def start_file(self, name: str, data: bytes) -> Session:
        with self.lock:
            self._require_idle()
            schema = self._require_schema()
            out_dir = self._new_session_dir("log")
            s = Session("file", out_dir, Validator(schema), "saved log", "", name)
            s.log_path.write_bytes(data)
            self.session = s
            self.broadcast({"type": "reset"})

        def work():
            text = data.decode("utf-8", errors="replace")
            for i, line in enumerate(text.splitlines(keepends=True)):
                with self.lock:
                    for ev, found in s.validator.feed(line):
                        self.broadcast(event_msg(ev, found))
                if i % 2000 == 0:
                    self.dirty.set()
            s.platform = guess_platform(s.validator.extractor.sources)
            self.finish(s)

        threading.Thread(target=work, name="validate-log", daemon=True).start()
        return s

    def finish(self, s: Session, message: str = "") -> None:
        if s.capture is not None:
            s.capture.stop()
        with self.lock:
            if s.state != "running":
                return
            s.validator.finalize()
            try:
                s.validator.write_report(s.report_path, str(s.log_path), s.platform, s.device)
                s.report_ready = True
                s.state = "done"
            except OSError as e:
                s.state = "error"
                message = f"Couldn't write the report: {e}"
            s.ended = time.time()
            s.message = message
        if message:
            self.broadcast({"type": "toast", "level": "warn", "text": message})
        self.dirty.set()

    def export_now(self) -> Path:
        with self.lock:
            s = self.session
            if s is None:
                raise ApiError("No session yet.")
            s.validator.write_report(s.report_path, str(s.log_path), s.platform, s.device)
            s.report_ready = True
        self.dirty.set()
        return s.report_path

    def _require_idle(self) -> None:
        if self.session is not None and self.session.state == "running":
            raise ApiError("A session is already running. Stop it first.", HTTPStatus.CONFLICT)

    def _require_schema(self) -> Schema:
        if self.schema is None:
            raise ApiError("Load an event schema first.")
        return self.schema

    def shutdown(self) -> None:
        s = self.session
        if s is not None and s.state == "running" and s.mode == "live":
            self.finish(s)


class ApiError(Exception):
    def __init__(self, message: str, status: HTTPStatus = HTTPStatus.BAD_REQUEST):
        super().__init__(message)
        self.status = status


# ---------------------------------------------------------------------------------------
# Message builders
# ---------------------------------------------------------------------------------------

def event_msg(ev: Event, issues: list[Issue]) -> dict:
    shown = [i for i in issues]
    msg = {
        "type": "event", "seq": ev.seq, "time": ev.timestamp, "line": ev.line_no, "name": ev.name,
        "method": ev.method, "status": status_of(shown),
        "issues": [{"severity": i.severity, "check": i.check, "prop": i.prop, "message": i.message} for i in shown],
        "fields": ev.fields() if (ev.payload is not None or ev.header) else None,
    }
    if ev.parse_error:
        msg["raw"] = ev.raw[:4000]
    return msg


def group_issues(issues: list[Issue], limit: int = 1000) -> list[dict]:
    groups: dict[tuple, dict] = {}
    for i in issues:
        key = (i.severity, i.check, i.event, i.prop)
        g = groups.get(key)
        if g is None:
            groups[key] = {"severity": i.severity, "check": i.check, "event": i.event, "prop": i.prop,
                           "count": 1, "message": i.message, "first_seq": i.seq, "seqs": [i.seq] if i.seq else []}
        else:
            g["count"] += 1
            if i.seq and len(g["seqs"]) < 50:
                g["seqs"].append(i.seq)
    out = sorted(groups.values(), key=lambda g: (SEVERITY_ORDER[g["severity"]], g["event"], g["prop"] or ""))
    return out[:limit]


def _source_name(src: str) -> str:
    if is_url(src):
        m = re.search(r"/d/([\w-]{6})", src)
        return f"Google Sheet {m.group(1)}…" if m else src
    return Path(src).name


def _safe_name(name: str, default: str) -> str:
    name = Path(name or default).name
    name = re.sub(r"[^\w.\- ]+", "_", name).strip() or default
    return name[:120]


# ---------------------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------------------

def make_handler(app: App, port_ref: dict):
    static_root = resources.files("metica_validator").joinpath("gui").joinpath("static")

    class Handler(BaseHTTPRequestHandler):
        server_version = "mev"
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):  # quiet
            pass

        # -- helpers ---------------------------------------------------------------------
        def _host_ok(self) -> bool:
            host = (self.headers.get("Host") or "").split(":")[0]
            return host in ("127.0.0.1", "localhost", "[::1]", "::1")

        def _send(self, status: int, body: bytes, ctype: str, extra: dict | None = None) -> None:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _json(self, obj, status: int = 200) -> None:
            self._send(status, json.dumps(obj).encode(), "application/json")

        def _error(self, message: str, status: int = 400) -> None:
            self._json({"error": message}, status)

        def _body(self) -> bytes:
            n = int(self.headers.get("Content-Length") or 0)
            if n > MAX_UPLOAD:
                raise ApiError("File too large.", HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
            return self.rfile.read(n) if n else b""

        def _json_body(self) -> dict:
            raw = self._body()
            try:
                return json.loads(raw or b"{}")
            except ValueError:
                raise ApiError("Bad JSON.")

        # -- GET -------------------------------------------------------------------------
        def do_GET(self):
            if not self._host_ok():
                return self._error("Forbidden host.", 403)
            path = urlparse(self.path).path
            try:
                if path in ("/", "/index.html"):
                    return self._static("index.html")
                if path.startswith("/static/"):
                    return self._static(path[len("/static/"):])
                if path == "/api/stream":
                    return self._stream()
                if path == "/api/devices":
                    return self._json(list_devices())
                if path == "/api/report":
                    return self._report()
                return self._error("Not found.", 404)
            except ApiError as e:
                return self._error(str(e), e.status)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def _static(self, name: str) -> None:
            if "/" in name or name.startswith("."):
                return self._error("Not found.", 404)
            f = static_root.joinpath(name)
            if not f.is_file():
                return self._error("Not found.", 404)
            ctype = mimetypes.guess_type(name)[0] or "application/octet-stream"
            if ctype.startswith("text/") or ctype.endswith("javascript"):
                ctype += "; charset=utf-8"
            self._send(200, f.read_bytes(), ctype)

        def _report(self) -> None:
            s = app.session
            if s is None or not s.report_ready or not s.report_path.is_file():
                raise ApiError("No report yet.", HTTPStatus.NOT_FOUND)
            name = f"metica-report-{s.out_dir.name}.xlsx"
            self._send(200, s.report_path.read_bytes(),
                       "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                       {"Content-Disposition": f'attachment; filename="{name}"'})

        def _stream(self) -> None:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            self.close_connection = True
            q = app.subscribe()
            try:
                while True:
                    try:
                        msg = q.get(timeout=15)
                        data = json.dumps(msg, default=str)
                        self.wfile.write(f"data: {data}\n\n".encode())
                    except queue.Empty:
                        self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
            finally:
                app.unsubscribe(q)

        # -- POST ------------------------------------------------------------------------
        def do_POST(self):
            if not self._host_ok() or self.headers.get("X-MEV") != "1":
                return self._error("Forbidden.", 403)
            path = urlparse(self.path).path
            try:
                if path == "/api/schema":
                    b = self._json_body()
                    src = (b.get("source") or "").strip()
                    if src and not is_url(src) and not Path(src).expanduser().is_file():
                        raise ApiError("Enter a Google Sheet URL, an .xlsx link, or choose an .xlsx file.")
                    app.load_schema(src, b.get("profile"), b.get("rules_path", app.settings.get("rules_path")))
                    return self._json(app.schema_msg())
                if path == "/api/schema/upload":
                    name = _safe_name(self.headers.get("X-Filename", ""), "schema.xlsx")
                    data = self._body()
                    if data[:2] != b"PK":
                        raise ApiError("That file isn't an .xlsx workbook.")
                    dest = CONFIG_DIR / "uploads" / name
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    dest.write_bytes(data)
                    app.load_schema(str(dest))
                    return self._json(app.schema_msg())
                if path == "/api/profile":
                    b = self._json_body()
                    app.load_schema(None, b.get("profile") or "generic", "")
                    return self._json(app.schema_msg())
                if path == "/api/rules/upload":
                    name = _safe_name(self.headers.get("X-Filename", ""), "rules.toml")
                    dest = CONFIG_DIR / "uploads" / name
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    dest.write_bytes(self._body())
                    app.load_schema(None, None, str(dest))
                    return self._json(app.schema_msg())
                if path == "/api/session/start":
                    b = self._json_body()
                    try:
                        app.start_live(b.get("platform", "android"), b.get("device_id") or None,
                                       bool(b.get("clear")), bool(b.get("from_buffer")))
                    except DeviceError as e:
                        raise ApiError(str(e))
                    return self._json({"ok": True})
                if path == "/api/session/stop":
                    s = app.session
                    if s is None or s.state != "running":
                        raise ApiError("Nothing is running.")
                    app.finish(s)
                    return self._json({"ok": True, "report": str(s.report_path)})
                if path == "/api/session/validate-log":
                    name = _safe_name(self.headers.get("X-Filename", ""), "capture.log")
                    app.start_file(name, self._body())
                    return self._json({"ok": True})
                if path == "/api/session/export":
                    return self._json({"ok": True, "report": str(app.export_now())})
                if path == "/api/open-folder":
                    s = app.session
                    target = s.out_dir if s else app.reports_dir
                    target.mkdir(parents=True, exist_ok=True)
                    _open_path(target)
                    return self._json({"ok": True, "path": str(target)})
                return self._error("Not found.", 404)
            except ApiError as e:
                return self._error(str(e), e.status)

    return Handler


def _open_path(p: Path) -> None:
    if sys.platform == "darwin":
        subprocess.Popen(["open", str(p)])
    elif os.name == "nt":
        os.startfile(str(p))  # type: ignore[attr-defined]
    else:
        subprocess.Popen(["xdg-open", str(p)])


def make_server(host: str, port: int, app: App) -> ThreadingHTTPServer:
    port_ref: dict = {}
    handler = make_handler(app, port_ref)
    last_err: OSError | None = None
    for p in [port, *range(port + 1, port + 20), 0] if port else [0]:
        try:
            srv = ThreadingHTTPServer((host, p), handler)
            srv.daemon_threads = True
            port_ref["port"] = srv.server_address[1]
            return srv
        except OSError as e:
            last_err = e
    raise last_err or OSError("no free port")


def serve(host: str = "127.0.0.1", port: int = 8765, open_browser: bool = True,
          reports_dir: Path = Path("reports")) -> int:
    if host not in ("127.0.0.1", "localhost", "::1"):
        print("The GUI only listens on this computer (127.0.0.1).", file=sys.stderr)
        host = "127.0.0.1"
    app = App(reports_dir)
    if app.settings.get("schema_source") or app.settings.get("profile"):
        src = app.settings.get("schema_source")
        if src or any(p["schema_url"] for p in list_profiles() if p["name"] == app.settings.get("profile")):
            app.load_schema(background=True)
    srv = make_server(host, port, app)
    url = f"http://127.0.0.1:{srv.server_address[1]}/"
    print(f"Metica Event Validator is running at {url}")
    print(f"Session folders go to {app.reports_dir}")
    print("Keep this window open while you use it; press Ctrl-C here to quit.")
    if open_browser:
        threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping …")
    finally:
        app.shutdown()
        srv.server_close()
    return 0
