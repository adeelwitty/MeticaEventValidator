"""Builders for test logs and a test schema sheet that mirror the real formats."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import openpyxl

BASE = {"adid": "0123456789abcdef0123456789abcdef", "appToken": "apptoken0001"}

STACK = [
    "UnityEngine.Debug:Log (object)",
    "Game.Analytics.Logger:Log (string)",
    "Game.Analytics.MeticaAnalytics:LogCustomEvent (string,Dictionary)",
    "",
]


def custom(name: str, props: dict | None, base: bool = True) -> str:
    """The Debug.Log message the analytics code writes for a custom event."""
    if props is None:
        body = "null"
    else:
        payload = {**BASE, **props} if base else props
        body = json.dumps({"properties": payload}, separators=(",", ":"))
    return f"[Monetization] [Metica] LogCustomEvent: {name}\nProperties: {body}"


def impression(value: str, type_: str, mediator: str, source: str, payload: dict) -> str:
    body = json.dumps({**BASE, **payload}, separators=(",", ":"))
    return f"[Monetization] [Metica] LogImpressionEvent: {value}, {type_}, {mediator}, {source}\nPayload: {body}"


def purchase(product: str, currency: str, amount: str, status: str, payload: dict) -> str:
    body = json.dumps({**BASE, **payload}, separators=(",", ":"))
    return f"[Monetization] [Metica] LogPurchaseEvent: {product}, {currency}, {amount}, {status}\nPayload: {body}"


def session_start() -> str:
    return f"[Monetization] [Metica] LogSessionStartEvent\nPayload: {json.dumps(BASE, separators=(',', ':'))}"


class Logcat:
    """logcat -v threadtime output: every line of a message repeats the prefix."""

    def __init__(self, pid: int = 12345, tid: int = 12399):
        self.lines: list[str] = []
        self.pid, self.tid = pid, tid
        self.t = dt.datetime(2026, 12, 3, 15, 31, 0)

    def _prefix(self, tid=None, level="I", tag="Unity"):
        self.t += dt.timedelta(milliseconds=250)
        ts = self.t.strftime("%m-%d %H:%M:%S.") + f"{self.t.microsecond // 1000:03d}"
        return f"{ts} {self.pid:5d} {tid or self.tid:5d} {level} {tag:<8}: "

    def log(self, message: str, tid=None, stack=True, split_at: int | None = None) -> "Logcat":
        lines = message.split("\n") + (STACK if stack else [])
        for line in lines:
            if split_at and line.startswith(("Properties:", "Payload:")) and len(line) > split_at:
                # logcat splitting one long entry into two
                self.lines.append(self._prefix(tid) + line[:split_at])
                self.lines.append(self._prefix(tid) + line[split_at:])
            else:
                self.lines.append(self._prefix(tid) + line)
        return self

    def other(self, text: str, tag="ActivityManager") -> "Logcat":
        self.lines.append(self._prefix(tag=tag) + text)
        return self

    def text(self) -> str:
        return "\n".join(self.lines) + "\n"


class Syslog:
    """idevicesyslog output: first line prefixed, continuation lines bare."""

    def __init__(self):
        self.lines: list[str] = []

    def log(self, message: str) -> "Syslog":
        first, *rest = message.split("\n")
        self.lines.append(f"Dec  3 15:31:02.123456 iPhone MyGame(UnityFramework)[4321] <Notice>: {first}")
        self.lines.extend(rest + STACK)
        return self

    def other(self, text: str) -> "Syslog":
        self.lines.append(f"Dec  3 15:31:02.200000 iPhone SpringBoard[58] <Notice>: {text}")
        return self

    def text(self) -> str:
        return "\n".join(self.lines) + "\n"


def write_schema(path: Path) -> Path:
    """A small sheet with the real sheet's layout and quirks."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Metica SDK"
    rows = [
        (None, "metica event name", "parameter", "value", "other value(s)", "comments"),
        ("Events", "MAIN EVENTS - count: 6", None, None, None, None),
        ("Custom Events", None, None, None, None, None),
        ("Custom Events", "levelUpdate", None, None, None, "fires every 10%"),
        ("Custom Events", "levelUpdate", "stage", 1, 2, None),
        ("Custom Events", "levelUpdate", "stagePercentage", 0.1, None, "PCT"),
        ("Custom Events", "levelUpdate", "gemBalance", 20, 50, None),
        ("Custom Events", "levelUpdate", "adid", "0123456789abcdef0123456789abcdef", None, "Adjust user ID"),
        ("Custom Events", "levelUpdate", "appToken", "apptoken0001", "apptoken0002", None),
        ("Custom Events", "levelUpdate", "abTest", "ascsc", None, None),
        ("Custom Events", "levelUpdate", "abGroup", "0,1,2", None, None),
        ("Custom Events", "levelUpdate", "abTestStartDate", dt.datetime(2026, 9, 4), None, None),
        ("Custom Events", "levelStarted", None, None, None, "level start"),
        ("Custom Events", "levelStarted", "stage", 1, 2, None),
        ("Custom Events", "levelStarted", "stagePercentage", 0.1, None, "PCT"),
        ("Custom Events", "levelStarted", "status", "start", "restart", None),
        ("Custom Events", "rewardedPopUp", None, None, None, "popup"),
        ("Custom Events", "rewardedpopup", "stage", 1, "2,3", None),
        ("Custom Events", "rewardedPopUpShown", "rewardedType", "cash rewarded", "2x kit , coin", None),
        ("Custom Events", "miniGamesOpened", None, None, None, "open"),
        ("Custom Events", "miniGamesOpened", "stage", 1, "2,3,4", None),
        ("Custom Events", "miniGamesOpened", "stagePercentage", 1, "2,3,4,5,null", None),
        ("Custom Events", "miniGamesOpened", "miniGameType", "plinko", "spin wheel", None),
        ("Custom Events", "miniGamesStarted", None, None, None, None),
        ("Custom Events", "miniGamesStarted", "stage", 1, "2,3,4", None),
        ("Custom Events", "miniGamesStarted", "stagePercentage", 1, "2,3,4,5,null", None),
        ("Custom Events", "miniGamesStarted", "miniGameType", "plinko", "spin wheel", None),
        ("Custom Events", "miniGamesFinished", None, None, None, None),
        ("Custom Events", "miniGamesFinished", "stage", 1, "2,3,4", None),
        ("Custom Events", "miniGamesFinished", "stagePercentage", 1, "2,3,4,5,null", None),
        ("Custom Events", "miniGamesFinished", "miniGameType", "plinko", "spin wheel", None),
        ("Custom Events", "miniGamesFinished", "ticketUsed", "yes", "no", None),
        ("Custom Events", "miniGamesFinished", "ticketBalance", 10, 20, None),
        ("Custom Events", "miniGamesFinished", "winTier", "three of kind", "two of kind", None),
        ("Custom Events", "miniGamesFinished", "isJackpot", "cashx3", None, None),
        ("Custom Events", "miniGamesClosed", None, None, None, None),
        ("Custom Events", "miniGamesClosed", "stage", 1, "2,3,4", None),
        ("Custom Events", "miniGamesClosed", "stagePercentage", 1, "2,3,4,5,null", None),
        ("Custom Events", "miniGamesClosed", "miniGameType", "plinko", "spin wheel", None),
        ("Custom Events", "miniGamesClosed", "ticketCount", 20, 10, None),
        ("Custom Events", "questCompleted", None, None, None, None),
        ("Custom Events", "questCompleted", "stage", 1, "2,3,4", None),
        ("Custom Events", "questCompleted", "playTIme", 20, 30, "in sec"),
        ("Custom Events", "questCompleted", "questName", "spawncoin", None, None),
        ("Custom Events", "earnAsset", None, None, None, None),
        ("Custom Events", "earnAsset", "amount", 2000, None, None),
        ("Custom Events", "earnAsset", "asset", "Gem", "cash", None),
        ("Custom Events", "earnAsset", "source", "fanUpgrade, sliderUpgrade", "rareCoinsUpgrade", None),
        ("Custom Events", "earnAsset", "balance", 1400, None, None),
        ("Custom Events", "spendAsset", None, None, None, None),
        ("Custom Events", "spendAsset", "amount", 2000, None, None),
        ("Custom Events", "spendAsset", "asset", "Coin", "Gem", None),
        ("Custom Events", "spendAsset", "source", "fanUpgrade", "upgrade section", None),
        ("Custom Events", "spendAsset", "balance", 1400, None, None),
        ("Core Events", None, None, None, None, None),
        ("Core Events", "impression", None, None, None, None),
        ("Core Events", "impression", "stage", 1, 2, None),
        ("Core Events", "impression", "rewardedType", "auto click", "2x kit", None),
        ("Core Events", "impression", "value", None, None, "core"),
        ("Core Events", "impression", "type", None, None, None),
        ("Core Events", "impression", "mediator", None, None, None),
        ("Core Events", "impression", "source", None, None, None),
        ("Core Events", "impression", "placement", None, None, None),
        ("Core Events", "sessionStart", None, None, None, "each session"),
    ]
    for r in rows:
        ws.append(list(r))
    for row in ws.iter_rows(min_row=2):
        if row[5].value == "PCT":
            row[3].number_format = "0%"
            row[5].value = "0-to-1 float"
    wb.save(path)
    return path


