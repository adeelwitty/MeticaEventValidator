"""Load the event-schema sheet (.xlsx file or Google Sheet URL) and layer the rules file on it.

Sheet layout (tab "Metica SDK"), one header row then:

    category | metica event name | parameter | value | other value(s) | comments

- A row with an event name and no parameter starts that event's block.
- A row with a parameter adds it to the event named in that row (resolved through
  aliases, then case-insensitively, then to the block it sits in).
- adid / appToken / abTest / abGroup / abTestStartDate rows are the base fields every
  event carries; they're collected once, not per event.
- value / other value(s) are examples. Types are inferred from them: numbers formatted
  as a percentage or with a fraction are float, other numbers int, text is string; a
  property whose examples are only yes/no gets a strict yes/no list.
"""

from __future__ import annotations

import datetime as _dt
import re
import shutil
import ssl
import subprocess
import tomllib
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path
from typing import Any

import openpyxl

DEFAULT_PROFILE = "generic"
GOOGLE_SHEET_RE = re.compile(r"docs\.google\.com/spreadsheets/d/([\w-]+)")


# ---------------------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------------------

@dataclass
class PropSpec:
    name: str
    type: str | None = None          # int | float | string | bool | None (unknown)
    sheet_type: str | None = None    # what the sheet's examples suggest
    required: bool = True
    required_when: dict[str, Any] | None = None
    allowed: list[Any] | None = None  # strict
    examples: list[Any] = field(default_factory=list)
    allow_empty: bool = False
    min: float | None = None
    max: float | None = None
    not_logged: bool = False         # sent to Metica but not visible in the log line
    in_sheet: bool = True
    sheet_name: str | None = None    # spelling on the sheet, when the rules renamed it
    sheet_row: int | None = None
    description: str = ""
    rule_source: str = ""            # which rules shaped it, for the Schema tab


@dataclass
class EventSpec:
    name: str
    category: str = "custom"         # custom | core
    description: str = ""
    props: dict[str, PropSpec] = field(default_factory=dict)
    sheet_names: list[str] = field(default_factory=list)
    sheet_row: int | None = None


@dataclass
class DriftItem:
    kind: str
    event: str
    prop: str | None
    sheet: str
    tool: str
    note: str = ""


@dataclass
class Schema:
    events: dict[str, EventSpec]
    base_fields: list[str]
    base_required: list[str]
    base_all_or_none: list[str]
    base_examples: dict[str, list[str]]
    drift: list[DriftItem]
    flows: dict[str, Any]
    source: str
    rules_path: str

    def get(self, name: str) -> EventSpec | None:
        return self.events.get(name)


@dataclass
class SheetRow:
    row: int
    category: str
    event: str
    param: str | None
    cells: list[tuple[Any, str]]     # (value, number_format) for value / other value(s)
    comment: str


# ---------------------------------------------------------------------------------------
# Fetching
# ---------------------------------------------------------------------------------------

def is_url(src: str) -> bool:
    return src.startswith(("http://", "https://"))


def export_url(url: str) -> str:
    """Turn any Google Sheets link into its xlsx export link."""
    m = GOOGLE_SHEET_RE.search(url)
    if m:
        return f"https://docs.google.com/spreadsheets/d/{m.group(1)}/export?format=xlsx"
    return url


def fetch_schema(src: str, dest: Path) -> Path:
    """Return a local .xlsx path for src, downloading it to dest when src is a URL."""
    if not is_url(src):
        p = Path(src).expanduser()
        if not p.is_file():
            raise SchemaError(f"schema file not found: {p}")
        return p
    url = export_url(src)
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        with urllib.request.urlopen(url, timeout=60) as r, open(dest, "wb") as f:
            shutil.copyfileobj(r, f)
    except (urllib.error.URLError, ssl.SSLError, TimeoutError) as e:
        # python.org builds on macOS often lack CA certs; curl uses the system store.
        if shutil.which("curl") is None:
            raise SchemaError(f"couldn't download the schema ({e})") from e
        res = subprocess.run(["curl", "-sSfL", "--max-time", "60", "-o", str(dest), url],
                             capture_output=True, text=True)
        if res.returncode != 0:
            raise SchemaError(f"couldn't download the schema: {res.stderr.strip() or e}") from e
    if dest.read_bytes()[:2] != b"PK":
        raise SchemaError(
            "the schema URL didn't return an .xlsx file. Is the sheet shared as "
            "'anyone with the link can view'? Or pass a downloaded .xlsx with --schema."
        )
    return dest


