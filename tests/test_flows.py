from metica_validator.flows import run_flows
from metica_validator.model import Event

CFG = {"minigame_visit": True, "quest": True, "level_progress": True, "balance": True,
       "balance_assets": ["Gem", "Ticket"]}


class Seq:
    def __init__(self):
        self.events = []

    def add(self, name, **p):
        self.events.append(Event(seq=len(self.events) + 1, method="LogCustomEvent", name=name, payload=p))
        return self

    def run(self):
        return run_flows(self.events, CFG)


def mg(s: Seq, name, game="Plinko", **p):
    return s.add(name, miniGameType=game, stage=1, stagePercentage=0.1, **p)


def paid_round(s: Seq, game="Plinko", balance=5):
    mg(s, "miniGameStarted", game)
    s.add("spendAsset", asset="Ticket", amount=1, source=game[0].lower() + game[1:], balance=balance)
    mg(s, "miniGameFinished", game, ticketUsed="yes", ticketBalance=balance)


def by_flow(results, flow):
    return [r for r in results if r.flow == flow]


def test_good_visit():
    s = Seq()
    mg(s, "miniGameOpened")
    paid_round(s, balance=5)
    paid_round(s, balance=4)
    mg(s, "miniGameClosed", ticketCount=2)
    results, issues = s.run()
    [visit] = by_flow(results, "minigame-visit")
    assert visit.result == "PASS", visit.details
    assert [i for i in issues if i.check == "flow:minigame"] == []


def test_ticket_count_mismatch():
    s = Seq()
    mg(s, "miniGameOpened")
    paid_round(s)
    mg(s, "miniGameClosed", ticketCount=3)
    results, issues = s.run()
    assert by_flow(results, "minigame-visit")[0].result == "FAIL"
    assert any(i.prop == "ticketCount" and i.severity == "error" for i in issues)


def test_visit_without_paid_round():
    s = Seq()
    mg(s, "miniGameOpened", "SpinWheel")
    mg(s, "miniGameFinished", "SpinWheel", ticketUsed="no", ticketBalance=3)
    mg(s, "miniGameClosed", "SpinWheel", ticketCount=0)
    results, _ = s.run()
    assert by_flow(results, "minigame-visit")[0].result == "PASS"

    s = Seq()
    mg(s, "miniGameOpened", "SpinWheel")
    mg(s, "miniGameClosed", "SpinWheel", ticketCount=0)
    results, _ = s.run()
    assert by_flow(results, "minigame-visit")[0].result == "FAIL"


def test_events_outside_a_visit_and_open_at_end():
    s = Seq()
    mg(s, "miniGameStarted")
    mg(s, "miniGameOpened", "SlotMachine")
    results, issues = s.run()
    assert any("no visit open" in i.message for i in issues)
    assert by_flow(results, "minigame-visit")[0].result == "OPEN"


def test_reopen_without_close():
    s = Seq()
    mg(s, "miniGameOpened")
    mg(s, "miniGameOpened", "SpinWheel")
    _, issues = s.run()
    assert any("still open" in i.message for i in issues)


def test_quest_flow():
    s = Seq()
    s.add("questStarted", questName="SpawnCoins")
    s.add("questCompleted", questName="SpawnCoins")
    s.add("questClaimed", questName="SpawnCoins", earnAssetType="gem", earnAssetAmount=10)
    s.add("earnAsset", asset="Gem", amount=10, source="quest", balance=10)
    s.add("questCompleted", questName="Upgrade")   # start not captured
    results, issues = s.run()
    quests = {r.subject: r.result for r in by_flow(results, "quest")}
    assert quests["quest SpawnCoins"] == "PASS"
    assert quests["quest Upgrade"] == "OPEN"
    assert any(i.check == "flow:quest" and i.severity == "warning" for i in issues)


def test_quest_reward_mismatch():
    s = Seq()
    s.add("questStarted", questName="Q").add("questCompleted", questName="Q")
    s.add("questClaimed", questName="Q", earnAssetType="gem", earnAssetAmount=10)
    s.add("earnAsset", asset="Gem", amount=5, source="quest", balance=5)
    _, issues = s.run()
    assert any(i.check == "flow:quest" and i.severity == "error" for i in issues)


def test_level_progress_backwards():
    s = Seq()
    s.add("levelStarted", stage=2, stagePercentage=0.0)
    s.add("levelUpdate", stage=2, stagePercentage=0.2, gemBalance=0)
    s.add("levelUpdate", stage=2, stagePercentage=0.1, gemBalance=0)
    results, issues = s.run()
    assert by_flow(results, "level-progress")[0].result == "FAIL"
    assert any(i.check == "flow:level" and i.prop == "stagePercentage" for i in issues)


def test_balance_chain():
    s = Seq()
    s.add("earnAsset", asset="Gem", amount=10, balance=10)
    s.add("spendAsset", asset="Gem", amount=4, balance=6)
    s.add("levelUpdate", stage=1, stagePercentage=0.1, gemBalance=6)
    s.add("earnAsset", asset="Gem", amount=5, balance=20)   # expected 11
    s.add("spendAsset", asset="Coin", amount=100, balance=3)  # coins not chained
    results, issues = s.run()
    [gem] = by_flow(results, "balance")
    assert gem.subject == "Gem" and gem.result == "WARN"
    [i] = [i for i in issues if i.check == "flow:balance"]
    assert "expected 11" in i.message


def test_ticket_winnings_already_in_finished_balance():
    # Real Pixel 6 capture: winnings are credited before miniGameFinished is sent, and the
    # earnAsset reporting them follows it.
    s = Seq()
    mg(s, "miniGameOpened", "SpinWheel")
    mg(s, "miniGameStarted", "SpinWheel")
    s.add("spendAsset", asset="Ticket", amount=1, source="spinWheel", balance=40)
    mg(s, "miniGameFinished", "SpinWheel", ticketUsed="yes", ticketBalance=41)
    s.add("earnAsset", asset="Ticket", amount=1, source="spinWheel", type="mini_game", balance=41)
    mg(s, "miniGameStarted", "SpinWheel")
    s.add("spendAsset", asset="Ticket", amount=1, source="spinWheel", balance=40)
    mg(s, "miniGameFinished", "SpinWheel", ticketUsed="yes", ticketBalance=40)
    mg(s, "miniGameClosed", "SpinWheel", ticketCount=2)
    results, issues = s.run()
    assert [i.message for i in issues if i.check == "flow:balance"] == []
    assert by_flow(results, "balance")[0].result == "PASS"


def test_ticket_balance_jump_without_earn_is_flagged():
    s = Seq()
    s.add("spendAsset", asset="Ticket", amount=1, source="plinko", balance=1)
    s.add("spendAsset", asset="Ticket", amount=1, source="spinWheel", balance=40)
    _, issues = s.run()
    assert any("expected 0" in i.message for i in issues if i.check == "flow:balance")


def test_quest_restarted_on_new_stage_is_info():
    s = Seq()
    s.add("questStarted", questName="CoinSpawn", stage=9)
    s.add("questStarted", questName="CoinSpawn", stage=16)
    s.add("questStarted", questName="CoinCollect", stage=16)
    s.add("questStarted", questName="CoinCollect", stage=16)
    _, issues = s.run()
    sev = {(i.severity, "stage" in i.message and "restart" in i.message) for i in issues if i.check == "flow:quest"}
    assert sev == {("info", True), ("warning", False)}
