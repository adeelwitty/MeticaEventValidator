"""Shared data types: captured events and the issues found in them."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

ERROR = "error"
WARNING = "warning"
INFO = "info"
SEVERITY_ORDER = {ERROR: 0, WARNING: 1, INFO: 2}

# Log method -> event name used for schema lookup. Custom events use their own name.
CORE_KINDS = {
    "LogImpressionEvent": "impression",
    "LogPurchaseEvent": "purchase",
    "LogSessionStartEvent": "sessionStart",
    "LogInstallEvent": "install",
    "LogFullStateUpdateEvent": "fullStateUpdate",
    "LogPartialStateUpdateEvent": "partialStateUpdate",
}
STATE_UPDATE_EVENTS = {"fullStateUpdate", "partialStateUpdate"}


@dataclass
class Event:
    seq: int
    method: str                      # LogCustomEvent, LogImpressionEvent, ...
    name: str                        # event name (custom) or core kind (impression, purchase, ...)
    payload: dict[str, Any] | None   # JSON properties / payload / attributes
    header: dict[str, Any] = field(default_factory=dict)  # args printed on the header line
    raw: str = ""                    # header + payload text as logged
    line_no: int = 0                 # line in the capture where the header was found
    timestamp: str = ""
    parse_error: str | None = None

    @property
    def is_custom(self) -> bool:
        return self.method == "LogCustomEvent"

    def fields(self) -> dict[str, Any]:
        """Payload plus header args (core events), i.e. everything that can be validated."""
        merged = dict(self.payload or {})
        for k, v in self.header.items():
            merged.setdefault(k, v)
        return merged


@dataclass
class Issue:
    severity: str
    check: str                 # required, null, type, type-lock, enum, empty, range, unknown-event, ...
    event: str
    message: str
    prop: str | None = None
    value: Any = None
    seq: int | None = None     # Event.seq the issue was found in
    line_no: int | None = None


@dataclass
class FlowResult:
    flow: str                  # minigame-visit, quest, level-progress, balance
    subject: str               # e.g. "Plinko visit #2", "quest spawnCoin", "Gem"
    result: str                # PASS, FAIL, WARN, OPEN
    details: str
    seqs: list[int] = field(default_factory=list)