class SchemaError(Exception):
    pass


# ---------------------------------------------------------------------------------------
# Reading the sheet
# ---------------------------------------------------------------------------------------

def read_sheet(path: Path, sheet_name: str | None = None) -> list[SheetRow]:
    wb = openpyxl.load_workbook(path, data_only=True)
    sheets = [wb[sheet_name]] if sheet_name and sheet_name in wb.sheetnames else wb.worksheets
    for ws in sheets:
        cols = _find_header(ws)
        if cols:
            return _rows(ws, cols)
    raise SchemaError(
        f"no sheet in {path.name} has a 'metica event name' header row "
        f"(sheets: {', '.join(wb.sheetnames)})"
    )


def _find_header(ws) -> dict[str, int] | None:
    for row in ws.iter_rows(min_row=1, max_row=15):
        labels = {}
        for c in row:
            if isinstance(c.value, str):
                labels[c.value.strip().lower()] = c.column - 1
        event_col = next((i for k, i in labels.items() if "event name" in k), None)
        if event_col is None:
            continue
        def col(*prefixes):
            return next((i for k, i in labels.items() if k.startswith(prefixes)), None)
        cols = {
            "header_row": row[0].row,
            "category": event_col - 1 if event_col > 0 else None,
            "event": event_col,
            "param": col("parameter", "param"),
            "value": col("value"),
            "other": col("other"),
            "comment": col("comment"),
        }
        if cols["param"] is None or cols["value"] is None:
            continue
        return cols
    return None


def _rows(ws, cols: dict[str, int]) -> list[SheetRow]:
    out: list[SheetRow] = []
    category = "custom"
    for row in ws.iter_rows(min_row=cols["header_row"] + 1):
        def cell(key):
            i = cols.get(key)
            return row[i] if i is not None and i < len(row) else None

        cat_cell = cell("category")
        if cat_cell is not None and isinstance(cat_cell.value, str):
            low = cat_cell.value.lower()
            if "core" in low:
                category = "core"
            elif "custom" in low:
                category = "custom"

        ev = cell("event")
        name = ev.value.strip() if ev is not None and isinstance(ev.value, str) else ""
        if not name or name.lower().startswith("main events") or " " in name:
            continue
        p = cell("param")
        param = str(p.value).strip() if p is not None and p.value not in (None, "") else None
        cells = []
        for key in ("value", "other"):
            c = cell(key)
            if c is not None and c.value not in (None, ""):
                cells.append((c.value, c.number_format or "General"))
        cm = cell("comment")
        comment = str(cm.value).strip() if cm is not None and cm.value is not None else ""
        out.append(SheetRow(row[0].row, category, name, param, cells, comment))
    return out


# ---------------------------------------------------------------------------------------
# Type inference from example cells
# ---------------------------------------------------------------------------------------

INT_RE = re.compile(r"^-?\d+$")
FLOAT_RE = re.compile(r"^-?\d*\.\d+$")


def cell_tokens(value: Any, number_format: str) -> list[tuple[str, Any]]:
    if value is None:
        return []
    if isinstance(value, bool):
        return [("bool", value)]
    if isinstance(value, (int, float)):
        if "%" in number_format:
            return [("float", float(value))]
        if float(value).is_integer():
            return [("int", int(value))]
        return [("float", float(value))]
    if isinstance(value, (_dt.datetime, _dt.date)):
        return [("string", value.isoformat()[:10])]
    s = str(value).strip()
    parts = re.split(r"\s*[,|]\s*", s) if ("," in s or "|" in s) else [s]
    out = []
    for p in parts:
        if not p:
            continue
        if p.lower() == "null":
            out.append(("null", None))
        elif INT_RE.match(p):
            out.append(("int", int(p)))
        elif FLOAT_RE.match(p):
            out.append(("float", float(p)))
        else:
            out.append(("string", p))
    return out


