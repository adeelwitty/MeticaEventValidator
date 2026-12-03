"""Extract Metica events from device logs.

The game's Metica analytics code logs each event as ONE Debug.Log message
spanning two lines:

    [Monetization] [Metica] LogCustomEvent: <eventName>
    Properties: {"properties":{...}}

    [Monetization] [Metica] LogImpressionEvent: <value>, <type>, <mediator>, <source>
    Payload: {...}

    [Monetization] [Metica] LogPurchaseEvent: <productId>, <currency>, <amount>, <status>
    Payload: {...}

    [Monetization] [Metica] LogSessionStartEvent | LogInstallEvent
    Payload: {...}

    [Monetization] [Metica] LogFullStateUpdateEvent: <n> attributes   (also Partial)
    Attributes: {...}

followed by Unity's managed stack trace (dev builds). Each output line of the log tool
carries its own prefix; this module strips the prefix, keys lines by the stream they came
from (logcat pid/tid, syslog pid), and reassembles header + JSON per stream, including JSON
that logcat split across entries.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Iterable, Iterator

from .model import CORE_KINDS, Event

ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")

# 12-03 15:31:02.123 12345 12399 I Unity   : message   (-v threadtime, optional year)
LOGCAT_THREADTIME = re.compile(
    r"^(?P<ts>(?:\d{4}-)?\d\d-\d\d\s+\d\d:\d\d:\d\d\.\d+)\s+(?P<pid>\d+)\s+(?P<tid>\d+)\s+"
    r"(?P<lvl>[VDIWEFS])\s+(?P<tag>.*?)\s*: ?(?P<msg>.*)$"
)
# I/Unity   (12345): message   (-v brief)
LOGCAT_BRIEF = re.compile(r"^(?P<lvl>[VDIWEFS])/(?P<tag>[^(]*?)\s*\(\s*(?P<pid>\d+)\): ?(?P<msg>.*)$")
# Dec  3 15:31:02.123456 iPhone MyGame(UnityFramework)[1234] <Notice>: message
SYSLOG = re.compile(
    r"^(?P<ts>[A-Z][a-z]{2}\s+\d+\s+\d\d:\d\d:\d\d(?:\.\d+)?)\s+(?P<host>\S+)\s+"
    r"(?P<proc>[^\[\s]+(?:\([^)]*\))?)\[(?P<pid>\d+)\]\s+<(?P<lvl>\w+)>: ?(?P<msg>.*)$"
)

HEADER_RE = re.compile(r"\[Metica\]\s+(?P<method>Log\w+Event)\b:?\s*(?P<args>.*)$")
MARKER_RE = re.compile(r"^\s*(?P<marker>Properties|Payload|Attributes):\s?(?P<rest>.*)$")
PURCHASE_ARGS = re.compile(r"^(?P<productId>.*?), (?P<currency>[^,]*), (?P<amount>[-+0-9.,Ee]+), (?P<status>[^,]*)$")

MAX_GAP_LINES = 4          # lines allowed between header and the Properties/Payload line
MAX_JSON_PIECES = 200      # logcat entries a single JSON payload may be split across
MAX_JSON_CHARS = 256 * 1024


@dataclass
class LogLine:
    line_no: int
    stream: str        # key that ties continuation lines together
    timestamp: str
    tag: str
    text: str
    prefixed: bool     # False = a bare line (continuation of the previous stream, or a plain dump)


def normalize(raw: str, line_no: int, last_stream: str) -> LogLine:
    line = ANSI_RE.sub("", raw.rstrip("\r\n"))
    m = LOGCAT_THREADTIME.match(line)
    if m:
        return LogLine(line_no, f"logcat:{m['pid']}:{m['tid']}", m["ts"], m["tag"].strip(), m["msg"], True)
    m = SYSLOG.match(line)
    if m:
        return LogLine(line_no, f"syslog:{m['pid']}", m["ts"], m["proc"], m["msg"], True)
    m = LOGCAT_BRIEF.match(line)
    if m:
        return LogLine(line_no, f"logcat:{m['pid']}", "", m["tag"].strip(), m["msg"], True)
    # Unprefixed: a continuation line of a multi-line syslog message, or a plain dump
    # (Unity Editor.log, Xcode console copy).
    return LogLine(line_no, last_stream, "", "", line, False)


def _json_end(text: str) -> int | None:
    """Index just past the top-level JSON object/array that starts text, or None if incomplete."""
    depth = 0
    in_str = False
    esc = False
    started = False
    for i, ch in enumerate(text):
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch in "{[":
            depth += 1
            started = True
        elif ch in "}]":
            depth -= 1
            if started and depth == 0:
                return i + 1
        elif not started and not ch.isspace():
            return None
    return None


class _BadConstant(ValueError):
    pass


def _reject_constant(name: str):
    raise _BadConstant(f"{name} is not valid JSON (Newtonsoft wrote a non-finite number)")


@dataclass
class _Pending:
    method: str
    args: str
    line_no: int
    timestamp: str
    header_text: str
    marker: str | None = None
    buffer: str = ""
    gap: int = 0
    pieces: int = 0


class EventExtractor:
    """Feed log lines one at a time; get completed Events back as soon as each is whole."""

    def __init__(self) -> None:
        self._pending: dict[str, _Pending] = {}
        self._last_stream = "plain"
        self._seq = 0
        self.lines_read = 0
        self.first_timestamp = ""
        self.last_timestamp = ""
        self.sources: set[str] = set()

    # -- public -------------------------------------------------------------------------
    def feed(self, raw_line: str) -> list[Event]:
        self.lines_read += 1
        ll = normalize(raw_line, self.lines_read, self._last_stream)
        if ll.prefixed:
            self._last_stream = ll.stream
            self.sources.add(ll.stream.split(":", 1)[0])
            if ll.timestamp:
                self.first_timestamp = self.first_timestamp or ll.timestamp
                self.last_timestamp = ll.timestamp
        return self._process(ll)

    def finish(self) -> list[Event]:
        out = []
        for stream in list(self._pending):
            out.append(self._fail(stream, "log ended before the event's payload was complete"))
        return out

    # -- internals ----------------------------------------------------------------------
    def _process(self, ll: LogLine) -> list[Event]:
        out: list[Event] = []
        text = ll.text
        pend = self._pending.get(ll.stream)

        header = HEADER_RE.search(text)
        if header:
            if pend:
                out.append(self._fail(ll.stream, "next Metica event started before this one's payload was found"))
            self._pending[ll.stream] = _Pending(
                method=header["method"], args=header["args"].strip(), line_no=ll.line_no,
                timestamp=ll.timestamp, header_text=text[header.start():].strip(),
            )
            # Some consoles flatten the message's newline: payload on the header line.
            inline = re.search(r"\b(Properties|Payload|Attributes):\s?", header["args"])
            if inline:
                p = self._pending[ll.stream]
                p.args = header["args"][: inline.start()].strip()
                p.marker = inline.group(1)
                p.buffer = header["args"][inline.end():]
                done = self._try_complete(ll.stream)
                if done:
                    out.append(done)
            return out

        if not pend:
            return out

        if pend.marker is None:
            m = MARKER_RE.match(text)
            if m:
                pend.marker = m["marker"]
                pend.buffer = m["rest"]
                pend.pieces = 1
                done = self._try_complete(ll.stream)
                if done:
                    out.append(done)
            else:
                pend.gap += 1
                if pend.gap > MAX_GAP_LINES:
                    out.append(self._fail(ll.stream, "no Properties/Payload line after the header"))
            return out

        # Accumulating a JSON payload split across entries: join pieces without a separator
        # (Newtonsoft writes JSON on one line, so a break here is a logcat entry split).
        pend.buffer += text
        pend.pieces += 1
        done = self._try_complete(ll.stream)
        if done:
            out.append(done)
        elif pend.pieces > MAX_JSON_PIECES or len(pend.buffer) > MAX_JSON_CHARS:
            out.append(self._fail(ll.stream, "payload JSON never closed"))
        return out

    def _try_complete(self, stream: str) -> Event | None:
        pend = self._pending[stream]
        body = pend.buffer.strip()
        if body == "null" or body.startswith("null"):
            return self._emit(stream, None, None)
        end = _json_end(body)
        if end is None:
            if body and body[0] not in "{[":
                return self._fail(stream, f"payload is not JSON: {body[:80]!r}")
            return None
        try:
            obj = json.loads(body[:end], parse_constant=_reject_constant)
        except _BadConstant as e:
            return self._fail(stream, str(e), raw_json=body[:end])
        except json.JSONDecodeError as e:
            return self._fail(stream, f"invalid JSON: {e}", raw_json=body[:end])
        return self._emit(stream, obj, body[:end])

    def _emit(self, stream: str, obj, raw_json: str | None) -> Event:
        pend = self._pending.pop(stream)
        self._seq += 1
        method = pend.method
        name = CORE_KINDS.get(method, pend.args if method == "LogCustomEvent" else method)
        error = None
        payload = obj
        header: dict = {}

        if method == "LogCustomEvent":
            if not pend.args:
                error = "LogCustomEvent header has no event name"
            if isinstance(obj, dict) and set(obj) == {"properties"}:
                payload = obj["properties"]
            elif obj is not None:
                error = 'custom event JSON is not wrapped as {"properties": {...}}'
        elif method == "LogImpressionEvent":
            header, error = _impression_header(pend.args)
        elif method == "LogPurchaseEvent":
            header, error = _purchase_header(pend.args)

        if payload is not None and not isinstance(payload, dict):
            error = error or f"payload is {type(payload).__name__}, expected an object"
            payload = None

        return Event(
            seq=self._seq, method=method, name=name, payload=payload, header=header,
            raw=pend.header_text + "\n" + f"{pend.marker}: " + (raw_json if raw_json is not None else "null"),
            line_no=pend.line_no, timestamp=pend.timestamp, parse_error=error,
        )

    def _fail(self, stream: str, reason: str, raw_json: str | None = None) -> Event:
        pend = self._pending.pop(stream)
        self._seq += 1
        name = CORE_KINDS.get(pend.method, pend.args if pend.method == "LogCustomEvent" else pend.method)
        raw = pend.header_text
        if pend.marker:
            raw += f"\n{pend.marker}: {raw_json if raw_json is not None else pend.buffer[:2000]}"
        return Event(
            seq=self._seq, method=pend.method, name=name or "?", payload=None, raw=raw,
            line_no=pend.line_no, timestamp=pend.timestamp, parse_error=reason,
        )


def _num(text: str):
    t = text.strip()
    # Device locale may print a decimal comma (C# double.ToString()).
    if "," in t and "." not in t:
        t = t.replace(",", ".")
    try:
        return float(t)
    except ValueError:
        return None


def _impression_header(args: str) -> tuple[dict, str | None]:
    # "<value>, <type>, <mediator>, <source>" — value may itself contain a decimal comma.
    parts = args.rsplit(", ", 3)
    if len(parts) != 4:
        return {}, f"impression header has {len(parts)} parts, expected value, type, mediator, source: {args!r}"
    value = _num(parts[0])
    header = {"value": value if value is not None else parts[0], "type": parts[1], "mediator": parts[2], "source": parts[3]}
    return header, None if value is not None else f"impression value {parts[0]!r} is not a number"


def _purchase_header(args: str) -> tuple[dict, str | None]:
    m = PURCHASE_ARGS.match(args)
    if not m:
        return {}, f"purchase header doesn't match productId, currency, amount, status: {args!r}"
    amount = _num(m["amount"])
    header = {"productId": m["productId"], "currency": m["currency"], "amount": amount, "status": m["status"]}
    return header, None if amount is not None else f"purchase amount {m['amount']!r} is not a number"


def extract_events(lines: Iterable[str]) -> Iterator[Event]:
    ex = EventExtractor()
    for line in lines:
        yield from ex.feed(line)
    yield from ex.finish()
