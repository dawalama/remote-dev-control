import asyncio
import json
from types import SimpleNamespace

from remote_dev_ctrl.server import terminal
from remote_dev_ctrl.server.agent_activity import stream_activity
from remote_dev_ctrl.server.agent_stream import AgentStreamParser
from remote_dev_ctrl.server.app import get_session_log, get_terminal_output
from remote_dev_ctrl.server.session_manager import get_session_manager


def stream(*events):
    return "".join(json.dumps(event) + "\r\n" for event in events)


def test_codex_activity_is_readable_and_skips_replay_and_internal_data():
    raw = stream(
        {"type": "item.started", "item": {"type": "todo_list", "items": [
            {"text": "Check build", "completed": False}]}},
        {"type": "item.completed", "item": {"type": "reasoning", "text": "internal"}},
        {"type": "item.started", "item": {"type": "command_execution", "command": "make"}},
        {"type": "item.completed", "item": {"type": "command_execution", "exit_code": 1,
                                             "aggregated_output": "failure"}},
        {"type": "item.completed", "item": {"type": "file_change", "changes": [{"path": "main.py"}]}},
        {"type": "item.completed", "item": {"type": "agent_message", "text": "Fixed it."}},
    )
    text = stream_activity(raw + "__RDC_FINAL_BEGIN__\n" + raw + "__RDC_FINAL_END__\n")
    assert "internal" not in text
    assert "[ ] Check build" in text and "Failed (exit 1)" in text
    assert "main.py" in text and "failure" in text
    assert text.count("Fixed it.") == text.count("make") == 1


def test_claude_activity_and_non_agent_output():
    raw = stream(
        {"type": "assistant", "message": {"content": [
            {"type": "thinking", "thinking": "internal"},
            {"type": "text", "text": "I will test this."},
            {"type": "tool_use", "name": "Read", "input": {"path": "test.py"}},
        ]}},
        {"type": "result", "result": "Tests passed."},
    )
    assert stream_activity(raw) == "Agent\nI will test this.\n\nRead · test.py\n\nAgent\nTests passed."
    assert stream_activity('{"type":"other","text":"shell"}') is None


def test_terminal_auto_prefers_stream_and_preserves_xterm_fallback(monkeypatch):
    session = terminal.TerminalSession("demo", "demo", "sh", ".")
    tm = SimpleNamespace(get=lambda _: session)
    monkeypatch.setattr(terminal, "get_terminal_manager", lambda: tm)
    try:
        session.record_output(b"hello\r\n\x1b[K")
        page = asyncio.run(get_terminal_output("demo", render="auto"))
        assert page["source"] == "xterm" and page["output"].endswith("\x1b[K")
        session.record_output(stream({"type": "item.completed", "item": {
            "type": "agent_message", "text": "Test result"}}).encode())
        page = asyncio.run(get_terminal_output("demo", render="auto"))
        assert page["source"] == "xterm" and "hello" in page["output"]
        session.command = "codex exec --json"
        page = asyncio.run(get_terminal_output("demo", render="auto"))
        assert page["source"] == "agent" and "Test result" in page["output"]
        assert asyncio.run(get_terminal_output("demo", render="xterm"))["source"] == "xterm"
    finally:
        session.history.close()


def test_goal_activity_reads_saved_events_without_a_finished_log():
    manager = get_session_manager()
    goal = SimpleNamespace(id="activity-fixture", channel_id=None, project=None, current_step="Responding")
    raw = stream({"type": "item.completed", "item": {"type": "agent_message", "text": "Checking tests"}})
    manager._emit_stream_events(goal, AgentStreamParser().feed(raw))
    result = asyncio.run(get_session_log(goal.id, activity=True))
    assert result == {"source": "activity", "log": "Agent\nChecking tests"}


def test_long_agent_messages_survive_stream_rendering():
    message = "text " * 1000 + "last line"
    raw = stream({"type": "item.completed", "item": {"type": "agent_message", "text": message}})
    assert stream_activity(raw) == "Agent\n" + message


def test_monitor_recovers_only_unread_events_after_a_large_burst():
    from remote_dev_ctrl.server.session_manager import _unread_output

    session = terminal.TerminalSession("demo", "demo", "sh", ".")
    session.record_output(b"previous")
    previous = session._total_bytes
    try:
        burst = b"first event\n" + b"x" * session._buffer_max + b"\nlast event"
        session.record_output(burst)
        buf = bytes(session._output_buffer)
        assert _unread_output(session, buf, session._total_bytes, previous) == burst
        session.history.close()
        assert _unread_output(session, buf, session._total_bytes, previous) == buf
    finally:
        session.history.close()