def infer_type(tokens: list[tuple[str, Any]]) -> str | None:
    kinds = {k for k, _ in tokens if k != "null"}
    if not kinds:
        return None
    if kinds <= {"int"}:
        return "int"
    if kinds <= {"int", "float"}:
        return "float"
    if kinds == {"bool"}:
        return "bool"
    return "string"


# ---------------------------------------------------------------------------------------
# Building the schema
# ---------------------------------------------------------------------------------------

def list_profiles() -> list[dict]:
    """Built-in profiles: [{name, title, description, schema_url}] with the default first."""
    out = []
    for f in sorted(resources.files("metica_validator").joinpath("profiles").iterdir(), key=lambda f: f.name):
        if not f.name.endswith(".toml"):
            continue
        data = tomllib.loads(f.read_text(encoding="utf-8"))
        name = f.name[:-5]
        out.append({"name": name, "title": data.get("title", name), "description": data.get("description", ""),
                    "schema_url": data.get("schema_url", "")})
    out.sort(key=lambda p: (p["name"] != DEFAULT_PROFILE, p["title"].lower()))
    return out


def load_rules(path: str | None = None, profile: str | None = None) -> tuple[dict, str]:
    """Rules from a .toml file, else from a built-in profile (default: generic)."""
    if path:
        p = Path(path).expanduser()
        if not p.is_file():
            raise SchemaError(f"rules file not found: {p}")
        try:
            return tomllib.loads(p.read_text(encoding="utf-8")), str(p)
        except tomllib.TOMLDecodeError as e:
            raise SchemaError(f"rules file {p.name} isn't valid TOML: {e}") from e
    name = profile or DEFAULT_PROFILE
    f = resources.files("metica_validator").joinpath("profiles").joinpath(f"{name}.toml")
    if not f.is_file():
        names = ", ".join(p["name"] for p in list_profiles())
        raise SchemaError(f"unknown profile '{name}' (built-in: {names})")
    data = tomllib.loads(f.read_text(encoding="utf-8"))
    return data, f"profile: {data.get('title', name)}"


