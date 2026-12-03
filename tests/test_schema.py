from metica_validator.schema import cell_tokens, export_url, infer_type


def test_events_and_aliases(schema):
    assert set(schema.events) == {
        "levelUpdate", "levelStarted", "rewardedPopUp", "miniGameOpened", "miniGameStarted",
        "miniGameFinished", "miniGameClosed", "questCompleted", "earnAsset", "spendAsset",
        "impression", "sessionStart",
    }
    assert schema.events["impression"].category == "core"
    assert schema.events["levelUpdate"].category == "custom"


def test_base_fields_not_per_event(schema):
    assert "adid" not in schema.events["levelUpdate"].props
    assert schema.base_examples["appToken"] == ["apptoken0001", "apptoken0002"]
    assert schema.base_examples["abTestStartDate"] == ["2026-09-04"]


def test_type_inference(schema):
    lu = schema.events["levelUpdate"].props
    assert lu["stage"].type == "int"
    assert lu["stagePercentage"].sheet_type == "float"      # from the % format
    assert lu["gemBalance"].type == "int"
    mo = schema.events["miniGameOpened"].props
    assert mo["stagePercentage"].sheet_type == "float"   # widened: float on levelUpdate
    assert schema.events["impression"].props["value"].sheet_type is None
    assert schema.events["impression"].props["value"].type == "float"


def test_rows_with_mismatched_event_name_join_their_block(schema):
    rp = schema.events["rewardedPopUp"]
    assert set(rp.props) == {"stage", "rewardedType"}
    kinds = [(d.kind, d.event) for d in schema.drift]
    assert ("sheet-structure", "rewardedPopUp") in kinds


def test_yes_no_becomes_strict(schema):
    assert schema.events["miniGameFinished"].props["ticketUsed"].allowed == ["yes", "no"]


def test_prop_alias_and_drift(schema):
    qc = schema.events["questCompleted"].props
    assert "playTime" in qc and "playTIme" not in qc
    assert qc["playTime"].sheet_name == "playTIme"
    drift = {(d.kind, d.event, d.prop) for d in schema.drift}
    assert ("property-renamed", "questCompleted", "playTime") in drift
    assert ("event-renamed", "miniGameOpened", None) in drift
    assert ("allowed-values", "miniGameFinished", "isJackpot") in drift
    assert ("type", "miniGameOpened", "stagePercentage") in drift


def test_not_logged(schema):
    assert schema.events["impression"].props["placement"].not_logged


def test_cell_tokens():
    assert cell_tokens("2,3,4,5,null", "General") == [("int", 2), ("int", 3), ("int", 4), ("int", 5), ("null", None)]
    assert cell_tokens(0.1, "0%") == [("float", 0.1)]
    assert cell_tokens(1.0, "General") == [("int", 1)]
    assert cell_tokens("2x kit , coin", "General") == [("string", "2x kit"), ("string", "coin")]
    assert infer_type([("int", 1), ("float", 0.5)]) == "float"
    assert infer_type([("null", None)]) is None


def test_export_url():
    u = "https://docs.google.com/spreadsheets/d/1AbCdEfGhIjKlMnOpQrStUvWxYz0123456789_-xyz/edit#gid=0"
    assert export_url(u) == "https://docs.google.com/spreadsheets/d/1AbCdEfGhIjKlMnOpQrStUvWxYz0123456789_-xyz/export?format=xlsx"


def test_widening_and_core_not_logged(schema_xlsx):
    import tomllib
    from metica_validator.schema import build_schema, read_sheet
    schema = build_schema(read_sheet(schema_xlsx), tomllib.loads('[base]\nrequired = ["adid"]'))
    # stagePercentage is a % (float) on levelUpdate and "1 | 2,3,4" on the mini game events.
    assert schema.events["miniGamesOpened"].props["stagePercentage"].type == "float"
    assert any(d.kind == "type" and d.event == "miniGamesOpened" for d in schema.drift)
    assert schema.events["impression"].props["placement"].not_logged
