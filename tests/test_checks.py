from helpers import BASE

from metica_validator.checks import CheckState, check_event
from metica_validator.model import Event


def ev(name, payload, seq=1, method="LogCustomEvent", header=None):
    return Event(seq=seq, method=method, name=name, payload=payload, header=header or {})


def checks(schema, *events):
    st = CheckState()
    out = []
    for e in events:
        out += check_event(e, schema, st)
    return out, st


def kinds(issues):
    return {(i.severity, i.check, i.prop) for i in issues}


GOOD_OPEN = {**BASE, "stage": 2, "stagePercentage": 0.25, "miniGameType": "Plinko"}


def test_valid_event_has_no_errors(schema):
    issues, _ = checks(schema, ev("miniGameOpened", GOOD_OPEN))
    assert [i for i in issues if i.severity != "info"] == []


def test_missing_required_and_null(schema):
    p = {**BASE, "stage": 2, "stagePercentage": None}
    issues, _ = checks(schema, ev("miniGameOpened", p))
    k = kinds(issues)
    assert ("error", "required", "miniGameType") in k
    assert ("error", "null", "stagePercentage") in k


def test_int_where_float_expected(schema):
    issues, _ = checks(schema, ev("miniGameOpened", {**GOOD_OPEN, "stagePercentage": 0}))
    assert ("error", "type", "stagePercentage") in kinds(issues)


def test_number_as_string(schema):
    issues, _ = checks(schema, ev("miniGameOpened", {**GOOD_OPEN, "stage": "2"}))
    [i] = [i for i in issues if i.check == "type"]
    assert "number sent as text" in i.message


def test_type_lock_across_sends(schema):
    a = ev("miniGameClosed", {**GOOD_OPEN, "ticketCount": 1}, seq=1)
    b = ev("miniGameClosed", {**GOOD_OPEN, "ticketCount": 1.0}, seq=2)
    issues, _ = checks(schema, a, b)
    assert ("error", "type-lock", "ticketCount") in kinds(issues)


def test_allowed_values(schema):
    issues, _ = checks(schema, ev("miniGameOpened", {**GOOD_OPEN, "miniGameType": "plinko"}))
    [i] = [i for i in issues if i.check == "allowed-values"]
    assert "case differs" in i.message


def test_unknown_event_and_property(schema):
    issues, st = checks(schema, ev("madeUpEvent", {**BASE}), ev("miniGameOpened", {**GOOD_OPEN, "extra": 5}, seq=2))
    k = kinds(issues)
    assert ("error", "unknown-event", None) in k
    assert ("warning", "unknown-property", "extra") in k
    assert st.unknown_events["madeUpEvent"] == 1
    assert ("miniGameOpened", "extra") in st.unknown_props


def test_base_fields(schema):
    issues, _ = checks(schema, ev("miniGameOpened", {"stage": 2, "stagePercentage": 0.1, "miniGameType": "Plinko",
                                                     "appToken": "", "abTest": "t1"}))
    k = kinds(issues)
    assert ("error", "required", "adid") in k
    assert ("error", "empty", "appToken") in k
    assert any(i.check == "required" and "A/B" in i.message for i in issues)


def test_empty_string_warning(schema):
    issues, _ = checks(schema, ev("levelStarted", {**BASE, "stage": 1, "stagePercentage": 0.0, "status": ""}))
    assert ("warning", "empty", "status") in kinds(issues)


def test_range(schema):
    issues, _ = checks(schema, ev("miniGameOpened", {**GOOD_OPEN, "stagePercentage": 1.5}))
    assert ("warning", "range", "stagePercentage") in kinds(issues)


def test_required_when_and_not_logged(schema):
    rewarded = ev("impression", {**BASE, "stage": 1}, method="LogImpressionEvent",
                  header={"value": 0.01, "type": "Rewarded", "mediator": "max", "source": "AppLovin"})
    inter = ev("impression", {**BASE, "stage": 1}, seq=2, method="LogImpressionEvent",
               header={"value": 0.01, "type": "Interstitial", "mediator": "max", "source": "AppLovin"})
    issues, _ = checks(schema, rewarded, inter)
    missing = [(i.seq, i.prop) for i in issues if i.check == "required"]
    assert missing == [(1, "rewardedType")]   # not for Interstitial, never for placement


def test_null_properties_custom_event(schema):
    issues, _ = checks(schema, ev("levelStarted", None))
    assert ("error", "null", None) in kinds(issues)


def test_parse_error_reported(schema):
    e = ev("perfStats", None)
    e.parse_error = "NaN is not valid JSON"
    issues, _ = checks(schema, e)
    assert [i.check for i in issues] == ["parse"]


def test_example_info_reported_once(schema):
    p = {**BASE, "amount": 5, "asset": "Gem", "source": "quest", "balance": 10}
    issues, _ = checks(schema, ev("earnAsset", p, 1), ev("earnAsset", p, 2))
    assert sum(1 for i in issues if i.check == "example" and i.prop == "source") == 1