def build_schema(rows: list[SheetRow], rules: dict, source: str = "", rules_path: str = "") -> Schema:
    base_cfg = rules.get("base", {})
    base_fields = base_cfg.get("fields", ["adid", "appToken", "abTest", "abGroup", "abTestStartDate"])
    base_set = set(base_fields)
    aliases: dict[str, str] = rules.get("event_aliases", {})
    drift: list[DriftItem] = []
    events: dict[str, EventSpec] = {}
    base_examples: dict[str, list[str]] = {f: [] for f in base_fields}
    used_aliases: set[str] = set()
    current: str | None = None

    def define(name: str, sheet_name: str, row: SheetRow) -> EventSpec:
        ev = events.get(name)
        if ev is None:
            ev = events[name] = EventSpec(name=name, category=row.category, sheet_row=row.row)
        if sheet_name not in ev.sheet_names:
            ev.sheet_names.append(sheet_name)
        return ev

    for r in rows:
        name = r.event
        if name in aliases:
            used_aliases.add(name)
            name = aliases[name]

        if r.param is None:
            ev = define(name, r.event, r)
            if r.comment and not ev.description:
                ev.description = r.comment
            current = name
            continue

        if name not in events:
            ci = next((n for n in events if n.lower() == name.lower()), None)
            if ci:
                drift.append(DriftItem("sheet-structure", ci, r.param, f"row {r.row} names '{r.event}'",
                                       f"treated as '{ci}'", "event name spelled differently on this row"))
                name = ci
            elif current is not None:
                drift.append(DriftItem("sheet-structure", current, r.param, f"row {r.row} names '{r.event}'",
                                       f"treated as part of '{current}'", "parameter row inside another event's block"))
                name = current
            else:
                define(name, r.event, r)
        ev = define(name, r.event, r)
        current = name

        tokens = [t for v, fmt in r.cells for t in cell_tokens(v, fmt)]
        if r.param in base_set:
            for k, v in tokens:
                if k != "null" and str(v) not in base_examples[r.param]:
                    base_examples[r.param].append(str(v))
            continue

        ps = ev.props.get(r.param)
        if ps is None:
            ps = ev.props[r.param] = PropSpec(name=r.param, sheet_row=r.row, description=r.comment)
        for k, v in tokens:
            if k != "null" and v not in ps.examples:
                ps.examples.append(v)
        merged_type = infer_type([(_kind(x), x) for x in ps.examples])
        ps.sheet_type = merged_type
        ps.type = merged_type

    _widen_numeric_types(events, drift)
    # The analytics code passes these to Metica but doesn't print them in the log line.
    for ev_name, props in CORE_NOT_LOGGED.items():
        for prop in props:
            if ev_name in events and prop in events[ev_name].props:
                events[ev_name].props[prop].not_logged = True

    for alias, target in aliases.items():
        if alias in used_aliases:
            drift.append(DriftItem("event-renamed", target, None, alias, target,
                                   "the game sends this name; the sheet spells it differently"))

    _apply_rules(events, rules, drift)

    # Flow checks follow one game's event design, so a profile has to turn them on.
    flows = {"minigame_visit": False, "quest": False, "level_progress": False, "balance": False,
             "balance_assets": ["Gem", "Ticket"]}
    flows.update(rules.get("flows", {}))

    return Schema(
        events=events,
        base_fields=base_fields,
        base_required=base_cfg.get("required", ["adid", "appToken"]),
        base_all_or_none=base_cfg.get("all_or_none", []),
        base_examples=base_examples,
        drift=drift,
        flows=flows,
        source=source,
        rules_path=rules_path,
    )


CORE_NOT_LOGGED = {"impression": ["placement"], "purchase": ["errorCode", "referenceId"]}


def _widen_numeric_types(events: dict[str, EventSpec], drift: list[DriftItem]) -> None:
    """A property inferred float on one event and int on another is float everywhere.

    The sheet often formats a value properly on one event (0.1 as a %) and loosely on the
    copies (1 | 2,3,4); the same property name means the same thing across events.
    """
    floats = {p.name for ev in events.values() for p in ev.props.values() if p.sheet_type == "float"}
    for ev in events.values():
        for p in ev.props.values():
            if p.name in floats and p.sheet_type == "int":
                drift.append(DriftItem("type", ev.name, p.name, f"int (examples: {_fmt(p.examples)})", "float",
                                       "float on other events of the sheet, so float here too"))
                p.sheet_type = p.type = "float"


def _kind(v: Any) -> str:
    if isinstance(v, bool):
        return "bool"
    if isinstance(v, int):
        return "int"
    if isinstance(v, float):
        return "float"
    return "string"


RULE_KEYS = {"type", "allowed", "min", "max", "optional", "required_when", "allow_empty"}


