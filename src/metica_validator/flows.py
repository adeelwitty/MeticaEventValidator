"""Checks across events: mini game visits, quests, level progress, running balances.

The capture can start mid-session, so a missing predecessor (a quest completed whose
start wasn't captured) is a warning, while contradictions inside what was captured
(ticketCount not matching the rounds played) are errors.

Event design these follow (the idle game example profile):
- A visit is miniGameOpened .. miniGameClosed for one game; only one is open at a time.
- Each ticket spent sends miniGameStarted then spendAsset(Ticket, 1, source=<lowerCamel type>).
- Each paid round sends miniGameFinished(ticketUsed "yes"); a visit with no paid round
  sends one miniGameFinished(ticketUsed "no") just before miniGameClosed.
- miniGameClosed.ticketCount = tickets spent in the visit.
- earnAsset / spendAsset are sent after the balance changes, so balance includes amount.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .model import ERROR, INFO, WARNING, Event, FlowResult, Issue


def lower_camel(s: str) -> str:
    return s[:1].lower() + s[1:] if s else s


@dataclass
class _Visit:
    game: str
    number: int
    opened: Event
    started: list[Event] = field(default_factory=list)
    finished_yes: list[Event] = field(default_factory=list)
    finished_no: list[Event] = field(default_factory=list)
    ticket_spends: list[Event] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def seqs(self) -> list[int]:
        evs = [self.opened, *self.started, *self.finished_yes, *self.finished_no, *self.ticket_spends]
        return sorted(e.seq for e in evs)


def run_flows(events: list[Event], flows_cfg: dict) -> tuple[list[FlowResult], list[Issue]]:
    ok = [e for e in events if not e.parse_error and e.payload is not None]
    results: list[FlowResult] = []
    issues: list[Issue] = []
    if flows_cfg.get("minigame_visit", True):
        _minigames(ok, results, issues)
    if flows_cfg.get("quest", True):
        _quests(ok, results, issues)
    if flows_cfg.get("level_progress", True):
        _levels(ok, results, issues)
    if flows_cfg.get("balance", True):
        _balances(ok, flows_cfg.get("balance_assets", ["Gem", "Ticket"]), results, issues)
    return results, issues


def _issue(issues, sev, check, ev: Event, msg, prop=None, value=None):
    issues.append(Issue(sev, check, ev.name, msg, prop, value, ev.seq, ev.line_no))


# ---------------------------------------------------------------------------------------

def _minigames(events: list[Event], results: list[FlowResult], issues: list[Issue]) -> None:
    visit: _Visit | None = None
    numbers: dict[str, int] = {}

    def close(v: _Visit, closed: Event | None):
        if closed is None:
            results.append(FlowResult("minigame-visit", f"{v.game} visit #{v.number}", "OPEN",
                                      f"no miniGameClosed captured; {len(v.started)} round(s) started", v.seqs()))
            return
        p = closed.payload
        tc = p.get("ticketCount")
        n = len(v.started)
        if isinstance(tc, int) and tc != n:
            msg = f"miniGameClosed.ticketCount = {tc}, but {n} miniGameStarted (tickets spent) in this visit"
            v.problems.append(msg)
            _issue(issues, ERROR, "flow:minigame", closed, msg, "ticketCount", tc)
        if len(v.finished_yes) != n:
            msg = f"{len(v.finished_yes)} miniGameFinished with ticketUsed=yes for {n} miniGameStarted"
            v.warnings.append(msg)
            _issue(issues, WARNING, "flow:minigame", closed, msg)
        if n == 0 and len(v.finished_no) != 1:
            msg = f"visit with no paid round should send one miniGameFinished(ticketUsed=no) before closing, got {len(v.finished_no)}"
            v.problems.append(msg)
            _issue(issues, ERROR, "flow:minigame", closed, msg)
        if n > 0 and v.finished_no:
            msg = f"miniGameFinished(ticketUsed=no) sent in a visit that had {n} paid round(s)"
            v.problems.append(msg)
            _issue(issues, ERROR, "flow:minigame", v.finished_no[0], msg)
        missing_spend = n - len(v.ticket_spends)
        if missing_spend > 0:
            msg = f"{missing_spend} miniGameStarted without a matching spendAsset(Ticket, source={lower_camel(v.game)})"
            v.warnings.append(msg)
            _issue(issues, WARNING, "flow:minigame", closed, msg)
        seqs = v.seqs() + [closed.seq]
        summary = (f"opened #{v.opened.seq} → {n} started, {len(v.finished_yes)} finished(yes), "
                   f"{len(v.finished_no)} finished(no) → closed #{closed.seq} ticketCount={tc}")
        if v.problems:
            results.append(FlowResult("minigame-visit", f"{v.game} visit #{v.number}", "FAIL",
                                      summary + "\n" + "\n".join(v.problems + v.warnings), seqs))
        elif v.warnings:
            results.append(FlowResult("minigame-visit", f"{v.game} visit #{v.number}", "WARN",
                                      summary + "\n" + "\n".join(v.warnings), seqs))
        else:
            results.append(FlowResult("minigame-visit", f"{v.game} visit #{v.number}", "PASS", summary, seqs))

    for ev in events:
        p = ev.payload
        game = p.get("miniGameType")
        if ev.name == "miniGameOpened":
            if visit is not None:
                msg = f"miniGameOpened({game}) while the {visit.game} visit is still open (no miniGameClosed)"
                visit.problems.append(msg)
                _issue(issues, ERROR, "flow:minigame", ev, msg)
                close(visit, None)
            numbers[game] = numbers.get(game, 0) + 1
            visit = _Visit(game=game, number=numbers[game], opened=ev)
        elif ev.name in ("miniGameStarted", "miniGameFinished", "miniGameClosed"):
            if visit is None or visit.game != game:
                where = "no visit open" if visit is None else f"the open visit is {visit.game}"
                _issue(issues, ERROR if ev.name != "miniGameClosed" or visit is not None else WARNING,
                       "flow:minigame", ev, f"{ev.name}({game}) but {where}")
                continue
            if ev.name == "miniGameStarted":
                visit.started.append(ev)
            elif ev.name == "miniGameFinished":
                if p.get("ticketUsed") == "yes":
                    visit.finished_yes.append(ev)
                    if len(visit.finished_yes) > len(visit.started):
                        msg = "miniGameFinished(ticketUsed=yes) without a preceding miniGameStarted"
                        visit.problems.append(msg)
                        _issue(issues, ERROR, "flow:minigame", ev, msg)
                else:
                    visit.finished_no.append(ev)
            else:
                close(visit, ev)
                visit = None
        elif ev.name == "spendAsset" and visit is not None and p.get("asset") == "Ticket":
            if p.get("source") == lower_camel(visit.game):
                visit.ticket_spends.append(ev)
    if visit is not None:
        close(visit, None)


# ---------------------------------------------------------------------------------------

def _quests(events: list[Event], results: list[FlowResult], issues: list[Issue]) -> None:
    state: dict[str, dict] = {}
    for i, ev in enumerate(events):
        if ev.name not in ("questStarted", "questCompleted", "questClaimed"):
            continue
        q = ev.payload.get("questName")
        s = state.get(q)
        if ev.name == "questStarted":
            stage = ev.payload.get("stage")
            if s is not None:
                if s.get("stage") is not None and stage != s.get("stage"):
                    msg = (f"questStarted({q}) on stage {stage}; the one started on stage {s['stage']} "
                           f"was never claimed (quests restart with a new stage)")
                    _issue(issues, INFO, "flow:quest", ev, msg)
                    results.append(FlowResult("quest", f"quest {q}", "OPEN",
                                              f"started on stage {s['stage']}, replaced on stage {stage}", s["seqs"]))
                else:
                    _issue(issues, WARNING, "flow:quest", ev,
                           f"questStarted({q}) again on the same stage before the previous one was claimed")
                    results.append(FlowResult("quest", f"quest {q}", "WARN", "started again before being claimed",
                                              s["seqs"] + [ev.seq]))
            state[q] = {"step": "started", "seqs": [ev.seq], "notes": [], "stage": stage}
        elif ev.name == "questCompleted":
            if s is None:
                s = state[q] = {"step": None, "seqs": [], "notes": []}
                s["notes"].append("start not captured (or quest restored after relaunch, which doesn't re-send questStarted)")
                _issue(issues, WARNING, "flow:quest", ev, f"questCompleted({q}) without a questStarted in this capture")
            elif s["step"] != "started":
                s["notes"].append(f"completed twice")
                _issue(issues, ERROR, "flow:quest", ev, f"questCompleted({q}) twice without a claim in between")
            s["step"] = "completed"
            s["seqs"].append(ev.seq)
        else:
            if s is None or s["step"] != "completed":
                note = "no questCompleted captured before the claim"
                _issue(issues, WARNING, "flow:quest", ev, f"questClaimed({q}): {note}")
                s = s or {"step": None, "seqs": [], "notes": []}
                s["notes"].append(note)
            s["seqs"].append(ev.seq)
            # The reward is paid before questClaimed, then earnAsset(source quest) follows
            # for gem / ticket rewards.
            kind = ev.payload.get("earnAssetType")
            amount = ev.payload.get("earnAssetAmount")
            if kind in ("gem", "ticket") and isinstance(amount, int) and amount > 0:
                follow = next((e for e in events[i + 1:i + 6] if e.name == "earnAsset"
                               and e.payload.get("source") == "quest"), None)
                if follow is None:
                    note = f"no earnAsset(source=quest) after claiming {amount} {kind}"
                    s["notes"].append(note)
                    _issue(issues, WARNING, "flow:quest", ev, note)
                else:
                    s["seqs"].append(follow.seq)
                    fa, fam = follow.payload.get("asset"), follow.payload.get("amount")
                    if str(fa).lower() != kind or fam != amount:
                        note = f"earnAsset after claim is {fam} {fa}, claim says {amount} {kind}"
                        s["notes"].append(note)
                        _issue(issues, ERROR, "flow:quest", follow, note)
            result = "PASS" if not s["notes"] else "WARN"
            results.append(FlowResult("quest", f"quest {q}", result,
                                      "started → completed → claimed" if not s["notes"] else "\n".join(s["notes"]),
                                      sorted(s["seqs"])))
            state.pop(q, None)
    for q, s in state.items():
        results.append(FlowResult("quest", f"quest {q}", "OPEN", f"last step captured: {s['step']}", s["seqs"]))


# ---------------------------------------------------------------------------------------

def _levels(events: list[Event], results: list[FlowResult], issues: list[Issue]) -> None:
    current_stage = None
    last_pct: dict[int, tuple[float, int]] = {}
    per_stage: dict[int, dict] = {}
    for ev in events:
        p = ev.payload
        if ev.name == "levelStarted":
            current_stage = p.get("stage")
            per_stage.setdefault(current_stage, {"seqs": [], "problems": [], "updates": 0})["seqs"].append(ev.seq)
        elif ev.name == "levelUpdate":
            stage, pct = p.get("stage"), p.get("stagePercentage")
            info = per_stage.setdefault(stage, {"seqs": [], "problems": [], "updates": 0})
            info["seqs"].append(ev.seq)
            info["updates"] += 1
            if current_stage is not None and stage != current_stage:
                msg = f"levelUpdate for stage {stage} but the last levelStarted was stage {current_stage}"
                info["problems"].append(msg)
                _issue(issues, WARNING, "flow:level", ev, msg, "stage", stage)
            if isinstance(pct, (int, float)):
                prev = last_pct.get(stage)
                if prev is not None and pct < prev[0]:
                    msg = f"stagePercentage went backwards: {prev[0]} (#{prev[1]}) → {pct}"
                    info["problems"].append(msg)
                    _issue(issues, ERROR, "flow:level", ev, msg, "stagePercentage", pct)
                last_pct[stage] = (pct, ev.seq)
    for stage, info in per_stage.items():
        top = last_pct.get(stage, (None,))[0]
        detail = (f"{info['updates']} levelUpdate(s), last stagePercentage {top}" if info["updates"]
                  else "levelStarted only; no levelUpdate captured for this stage")
        results.append(FlowResult("level-progress", f"stage {stage}", "FAIL" if info["problems"] else "PASS",
                                  detail + ("\n" + "\n".join(info["problems"]) if info["problems"] else ""),
                                  info["seqs"]))


# ---------------------------------------------------------------------------------------

def _balances(events: list[Event], assets: list[str], results: list[FlowResult], issues: list[Issue]) -> None:
    # Checkpoints: other events that carry a balance of an asset.
    checkpoints = {("levelUpdate", "gemBalance"): "Gem", ("miniGameFinished", "ticketBalance"): "Ticket"}
    last: dict[str, tuple[int, int]] = {}
    stats = {a: {"steps": 0, "mismatches": 0, "negative": 0, "seqs": []} for a in assets}

    for idx, ev in enumerate(events):
        p = ev.payload
        if ev.name in ("earnAsset", "spendAsset"):
            asset, amount, bal = p.get("asset"), p.get("amount"), p.get("balance")
            if asset not in stats or not isinstance(amount, (int, float)) or not isinstance(bal, (int, float)):
                continue
            st = stats[asset]
            st["seqs"].append(ev.seq)
            if bal < 0:
                st["negative"] += 1
                _issue(issues, ERROR, "flow:balance", ev, f"{asset} balance is negative ({bal})", "balance", bal)
            prev = last.get(asset)
            if prev is not None:
                st["steps"] += 1
                expected = prev[0] + amount if ev.name == "earnAsset" else prev[0] - amount
                if bal != expected:
                    st["mismatches"] += 1
                    _issue(issues, WARNING, "flow:balance", ev,
                           f"{asset} balance {bal}, expected {expected} ({prev[0]} at #{prev[1]} "
                           f"{'+' if ev.name == 'earnAsset' else '-'} {amount}); an earn/spend may be missing or misreported",
                           "balance", bal)
            last[asset] = (bal, ev.seq)
            continue
        for (name, prop), asset in checkpoints.items():
            if ev.name == name and asset in stats and isinstance(p.get(prop), (int, float)):
                bal = p[prop]
                prev = last.get(asset)
                if prev is None:
                    continue
                st = stats[asset]
                st["steps"] += 1
                st["seqs"].append(ev.seq)
                ok = {prev[0]}
                if name == "miniGameFinished":
                    # The round's winnings are credited before miniGameFinished is sent, and the
                    # earnAsset that reports them comes right after it.
                    won = next((e for e in events[idx + 1:idx + 4] if e.name == "earnAsset"
                                and e.payload.get("asset") == asset
                                and e.payload.get("source") == lower_camel(str(p.get("miniGameType")))), None)
                    if won and isinstance(won.payload.get("amount"), (int, float)):
                        ok.add(prev[0] + won.payload["amount"])
                if bal not in ok:
                    st["mismatches"] += 1
                    _issue(issues, WARNING, "flow:balance", ev,
                           f"{name}.{prop} = {bal}, but the last earn/spend left {asset} at {prev[0]} (#{prev[1]})",
                           prop, bal)

    for asset, st in stats.items():
        if not st["seqs"]:
            continue
        bad = st["mismatches"] + st["negative"]
        results.append(FlowResult(
            "balance", asset, "PASS" if bad == 0 else ("FAIL" if st["negative"] else "WARN"),
            f"{st['steps']} consecutive balance step(s) checked, {st['mismatches']} mismatch(es), {st['negative']} negative",
            st["seqs"],
        ))
