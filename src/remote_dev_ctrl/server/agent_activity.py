"""Human-readable activity from a Goal's events or a terminal's CLI JSON stream."""

from .agent_stream import AgentStreamParser, NormalizedAgentEvent
from .scrubber import SecretScrubber
from .utils import strip_ansi


def render_activity(events: list[NormalizedAgentEvent]) -> str:
    """Allowlist public messages and actions. Never dump arbitrary event payloads."""
    entries = []
    tools = {}
    for event in events:
        kind, data = event.event_type, event.data
        entry = ""
        if kind in ("session.agent_message", "session.agent_plan", "session.agent_error"):
            label = {"session.agent_message": "Agent", "session.agent_plan": "Plan",
                     "session.agent_error": "Error"}[kind]
            if data.get("text"):
                entry = f"{label}\n{data['text']}"
        elif kind == "session.tool_use":
            tool = data.get("tool") or "Tool"
            tools[data.get("tool_use_id")] = tool
            entry = f"{tool} · {data.get('summary') or 'Started'}"
        elif kind == "session.tool_result":
            tool = data.get("tool") or tools.get(data.get("tool_use_id")) or "Tool"
            status = "Failed" if data.get("is_error") else "Completed"
            if data.get("exit_code") is not None:
                status += f" (exit {data['exit_code']})"
            entry = f"{tool} · {status}"
            if data.get("output"):
                entry += f"\n{data['output']}"
        elif kind == "session.file_change":
            entry = "\n".join(
                f"{change.get('kind', 'update')} · {change['path']}"
                for change in data.get("changes", []) if isinstance(change, dict) and change.get("path")
            )
        elif kind == "session.waiting_for_input":
            entry = "Waiting for input"
        elif kind == "session.agent_exited" and entries and data.get("exit_code") is not None:
            entry = f"Agent exited (code {data['exit_code']})"
        if entry and (not entries or entry != entries[-1]):
            entries.append(entry)
    return SecretScrubber().scrub(strip_ansi("\n\n".join(entries))) if entries else ""


def stream_activity(text: str, expected: bool = False) -> str | None:
    """None means this is not a recognized stream and should go to xterm."""
    text = strip_ansi(text)
    # Shell output can include example JSON. Keep mixed transcripts intact.
    if not expected and any(
        line.strip() and not line.lstrip().startswith(("{", "__RDC_FINAL_"))
        for line in text.splitlines()
    ):
        return None
    parser = AgentStreamParser()
    events = parser.feed(text + "\n")
    events.extend(parser.flush())
    if not events and not parser.last_final_result:
        return None
    if parser.last_final_result and not any(
        ev.event_type == "session.agent_message" and parser.last_final_result == ev.data.get("text") for ev in events
    ):
        events.append(NormalizedAgentEvent("session.agent_message", {"text": parser.last_final_result}))
    return render_activity(events)
