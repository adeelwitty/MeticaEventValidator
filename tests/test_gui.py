import http.client
import json
import threading

import pytest
from helpers import Logcat, custom

from metica_validator.gui import server
from metica_validator.schema import list_profiles, load_rules


@pytest.fixture
def gui(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "CONFIG_DIR", tmp_path / "home")
    app = server.App(tmp_path / "reports")
    srv = server.make_server("127.0.0.1", 0, app)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield app, srv.server_address[1]
    srv.shutdown()
    srv.server_close()


def request(port, method, path, body=b"", headers=None):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    h = {"X-MEV": "1", **(headers or {})}
    c.request(method, path, body=body, headers=h)
    r = c.getresponse()
    data = r.read()
    c.close()
    return r.status, r.getheader("Content-Type", ""), data


def stream_until(port, predicate, limit=500):
    """Read the event stream until predicate(msg) is true; return all messages read."""
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    c.request("GET", "/api/stream")
    r = c.getresponse()
    msgs = []
    try:
        while len(msgs) < limit:
            line = r.fp.readline().decode()
            if not line.startswith("data: "):
                continue
            msg = json.loads(line[6:])
            msgs.append(msg)
            if predicate(msg):
                return msgs
    finally:
        c.close()
    raise AssertionError("stream ended before the expected message")


def test_page_and_guards(gui):
    _, port = gui
    status, ctype, body = request(port, "GET", "/")
    assert status == 200 and "text/html" in ctype and b"Metica Event Validator" in body
    assert request(port, "GET", "/static/app.js")[0] == 200
    assert request(port, "GET", "/static/../server.py")[0] == 404
    # POST without the X-MEV header (e.g. a form on another site) is refused.
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    c.request("POST", "/api/session/stop", body=b"{}")
    assert c.getresponse().status == 403
    # A non-local Host header (DNS rebinding) is refused.
    assert request(port, "GET", "/", headers={"Host": "evil.example:80"})[0] == 403


def test_validate_saved_log_end_to_end(gui, schema_xlsx, rules_toml):
    app, port = gui
    status, _, body = request(port, "POST", "/api/schema/upload", schema_xlsx.read_bytes(),
                              {"X-Filename": "my schema.xlsx"})
    assert status == 200, body
    msg = json.loads(body)
    assert msg["loaded"] and msg["source_name"] == "my schema.xlsx"
    assert msg["profile"] == "generic"

    status, _, body = request(port, "POST", "/api/rules/upload", rules_toml.read_bytes(), {"X-Filename": "rules.toml"})
    assert status == 200 and json.loads(body)["flows_enabled"]

    log = Logcat()
    log.log(custom("miniGameOpened", {"stage": 1, "stagePercentage": 0.1, "miniGameType": "Plinko"}))
    log.log(custom("miniGameClosed", {"stage": 1, "stagePercentage": 0.1, "miniGameType": "Plinko", "ticketCount": 1}))
    log.log(custom("madeUp", {"x": 1}))
    status, _, body = request(port, "POST", "/api/session/validate-log", log.text().encode(), {"X-Filename": "run.log"})
    assert status == 200, body

    msgs = stream_until(port, lambda m: m["type"] == "status" and (m.get("session") or {}).get("state") == "done")
    events = [m for m in msgs if m["type"] == "event"]
    assert [e["name"] for e in events] == ["miniGameOpened", "miniGameClosed", "madeUp"]
    assert events[2]["status"] == "FAIL"
    final = msgs[-1]
    assert final["totals"]["events"] == 3 and final["totals"]["unknown_events"] == ["madeUp"]
    cov = {c["name"]: c["status"] for c in final["coverage"]}
    assert cov["levelUpdate"] == "NOT FIRED" and cov["madeUp"] == "UNKNOWN"
    assert any(f["flow"] == "minigame-visit" and f["result"] == "FAIL" for f in final["flows"])
    assert final["session"]["report_ready"]

    status, ctype, data = request(port, "GET", "/api/report")
    assert status == 200 and "spreadsheetml" in ctype and data[:2] == b"PK"


def test_start_without_schema_or_device(gui):
    _, port = gui
    status, _, body = request(port, "POST", "/api/session/start", b'{"platform":"android"}')
    assert status == 400 and "schema" in json.loads(body)["error"]


def test_bad_schema_upload(gui):
    _, port = gui
    status, _, body = request(port, "POST", "/api/schema/upload", b"not a workbook", {"X-Filename": "x.xlsx"})
    assert status == 400 and ".xlsx" in json.loads(body)["error"]


def test_profiles():
    names = [p["name"] for p in list_profiles()]
    assert names[0] == "generic" and "idle_game_example" in names
    rules, label = load_rules(None, None)
    assert "flows" not in rules and label == "profile: Generic"
    rules, label = load_rules(None, "idle_game_example")
    assert rules["flows"]["minigame_visit"] and label == "profile: Idle game example"