TEST_RULES = """
[base]
fields = ["adid", "appToken", "abTest", "abGroup", "abTestStartDate"]
required = ["adid", "appToken"]
all_or_none = ["abTest", "abGroup", "abTestStartDate"]

[event_aliases]
miniGamesOpened = "miniGameOpened"
miniGamesStarted = "miniGameStarted"
miniGamesFinished = "miniGameFinished"
miniGamesClosed = "miniGameClosed"

[props.stagePercentage]
type = "float"
min = 0.0
max = 1.0

[props.miniGameType]
allowed = ["Plinko", "SpinWheel", "SlotMachine"]

[props.isJackpot]
allowed = ["yes", "no"]

[events.questCompleted.prop_aliases]
playTIme = "playTime"

[events.earnAsset.props.asset]
allowed = ["Gem", "Ticket"]

[events.spendAsset.props.asset]
allowed = ["Coin", "Gem", "Ticket"]

[events.impression]
not_logged = ["placement"]

[events.impression.props.value]
type = "float"

[events.impression.props.type]
type = "string"

[events.impression.props.mediator]
type = "string"

[events.impression.props.source]
type = "string"

[events.impression.props.rewardedType]
required_when = { type = "Rewarded" }

[flows]
minigame_visit = true
quest = true
level_progress = true
balance = true
"""
