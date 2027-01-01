"""Tests for terminal log cleaning, per-provider overrides, and goal pivot/discard."""

from types import SimpleNamespace

from remote_dev_ctrl.server.app import _clean_terminal_log
from remote_dev_ctrl.server.intent import ModelRouter


def test_clean_terminal_log_collapses_carriage_returns_and_spinner_frames():
    raw = (
        "\x1b[32mStarting...\x1b[0m\r\n"
        "⠇ Readin\n"
        "⠇ Reading\n"
        "⠇ Reading f\n"
        "⠇ Reading file\n"
        "⠇ Reading file.\n"
        "⠇ Reading file..\n"
        "⠇ Reading file...\n"
        "⠇\n"
        "⠋\n"
        "progress 10%\rprogress 50%\rprogress 100%\n"
        "Done!\n"
        "Done!\n"
    )
    cleaned = _clean_terminal_log(raw)
    lines = cleaned.splitlines()
    assert lines == [
        "Starting...",
        "Reading file...",
        "progress 100%",
        "Done!",
    ]


def test_model_router_scopes_provider_overrides_per_provider(monkeypatch):
    cfg = {
        "llm_provider": "tinfoil",
        "routing_mode": "auto",
        "model_overrides": {"model_simple": "google/gemini-2.5-flash"},
        "provider_overrides": {
            "tinfoil": {"model_simple": "tinfoil/deepseek-v4-1-flash"},
            "openrouter": {"model_simple": "anthropic/claude-haiku-5.5"},
        },
    }
    monkeypatch.setattr("remote_dev_ctrl.server.intent.load_nanobot_config", lambda: cfg)

    router = ModelRouter()
    assert router.select("show tabs") == "tinfoil/deepseek-v4-1-flash"
    assert router.select("show tabs", provider_override="openrouter") == "anthropic/claude-haiku-5.5"


def test_model_router_ignores_cross_provider_pin_and_falls_back_to_catalog(monkeypatch):
    cfg = {
        "llm_provider": "tinfoil",
        "routing_mode": "auto",
        "model_overrides": {"model_trivial": "anthropic/claude-haiku-5.5"},
        "provider_overrides": {},
    }
    monkeypatch.setattr("remote_dev_ctrl.server.intent.load_nanobot_config", lambda: cfg)

    router = ModelRouter()
    router._models_cache = [
        {
            "id": "tinfoil/gpt-oss-120b",
            "provider": "tinfoil",
            "source": "tinfoil",
            "has_tools": True,
            "has_reasoning": False,
            "prompt_cost": 0.15 / 1_000_000,
            "completion_cost": 0.30 / 1_000_000,
            "context_length": 131_072,
        }
    ]
    assert router.select("show tabs") == "tinfoil/gpt-oss-120b"


def test_update_and_discard_session_endpoints(monkeypatch):
    import asyncio
    from remote_dev_ctrl.server.app import update_session, discard_session, UpdateSessionRequest
    from remote_dev_ctrl.server.session_manager import SessionStatus

    fake_session = SimpleNamespace(
        id="sess-test-1",
        project="demo",
        channel_id="ch-1",
        description="Old goal",
        status=SessionStatus.RUNNING,
        terminal_ids=["term-1"],
        worktree_path="/tmp/fake-wt",
        metadata={},
    )
    destroyed: list[str] = []
    cleaned_wt: list[tuple[str, str]] = []
    persisted: list[str] = []
    events: list[str] = []

    fake_sm = SimpleNamespace(
        get=lambda sid: fake_session if sid == "sess-test-1" else None,
        _persist=lambda s: persisted.append(s.description),
        log_event=lambda s, ev, data: events.append(ev),
        stop_monitor=lambda sid: None,
        update_status=lambda sid, st: setattr(fake_session, "status", st),
    )
    fake_tm = SimpleNamespace(destroy=lambda tid: destroyed.append(tid))

    fake_wt = SimpleNamespace(cleanup_worktree=lambda sid, worktree_path=None: cleaned_wt.append((sid, str(worktree_path))))

    monkeypatch.setattr("remote_dev_ctrl.server.session_manager.get_session_manager", lambda: fake_sm)
    monkeypatch.setattr("remote_dev_ctrl.server.terminal.get_terminal_manager", lambda: fake_tm)
    monkeypatch.setattr("remote_dev_ctrl.server.worktree.get_worktree_manager", lambda: fake_wt)
    monkeypatch.setattr("remote_dev_ctrl.server.app._session_response", lambda s: {"id": s.id, "description": s.description, "status": s.status.value})

    updated = asyncio.run(update_session("sess-test-1", UpdateSessionRequest(description="New pivoted goal")))
    assert updated["description"] == "New pivoted goal"
    assert "session.pivoted" in events

    discarded = asyncio.run(discard_session("sess-test-1"))
    assert discarded["success"] is True
    assert destroyed == ["term-1"]
    assert cleaned_wt == [("sess-test-1", "/tmp/fake-wt")]
    assert fake_session.status == SessionStatus.CANCELLED
    assert fake_session.metadata.get("archived") is True
    assert "session.discarded" in events


def test_log_preserves_indentation_prefix_lines_and_table_rules():
    text = "    item\r\n    items\r\n---\r\n│\r\n  end\r"
    assert _clean_terminal_log(text) == "    item\n    items\n---\n│\n  end"


def test_log_renders_cursor_spacing_edits_and_wide_cells():
    raw = "界\x1b[6Gcol\x1b[3Ctwo\r\nabc\bD\r\n12345\x1b[3Dxy\x1b[K"
    assert _clean_terminal_log(raw) == "界   col   two\nabD\n12xy"