def _apply_rules(events: dict[str, EventSpec], rules: dict, drift: list[DriftItem]) -> None:
    global_props: dict[str, dict] = rules.get("props", {})
    event_rules: dict[str, dict] = rules.get("events", {})
    used_global: set[str] = set()

    for ev_name, er in event_rules.items():
        ev = events.get(ev_name)
        if ev is None:
            drift.append(DriftItem("unused-rule", ev_name, None, "(event not on the sheet)",
                                   "rules file has rules for it", "event missing from the sheet, or renamed"))
            continue
        for sheet_prop, game_prop in er.get("prop_aliases", {}).items():
            ps = ev.props.pop(sheet_prop, None)
            if ps is None:
                continue
            ps.sheet_name = sheet_prop
            ps.name = game_prop
            ev.props[game_prop] = ps
            drift.append(DriftItem("property-renamed", ev_name, game_prop, sheet_prop, game_prop,
                                   "the game sends this name; the sheet spells it differently"))
        for prop in er.get("not_logged", []):
            ps = ev.props.get(prop)
            if ps is not None:
                ps.not_logged = True

    for ev in events.values():
        er = event_rules.get(ev.name, {})
        for pname, ps in ev.props.items():
            layers = []
            if pname in global_props:
                layers.append(("props." + pname, global_props[pname]))
                used_global.add(pname)
            if pname in er.get("props", {}):
                layers.append((f"events.{ev.name}.props.{pname}", er["props"][pname]))
            for src, rule in layers:
                _apply_prop_rule(ev, ps, rule, src, drift)
            if ps.allowed is None and ps.type == "string":
                low = {str(x).lower() for x in ps.examples}
                if low and low <= {"yes", "no"}:
                    ps.allowed = ["yes", "no"]
                    ps.rule_source = (ps.rule_source + "; " if ps.rule_source else "") + "sheet yes/no"

        for pname in er.get("props", {}):
            if pname not in ev.props:
                drift.append(DriftItem("unused-rule", ev.name, pname, "(property not on the sheet)",
                                       "rules file has a rule for it", "property missing from the sheet, or renamed"))

    for pname in global_props:
        if pname not in used_global:
            drift.append(DriftItem("unused-rule", "*", pname, "(no event on the sheet has it)",
                                   "rules file has a rule for it", ""))


def _apply_prop_rule(ev: EventSpec, ps: PropSpec, rule: dict, src: str, drift: list[DriftItem]) -> None:
    unknown = set(rule) - RULE_KEYS
    if unknown:
        raise SchemaError(f"rules [{src}]: unknown key(s) {', '.join(sorted(unknown))}")
    ps.rule_source = (ps.rule_source + "; " if ps.rule_source else "") + src
    if "type" in rule:
        t = rule["type"]
        if t not in ("int", "float", "string", "bool"):
            raise SchemaError(f"rules [{src}]: type must be int, float, string or bool, not {t!r}")
        if ps.sheet_type and ps.sheet_type != t:
            drift.append(DriftItem("type", ev.name, ps.name, f"{ps.sheet_type} (examples: {_fmt(ps.examples)})", t,
                                   "type the game must send; the sheet's examples suggest another"))
        ps.type = t
    if "allowed" in rule:
        allowed = list(rule["allowed"])
        ps.allowed = allowed
        if ps.type is None:
            ps.type = _kind(allowed[0]) if allowed else None
        outside = [x for x in ps.examples if x not in allowed]
        if outside:
            drift.append(DriftItem("allowed-values", ev.name, ps.name, _fmt(ps.examples), _fmt(allowed),
                                   f"sheet examples not allowed: {_fmt(outside)}"))
    if "min" in rule:
        ps.min = rule["min"]
    if "max" in rule:
        ps.max = rule["max"]
    if rule.get("optional"):
        ps.required = False
    if "required_when" in rule:
        ps.required_when = dict(rule["required_when"])
    if "allow_empty" in rule:
        ps.allow_empty = bool(rule["allow_empty"])


def _fmt(values: list[Any]) -> str:
    return " | ".join(str(v) for v in values) if values else "(none)"


def load_schema(schema_src: str | None, rules_path: str | None, workdir: Path,
                profile: str | None = None) -> tuple[Schema, Path]:
    rules, rules_label = load_rules(rules_path, profile)
    src = schema_src or rules.get("schema_url")
    if not src:
        raise SchemaError("no schema given: pass the event-schema .xlsx file or Google Sheet URL")
    local = fetch_schema(src, workdir / "schema.xlsx")
    rows = read_sheet(local, rules.get("schema_sheet"))
    return build_schema(rows, rules, source=src, rules_path=rules_label), local
