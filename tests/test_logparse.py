from helpers import Logcat, Syslog, custom, impression, purchase, session_start

from metica_validator.logparse import extract_events


def events_of(text: str):
    return list(extract_events(text.splitlines(keepends=True)))


def test_logcat_custom_event_with_stack_trace():
    log = Logcat().other("unrelated").log(custom("levelUpdate", {"stage": 3, "stagePercentage": 0.5, "gemBalance": 40}))
    [ev] = events_of(log.text())
    assert ev.parse_error is None
    assert ev.name == "levelUpdate" and ev.method == "LogCustomEvent"
    assert ev.payload["stage"] == 3 and isinstance(ev.payload["stage"], int)
    assert isinstance(ev.payload["stagePercentage"], float)
    assert ev.payload["adid"] == "0123456789abcdef0123456789abcdef"
    assert ev.timestamp.startswith("12-03 15:31")


def test_whole_number_float_stays_float():
    # Newtonsoft writes a float 1f as 1.0; that must not turn into an int.
    log = Logcat().log("[Monetization] [Metica] LogCustomEvent: x\nProperties: {\"properties\":{\"p\":1.0,\"q\":1}}")
    [ev] = events_of(log.text())
    assert isinstance(ev.payload["p"], float) and isinstance(ev.payload["q"], int)


def test_logcat_split_payload_is_rejoined():
    big = {f"k{i}": i for i in range(40)}
    log = Logcat().log(custom("perfStats", big), split_at=120)
    [ev] = events_of(log.text())
    assert ev.parse_error is None
    assert ev.payload["k39"] == 39


def test_interleaved_threads():
    log = Logcat()
    msg_a = custom("questStarted", {"questName": "A"}).split("\n")
    msg_b = custom("questStarted", {"questName": "B"}).split("\n")
    log.log(msg_a[0], tid=1, stack=False).log(msg_b[0], tid=2, stack=False)
    log.log(msg_b[1], tid=2, stack=False).log(msg_a[1], tid=1, stack=False)
    evs = events_of(log.text())
    assert sorted(e.payload["questName"] for e in evs) == ["A", "B"]
    assert all(e.parse_error is None for e in evs)


def test_syslog_continuation_lines():
    log = Syslog().other("noise").log(custom("miniGameOpened", {"miniGameType": "Plinko"})).other("more noise")
    [ev] = events_of(log.text())
    assert ev.parse_error is None and ev.payload["miniGameType"] == "Plinko"


def test_plain_editor_log_without_monetization_prefix():
    text = '[Metica] LogCustomEvent: rateUsShown\nProperties: {"properties":{"stage":2}}\n'
    [ev] = events_of(text)
    assert ev.name == "rateUsShown" and ev.payload == {"stage": 2}


def test_impression_header_with_decimal_comma():
    log = Logcat().log(impression("0,0012", "Rewarded", "applovin", "AppLovin", {"stage": 4}))
    [ev] = events_of(log.text())
    assert ev.name == "impression"
    assert ev.header == {"value": 0.0012, "type": "Rewarded", "mediator": "applovin", "source": "AppLovin"}
    assert ev.fields()["stage"] == 4


def test_purchase_header():
    log = Logcat().log(purchase("remove_ads", "USD", "2.99", "success", {"stage": 1, "iapOrderId": "GPA.1"}))
    [ev] = events_of(log.text())
    assert ev.header == {"productId": "remove_ads", "currency": "USD", "amount": 2.99, "status": "success"}


def test_session_start():
    [ev] = events_of(Logcat().log(session_start()).text())
    assert ev.name == "sessionStart" and ev.payload["appToken"] == "apptoken0001"


def test_null_properties():
    [ev] = events_of(Logcat().log(custom("loadTime", None)).text())
    assert ev.payload is None and ev.parse_error is None


def test_nan_is_reported():
    log = Logcat().log('[Monetization] [Metica] LogCustomEvent: perfStats\nProperties: {"properties":{"fpsAvg":NaN}}')
    [ev] = events_of(log.text())
    assert ev.parse_error and "NaN" in ev.parse_error


def test_header_without_payload_then_next_event():
    log = Logcat().log("[Monetization] [Metica] LogCustomEvent: broken", stack=False)
    log.log(custom("rateUsShown", {"stage": 1}))
    evs = events_of(log.text())
    assert evs[0].name == "broken" and evs[0].parse_error
    assert evs[1].name == "rateUsShown" and evs[1].parse_error is None


def test_truncated_capture():
    log = Logcat().log("[Monetization] [Metica] LogCustomEvent: x\nProperties: {\"properties\":{\"a\":", stack=False)
    [ev] = events_of(log.text())
    assert ev.parse_error and "ended" in ev.parse_error