def test_log_preserves_replies_across_screen_clears_without_repeating_frames():
    raw = "history\r\nold row\r\nlast row\x1b[1A\r\x1b[2Kupdated"
    assert _clean_terminal_log(raw, height=2) == "history\nupdated\nlast row"
    assert _clean_terminal_log("answer\x1b[2J\x1b[Hanswer\r\nmore") == "answer\nmore"
    assert _clean_terminal_log(raw + "\x1b[2J\x1b[Hready", height=2) == "history\nupdated\nlast row\n\nready"


def test_log_removes_control_strings_and_incomplete_escape_sequences():
    raw = "\x1b]8;;https://example.org\x1b\\docs\x1b]8;;\x1b\\\x07\x1b[32"
    assert _clean_terminal_log(raw) == "docs"
    assert _clean_terminal_log("visible\x1b]0;incomplete title") == "visible"
    assert len(_clean_terminal_log("a\x1b[999999999999Cb")) <= 1026


def test_log_endpoint_handles_split_utf8_and_rechecks_screen_height(monkeypatch):
    import asyncio
    from remote_dev_ctrl.server import terminal
    from remote_dev_ctrl.server.app import get_terminal_output

    raw = "界history\r\nold\r\nlast\x1b[H\x1b[Kready".encode() + b"\xf0\x9f"
    session = terminal.TerminalSession("demo", "demo", "sh", ".", rows=2)
    manager = SimpleNamespace(get=lambda _: session, get_buffer=lambda _: raw)
    monkeypatch.setattr(terminal, "get_terminal_manager", lambda: manager)

    def read():
        return asyncio.run(get_terminal_output("demo", max_bytes=len(raw) - 1))

    first = read()
    assert first["truncated"]
    assert first["output"] == "history\nready\nlast"
    assert read() == first
    session.rows = 3
    assert read()["output"] == "ready\nold\nlast"


def test_log_reads_as_transcript_without_agent_controls():
    raw = """╭────────────────────────╮
│ › Check the build      │
╰────────────────────────╯
• Working (12s • esc to interrupt)
  └ Build succeeded
──────────────────────────
❯
  ? for shortcuts
  ⏵⏵ accept edits on (shift+tab to cycle)
  gpt-5.4 high · 83% context left · ~/demo
  ✻ Thinking… (esc to interrupt)
  100% passed"""
    assert _clean_terminal_log(raw) == "› Check the build\n  └ Build succeeded\n  100% passed"


def test_log_omits_interactive_choices_but_keeps_the_question_and_normal_lists():
    raw = """Allow this command?
❯ 1. Yes
  2. No
Enter to confirm · Esc to cancel
1. First result
2. Second result
Use Esc to cancel a pending change."""
    assert _clean_terminal_log(raw) == (
        "Allow this command?\n1. First result\n2. Second result\nUse Esc to cancel a pending change."
    )


def test_log_preserves_literal_examples_tables_and_braille():
    raw = """```text
? for shortcuts
❯
❯
```
┌───┬───┐
│ a │ b │
└───┴───┘
⠓⠑⠇⠇⠕
Error: press Enter to retry"""
    assert _clean_terminal_log(raw) == raw


def test_log_concealment_respects_sgr_resets_and_color_arguments():
    raw = "a\x1b[8mtest\x1b[38;2;0;28;0m界\x1b[28mb\x1b[38;5;8mc"
    assert _clean_terminal_log(raw) == "a      bc"
    assert _clean_terminal_log("\x1b[1;8mhidden\x1b[mvisible") == "      visible"


def test_log_preserves_lines_scrolled_out_by_terminal_app():
    raw = "first\r\nsecond\r\nthird\x1b[S\x1b[3;1Hfourth"
    assert _clean_terminal_log(raw, height=3) == "first\nsecond\nthird\nfourth"
    raw = "one\r\ntwo\r\nfooter\x1b[1;2r\x1b[2;1H\nthree\x1b[r"
    assert _clean_terminal_log(raw, height=3) == "one\ntwo\nthree\nfooter"


def test_log_cursor_save_restore_and_relative_moves():
    raw = "summary\x1b7\x1b[3;1Hesc to cancel\x1b8 continues"
    assert _clean_terminal_log(raw, height=3) == "summary continues"
    raw = "first\x1b[s\x1b[3d\rthird\x1b[u!\x1b[Esecond"
    assert _clean_terminal_log(raw) == "first!\nsecond\nthird"


def test_log_alternate_screen_keeps_both_transcripts():
    raw = "shell\x1b[?1049h\x1b[Hanswer\x1b[?1049l\r\nnext"
    assert _clean_terminal_log(raw) == "shell\n\nanswer\n\nnext"


def test_log_character_and_line_edits():
    assert _clean_terminal_log("aXXbc\x1b[2G\x1b[2P") == "abc"
    assert _clean_terminal_log("ac\x1b[2G\x1b[@b") == "abc"
    assert _clean_terminal_log("first\r\nthird\x1b[2;1H\x1b[Lsecond") == "first\nsecond\nthird"
    assert _clean_terminal_log("first\r\nold\r\nlast\x1b[2;1H\x1b[M") == "first\nlast"


def test_log_preserves_indentation_in_framed_text():
    raw = "│ Result       │\r\n│   nested     │\r\n│     item     │"
    assert _clean_terminal_log(raw) == "Result\n  nested\n    item"
