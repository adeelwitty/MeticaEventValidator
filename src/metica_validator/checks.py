"""Per-event checks: required properties, nulls, types, allowed values, unknowns."""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Any

from .model import ERROR, INFO, STATE_UPDATE_EVENTS, WARNING, Event, Issue
from .schema import PropSpec, Schema


def json_type(v: Any) -> str:
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "bool"
    if isinstance(v, int):
        return "int"
    if isinstance(v, float):
        return "float"
    if isinstance(v, str):
        return "string"
    if isinstance(v, list):
        return "array"
    return "object"


def show(v: Any) -> str:
    if isinstance(v, str):
        return f'"{v}"'
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "true" if v else "false"
    return repr(v)


@dataclass
class CheckState:
    """What's been seen so far in the capture; shared across events."""
    first_type: dict[tuple[str, str], tuple[str, int]] = field(default_factory=dict)   # (event, prop) -> (type, seq)
    reported_lock: set[tuple[str, str, str]] = field(default_factory=set)
    reported_example: set[tuple[str, str, str]] = field(default_factory=set)
    counts: Counter = field(default_factory=Counter)                                    # event name -> count
    unknown_events: Counter = field(default_factory=Counter)
    unknown_props: dict[tuple[str, str], dict] = field(default_factory=dict)            # (event, prop) -> info
    issues_by_seq: dict[int, list[Issue]] = field(default_factory=lambda: defaultdict(list))


def check_event(ev: Event, schema: Schema, st: CheckState) -> list[Issue]:
    issues: list[Issue] = []

    def add(sev, check, msg, prop=None, value=None):
        issues.append(Issue(sev, check, ev.name, msg, prop, value, ev.seq, ev.line_no))

    st.counts[ev.name] += 1

    if ev.parse_error:
        add(ERROR, "parse", f"couldn't read the event from the log: {ev.parse_error}")
        st.issues_by_seq[ev.seq].extend(issues)
        return issues

    spec = schema.get(ev.name)
    if spec is None:
        if ev.name in STATE_UPDATE_EVENTS:
            add(INFO, "not-in-schema", f"{ev.method} isn't on the schema sheet; only base fields checked")
        else:
            st.unknown_events[ev.name] += 1
            add(ERROR, "unknown-event", f"event '{ev.name}' isn't on the schema sheet")
    if ev.is_custom and ev.payload is None:
        add(ERROR, "null", "properties are null")
        st.issues_by_seq[ev.seq].extend(issues)
        return issues

    fields = ev.fields()

    # Base fields
    for f in schema.base_required:
        if f not in fields:
            add(ERROR, "required", f"base field '{f}' missing", f)
        elif fields[f] is None:
            add(ERROR, "null", f"base field '{f}' is null (Metica iOS drops events with nulls)", f)
        elif fields[f] == "":
            add(ERROR, "empty", f"base field '{f}' is empty", f, "")
    present = [f for f in schema.base_all_or_none if f in fields]
    if present and len(present) != len(schema.base_all_or_none):
        missing = [f for f in schema.base_all_or_none if f not in fields]
        add(WARNING, "required", f"A/B fields partly sent: has {', '.join(present)}, missing {', '.join(missing)}")
    for f in schema.base_fields:
        if f in fields:
            v = fields[f]
            if v is None:
                if f not in schema.base_required:
                    add(ERROR, "null", f"'{f}' is null (Metica iOS drops events with nulls)", f)
                continue
            if not isinstance(v, str):
                add(ERROR, "type", f"'{f}' should be string, got {json_type(v)} ({show(v)})", f, v)
            _type_lock(ev, f, v, st, add)
            ex = schema.base_examples.get(f)
            if f == "appToken" and ex and isinstance(v, str) and v not in ex:
                _once(st, ev.name, f, v, add, INFO, "example",
                      f"appToken {show(v)} isn't one of the sheet's tokens ({', '.join(ex)})")

    if spec is None:
        return _done(ev, st, issues)

    # Schema properties
    for pname, ps in spec.props.items():
        if ps.not_logged:
            continue
        if pname not in fields:
            if _is_required(ps, fields):
                add(ERROR, "required", f"required property '{pname}' missing", pname)
            continue
        _check_value(ev, ps, fields[pname], st, add)

    # Unknown properties
    base = set(schema.base_fields)
    for pname, v in fields.items():
        if pname in spec.props or pname in base:
            continue
        key = (ev.name, pname)
        info = st.unknown_props.setdefault(key, {"count": 0, "example": v, "types": Counter()})
        info["count"] += 1
        info["types"][json_type(v)] += 1
        add(WARNING, "unknown-property", f"property '{pname}' isn't on the schema sheet for {ev.name}", pname, v)
        if v is None:
            add(ERROR, "null", f"'{pname}' is null (Metica iOS drops events with nulls)", pname)
        else:
            _type_lock(ev, pname, v, st, add)

    return _done(ev, st, issues)


