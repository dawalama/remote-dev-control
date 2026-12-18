"""Event results and complete server/session state for lifecycle and work transitions."""

import asyncio
from dataclasses import asdict
from datetime import datetime
from unittest.mock import AsyncMock

import pytest

from remote_dev_ctrl.server import state_machine as sm


@pytest.fixture
def machine(monkeypatch):
    monkeypatch.setattr(sm, "log_event", lambda *args, **kwargs: None)
    server = sm.ServerStateMachine()
    monkeypatch.setattr(server, "_broadcast_state", AsyncMock())
    return server


def send(machine, kind, sid="test", **data):
    return asyncio.run(machine.send(sm.MachineEvent(type=kind, session_id=sid, data=data)))


def check(machine, result, expected, session=None, *, state="ready", error=None):
    assert result == expected
    assert machine.current_state == state
    assert machine._last_error == error
    assert {key: asdict(value) for key, value in machine._sessions.items()} == (
        {} if session is None else {"test": session}
    )
    assert machine.get_connected_clients() == []


def connect(machine):
    assert machine.initialize()
    result = send(machine, "session_connect", user_agent="original")
    session = machine._sessions["test"]
    expected = dict(
        id="test", state="connected", user_agent="original", project=None,
        terminal_project=None, preview_process=None, browser_session_id=None,
        client_id=None, client_name=None, connected_at=session.connected_at,
        last_activity=session.last_activity,
    )
    wire = {k: v.isoformat() if isinstance(v, datetime) else v
            for k, v in expected.items() if k != "user_agent"}
    check(machine, result, {"session": wire}, expected)
    return expected


def test_initializing_rejects_events(machine):
    check(machine, send(machine, "session_connect"), {"error": "Server not ready (initializing)"}, state="initializing")


def test_shutdown_blocks_failure_and_ordinary_events(machine, monkeypatch):
    expected = connect(machine)
    failure = AsyncMock(side_effect=RuntimeError("failed"))
    monkeypatch.setattr(machine, "_handle_failure", failure, raising=False)
    assert machine.shutdown()
    for kind in ("failure", "select_project", "session_disconnect"):
        check(machine, send(machine, kind, project="changed", _client_name="changed"),
              {"error": "Server not ready (shutting_down)"}, expected, state="shutting_down")
    failure.assert_not_awaited()


@pytest.mark.parametrize("failure", [RuntimeError("failed"), RecursionError("failed")])
def test_handler_failure_needs_explicit_recovery(machine, monkeypatch, failure):
    assert machine.initialize()
    monkeypatch.setattr(machine, "_handle_failure", AsyncMock(side_effect=failure), raising=False)
    message = "recursion depth exceeded" if isinstance(failure, RecursionError) else "failed"
    check(machine, send(machine, "failure"), {"error": message}, state="error", error=message)
    check(machine, send(machine, "session_connect"), {"error": "Server not ready (error)"}, state="error", error=message)
    assert machine.recover()
    check(machine, send(machine, "session_disconnect"), {"disconnected": "test"}, error=message)


@pytest.mark.parametrize("sid", [None, "", "  "])
def test_connect_requires_id(machine, sid):
    assert machine.initialize()
    check(machine, send(machine, "session_connect", sid), {"error": "Session ID required"})


def test_duplicate_connect_preserves_original(machine):
    expected = connect(machine)
    original = machine._sessions["test"]
    result = send(machine, "session_connect", user_agent="replacement", _client_id="changed")
    check(machine, result, {"error": "Session already exists"}, expected)
    assert machine._sessions["test"] is original


@pytest.mark.parametrize("kind", ["terminal_open", "preview_start"])
def test_activity_requires_authentication(machine, kind):
    expected = connect(machine)
    result = send(machine, kind, project="project", process_id="preview", _client_id="changed", _client_name="new")
    check(machine, result, {"error": "Authentication required"}, expected)


@pytest.mark.parametrize("kind", ["terminal_open", "preview_start"])
def test_failed_transition_cannot_report_success_or_modify_session(machine, monkeypatch, kind):
    expected = connect(machine)
    result = send(machine, "session_authenticate")
    session = machine._sessions["test"]
    expected.update(state="authenticated", last_activity=session.last_activity)
    check(machine, result, {"authenticated": True}, expected)

    def fail():
        raise RuntimeError("transition failed")

    monkeypatch.setattr(session, "start_work", fail)
    result = send(machine, kind, project="project", process_id="preview", _client_name="changed")
    check(machine, result, {"error": "transition failed"}, expected, state="error", error="transition failed")


@pytest.mark.parametrize("close_terminal_first", [True, False])
def test_overlapping_activities(machine, monkeypatch, close_terminal_first):
    expected = connect(machine)
    clock = iter(datetime(2030, 1, 1, 0, 0, second) for second in range(5))

    def step(kind, data, response, **changes):
        now = next(clock)
        monkeypatch.setattr(sm, "datetime", type("Clock", (), {"now": staticmethod(lambda: now)}))
        result = send(machine, kind, **data)
        expected.update(last_activity=now, **changes)
        check(machine, result, response, expected)

    step("session_authenticate", {}, {"authenticated": True}, state="authenticated")
    step("terminal_open", {"project": "project"}, {"terminal_project": "project"},
         state="working", terminal_project="project")
    preview = {"preview_process": "preview", "browser_session_id": "browser-preview"}
    step("preview_start", {"process_id": "preview"}, preview, **preview)
    terminal_stop = ("terminal_close", {"terminal_closed": True}, {"terminal_project": None})
    preview_stop = ("preview_stop", {"preview_closed": True}, {"preview_process": None, "browser_session_id": None})
    stops = [terminal_stop, preview_stop] if close_terminal_first else [preview_stop, terminal_stop]
    for (kind, response, changes), state in zip(stops, ["working", "authenticated"]):
        step(kind, {}, response, state=state, **changes)
