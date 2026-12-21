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
        "⠇ Reading file...",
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