def _done(ev: Event, st: CheckState, issues: list[Issue]) -> list[Issue]:
    st.issues_by_seq[ev.seq].extend(issues)
    return issues


def _is_required(ps: PropSpec, fields: dict) -> bool:
    if not ps.required:
        return False
    if ps.required_when:
        return all(fields.get(k) == v for k, v in ps.required_when.items())
    return True


def _check_value(ev: Event, ps: PropSpec, v: Any, st: CheckState, add) -> None:
    name = ps.name
    if v is None:
        add(ERROR, "null", f"'{name}' is null (Metica iOS drops events with nulls)", name)
        return
    jt = json_type(v)
    if ps.type and jt != ps.type:
        hint = ""
        if ps.type in ("int", "float") and jt == "string":
            hint = " (number sent as text)"
        elif {ps.type, jt} == {"int", "float"}:
            hint = " (Metica locks a property's type on its first send)"
        add(ERROR, "type", f"'{name}' should be {ps.type}, got {jt} ({show(v)}){hint}", name, v)
    _type_lock(ev, name, v, st, add)

    if isinstance(v, str):
        if v == "":
            if not ps.allow_empty:
                add(WARNING, "empty", f"'{name}' is an empty string", name, v)
            return
        if ps.allowed is not None:
            if v not in ps.allowed:
                near = next((a for a in ps.allowed if isinstance(a, str) and a.lower() == v.lower()), None)
                extra = f" (case differs from {show(near)})" if near else ""
                add(ERROR, "allowed-values", f"'{name}' = {show(v)} isn't allowed; expected {' | '.join(map(str, ps.allowed))}{extra}", name, v)
        elif ps.examples and v not in ps.examples:
            _once(st, ev.name, name, v, add, INFO, "example",
                  f"'{name}' = {show(v)} isn't among the sheet's examples ({' | '.join(map(str, ps.examples))})")
    elif isinstance(v, (int, float)) and not isinstance(v, bool):
        if ps.allowed is not None and v not in ps.allowed:
            add(ERROR, "allowed-values", f"'{name}' = {show(v)} isn't allowed; expected {' | '.join(map(str, ps.allowed))}", name, v)
        if ps.min is not None and v < ps.min:
            add(WARNING, "range", f"'{name}' = {show(v)} is below {ps.min}", name, v)
        if ps.max is not None and v > ps.max:
            add(WARNING, "range", f"'{name}' = {show(v)} is above {ps.max}", name, v)


def _type_lock(ev: Event, prop: str, v: Any, st: CheckState, add) -> None:
    jt = json_type(v)
    key = (ev.name, prop)
    first = st.first_type.get(key)
    if first is None:
        st.first_type[key] = (jt, ev.seq)
        return
    if first[0] != jt and (ev.name, prop, jt) not in st.reported_lock:
        st.reported_lock.add((ev.name, prop, jt))
        add(ERROR, "type-lock",
            f"'{prop}' was first sent as {first[0]} (event #{first[1]}), now {jt} ({show(v)}); "
            f"Metica locks the type on first send", prop, v)


def _once(st: CheckState, event: str, prop: str, v: Any, add, sev: str, check: str, msg: str) -> None:
    key = (event, prop, str(v))
    if key in st.reported_example:
        return
    st.reported_example.add(key)
    add(sev, check, msg + " (reported once per value)", prop, v)
