import openpyxl
from helpers import Logcat, custom, impression, session_start

from metica_validator.cli import main


def test_validate_end_to_end(tmp_path, schema_xlsx, rules_toml):
    log = Logcat()
    log.log(session_start())
    log.log(custom("levelStarted", {"stage": 1, "stagePercentage": 0.0, "status": "start"}))
    log.log(custom("miniGameOpened", {"stage": 1, "stagePercentage": 0.1, "miniGameType": "Plinko"}))
    log.log(custom("miniGameStarted", {"stage": 1, "stagePercentage": 0.1, "miniGameType": "Plinko"}))
    log.log(custom("spendAsset", {"amount": 1, "asset": "Ticket", "source": "plinko", "balance": 4}))
    log.log(custom("miniGameFinished", {"stage": 1, "stagePercentage": 0.1, "miniGameType": "Plinko",
                                        "ticketUsed": "yes", "ticketBalance": 4, "winTier": "none",
                                        "isJackpot": "no", "coinCount": 20, "gemCount": 0}))
    log.log(custom("miniGameClosed", {"stage": 1, "stagePercentage": 0.1, "miniGameType": "Plinko",
                                      "ticketCount": 2}))
    log.log(impression("0.002", "Rewarded", "max", "AppLovin", {"stage": 1}))
    log.log(custom("somethingNew", {"x": 1}))
    path = tmp_path / "capture.log"
    path.write_text(log.text(), encoding="utf-8")
    out = tmp_path / "report.xlsx"

    code = main(["validate", str(path), "--schema", str(schema_xlsx), "--rules", str(rules_toml),
                 "-o", str(out), "--no-color"])
    assert code == 1   # there are errors

    wb = openpyxl.load_workbook(out)
    assert wb.sheetnames == ["Summary", "Coverage", "Issues", "Events", "Unknown", "Flows", "Schema drift", "Schema"]
    issues = [r for r in wb["Issues"].iter_rows(min_row=2, values_only=True)]
    checks = {(r[1], r[2], r[3]) for r in issues}
    assert ("flow:minigame", "miniGameClosed", "ticketCount") in checks
    assert ("unknown-event", "somethingNew", None) in checks
    assert ("unknown-property", "miniGameFinished", "coinCount") in checks
    assert ("required", "impression", "rewardedType") in checks
    coverage = {r[0]: r[4] for r in wb["Coverage"].iter_rows(min_row=2, values_only=True)}
    assert coverage["levelUpdate"] == "NOT FIRED"
    assert coverage["levelStarted"] == "PASS"
    assert coverage["somethingNew"] == "UNKNOWN"
    assert wb["Events"].max_row == 10   # header + 9 events


def test_validate_empty_log(tmp_path, schema_xlsx, rules_toml, capsys):
    path = tmp_path / "empty.log"
    path.write_text("nothing here\n", encoding="utf-8")
    code = main(["validate", str(path), "--schema", str(schema_xlsx), "--rules", str(rules_toml), "--no-color"])
    assert code == 0
    assert "No [Metica] events found" in capsys.readouterr().out
    assert (tmp_path / "empty-report.xlsx").exists()
