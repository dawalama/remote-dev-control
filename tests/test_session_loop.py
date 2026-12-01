"""Tests for the Autonomous Verify-and-Retry Loop (L1-L3) in session_loop.py."""

from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import patch

import pytest

from remote_dev_ctrl.server.channel_manager import get_channel_manager
from remote_dev_ctrl.server.config import Config, KnowledgeConfig
from remote_dev_ctrl.server.conversation import init_conversation_schema
from remote_dev_ctrl.server.db.connection import get_db_manager
from remote_dev_ctrl.server.db.models import ChannelType, Collection, Project
from remote_dev_ctrl.server.db.repositories import get_collection_repo, get_project_repo
from remote_dev_ctrl.server.knowledge_bridge import compile_knowledge_claim, get_compiled_knowledge_state
from remote_dev_ctrl.server.session_loop import (
    effective_session_path,
    handle_agent_turn_completed,
    loop_acceptance_block,
    run_verification_sync,
)
from remote_dev_ctrl.server.session_manager import SessionStatus, get_session_manager


@pytest.fixture()
def loop_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_mgr = get_db_manager()
    k_root = tmp_path / "knowledge"
    monkeypatch.setattr(
        Config,
        "load",
        classmethod(lambda cls, path=None: Config(knowledge=KnowledgeConfig(enabled=True, root=k_root))),
    )

    with db_mgr.transaction("rdc") as db:
        db.execute("DELETE FROM channel_projects")
        db.execute("DELETE FROM sessions")
        db.execute("DELETE FROM channels WHERE id != 'ch-system'")
        db.execute("DELETE FROM projects")
        db.execute("DELETE FROM collections WHERE id != 'general'")

    c_repo = get_collection_repo()
    p_repo = get_project_repo()
    ch_mgr = get_channel_manager()
    s_mgr = get_session_manager()
    init_conversation_schema()

    coll = c_repo.create(Collection(id="coll-loop", name="LoopTest", role="client"))
    proj_dir = tmp_path / "repo"
    proj_dir.mkdir(parents=True, exist_ok=True)
    wt_dir = tmp_path / "worktree"
    wt_dir.mkdir(parents=True, exist_ok=True)
    (wt_dir / "marker.txt").write_text("in-worktree", encoding="utf-8")

    proj = p_repo.create(
        Project(
            id="p-loop-1",
            name="loop-app",
            path=str(proj_dir),
            collection_id=coll.id,
            config={
                "profile": {
                    "test_command": "python3 -c \"import pathlib, sys; sys.exit(0 if pathlib.Path('marker.txt').exists() else 1)\""
                }
            },
        )
    )
    ch = ch_mgr.create_channel(
        name="ch-loop",
        type=ChannelType.PROJECT,
        collection_id=coll.id,
        project_ids=[proj.id],
    )
    return {
        "tmp_path": tmp_path,
        "coll": coll,
        "proj": proj,
        "proj_dir": proj_dir,
        "wt_dir": wt_dir,
        "ch": ch,
        "s_mgr": s_mgr,
    }


def test_verification_runs_in_session_worktree_path(loop_env):
    s_mgr = loop_env["s_mgr"]
    proj = loop_env["proj"]
    ch = loop_env["ch"]
    wt_dir = loop_env["wt_dir"]

    # marker.txt only exists in wt_dir, NOT in proj_dir
    sess = s_mgr.create_session(
        channel_id=ch.id,
        project=proj.name,
        description="Verify inside isolated worktree",
        agent_provider="diagnostic",
        worktree_mode="isolated",
        worktree_path=str(wt_dir),
    )

    assert effective_session_path(sess) == wt_dir.resolve()
    res = run_verification_sync(sess)
    assert res["data"]["exit_code"] == 0
    assert res["data"]["cwd"] == str(wt_dir.resolve())


def test_loop_retries_with_feedback_and_proven_patterns_then_succeeds(loop_env):
    s_mgr = loop_env["s_mgr"]
    coll = loop_env["coll"]
    proj = loop_env["proj"]
    ch = loop_env["ch"]
    wt_dir = loop_env["wt_dir"]

    # Seed a Proven Pattern ("The Line Ahead") in the project's compiled state
    compile_knowledge_claim(
        coll.id,
        statement="Always use _session_effective_path(session) so isolated worktrees are respected.",
        pillar="pattern",
        entity="dawa",
        stance="proven",
        topic="worktree-path-resolution",
        project=proj.name,
    )

    # Script that fails when fail_flag.txt exists, passes when removed
    flag_file = wt_dir / "fail_flag.txt"
    flag_file.write_text("1", encoding="utf-8")

    sess = s_mgr.create_session(
        channel_id=ch.id,
        project=proj.name,
        description="Fix worktree path resolution",
        agent_provider="diagnostic",
        worktree_mode="isolated",
        worktree_path=str(wt_dir),
        metadata={
            "supervised": True,
            "verification_command": "python3 -c \"import pathlib, sys; assert not pathlib.Path('fail_flag.txt').exists(), 'AssertionError: expected worktree path, got root'\"",
            "loop": {"round": 1, "max_rounds": 3},
        },
    )

    captured_instructions: list[str] = []

    def _fake_instruct(session_id: str, instruction: str):
        captured_instructions.append(instruction)
        return {"success": True, "session_id": session_id, "instruction": instruction}

    # Round 1: fails verification -> triggers automatic retry with feedback + proven pattern
    with patch("remote_dev_ctrl.server.session_controls.instruct_session", side_effect=_fake_instruct):
        r1 = asyncio.run(handle_agent_turn_completed(sess, "Initial attempt", agent_exit_code=0))

    assert r1["action"] == "retry"
    assert r1["round"] == 2
    assert len(captured_instructions) == 1
    assert "[RDC Verify Loop — Round 2/3]" in captured_instructions[0]
    assert "AssertionError: expected worktree path, got root" in captured_instructions[0]
    assert "Proven Patterns to follow (The Line Ahead):" in captured_instructions[0]
    assert "_session_effective_path" in captured_instructions[0]

    state_after_r1 = get_compiled_knowledge_state(coll.id, project=proj.name)
    dead_ends = [c for c in state_after_r1["claims"] if c["stance"] == "dead_end"]
    assert dead_ends == []

    # Round 2: agent fixes the issue (removes fail_flag.txt) -> verification passes!
    flag_file.unlink()
    r2 = asyncio.run(handle_agent_turn_completed(sess, "Fixed worktree path resolution", agent_exit_code=0))

    assert r2["action"] == "finish"
    assert r2["end_status"] == SessionStatus.VERIFYING
    assert r2["loop"]["status"] == "passed"
    assert r2["loop"]["exit_reason"] == "success"
    assert r2["loop"]["round"] == 2
    assert "✓ Verified" in r2["summary"]


def test_loop_exits_early_on_stall_when_same_error_repeats(loop_env):
    s_mgr = loop_env["s_mgr"]
    proj = loop_env["proj"]
    ch = loop_env["ch"]
    wt_dir = loop_env["wt_dir"]

    sess = s_mgr.create_session(
        channel_id=ch.id,
        project=proj.name,
        description="Fix broken import",
        agent_provider="diagnostic",
        worktree_mode="isolated",
        worktree_path=str(wt_dir),
        metadata={
            "supervised": True,
            "verification_command": "python3 -c \"import sys; sys.stderr.write('FAIL: identical error on line 42\\n'); sys.exit(1)\"",
            "loop": {"round": 1, "max_rounds": 4},
        },
    )

    with patch("remote_dev_ctrl.server.session_controls.instruct_session", return_value={"success": True}):
        r1 = asyncio.run(handle_agent_turn_completed(sess, "Attempt 1", agent_exit_code=0))
    assert r1["action"] == "retry"
    assert r1["round"] == 2

    # Round 2 produces the exact same error signature -> must exit with 'stall' instead of retrying Round 3!
    with patch("remote_dev_ctrl.server.session_controls.instruct_session", return_value={"success": True}) as mock_inst:
        r2 = asyncio.run(handle_agent_turn_completed(sess, "Attempt 2", agent_exit_code=0))
        assert not mock_inst.called

    assert r2["action"] == "finish"
    assert r2["end_status"] == SessionStatus.VERIFYING
    assert r2["loop"]["status"] == "stalled"
    assert r2["loop"]["exit_reason"] == "stall"
    assert r2["loop"]["round"] == 2
    assert "Stalled on round 2/4" in (sess.blocker or "")
    assert loop_acceptance_block(sess) == "verification stall"


def test_loop_budget_exit_is_blocked_from_one_click_accept(loop_env):
    s_mgr = loop_env["s_mgr"]
    proj = loop_env["proj"]
    ch = loop_env["ch"]
    wt_dir = loop_env["wt_dir"]
    sess = s_mgr.create_session(
        channel_id=ch.id,
        project=proj.name,
        description="Budget one round",
        agent_provider="diagnostic",
        worktree_mode="isolated",
        worktree_path=str(wt_dir),
        metadata={
            "supervised": True,
            "verification_command": "python3 -c \"import sys; sys.exit(1)\"",
            "loop": {"round": 1, "max_rounds": 1},
        },
    )
    with patch("remote_dev_ctrl.server.session_controls.instruct_session", return_value={"success": True}) as mock_inst:
        result = asyncio.run(handle_agent_turn_completed(sess, "Attempt", agent_exit_code=0))
        assert not mock_inst.called
    assert result["action"] == "finish"
    assert result["end_status"] == SessionStatus.VERIFYING
    assert result["loop"]["status"] == "budget_exhausted"
    assert result["loop"]["exit_reason"] == "budget"
    assert loop_acceptance_block(sess) == "verification budget"


def test_loop_skips_when_worktree_has_no_node_modules(loop_env):
    s_mgr = loop_env["s_mgr"]
    coll = loop_env["coll"]
    proj = loop_env["proj"]
    ch = loop_env["ch"]
    wt_dir = loop_env["wt_dir"]
    (wt_dir / "package.json").write_text("{}", encoding="utf-8")
    sess = s_mgr.create_session(
        channel_id=ch.id,
        project=proj.name,
        description="Needs a runtime",
        agent_provider="diagnostic",
        worktree_mode="isolated",
        worktree_path=str(wt_dir),
        metadata={
            "supervised": True,
            "verification_command": "npm test",
            "loop": {"round": 1, "max_rounds": 3},
        },
    )
    with patch("remote_dev_ctrl.server.session_controls.instruct_session") as mock_inst:
        result = asyncio.run(handle_agent_turn_completed(sess, "Attempt", agent_exit_code=0))
        assert not mock_inst.called
    assert result["action"] == "finish"
    assert result["end_status"] == SessionStatus.VERIFYING
    assert result["loop"]["status"] == "unverified"
    assert result["loop"]["exit_reason"] == "runtime"
    assert "node_modules" in (sess.blocker or "")
    state = get_compiled_knowledge_state(coll.id, project=proj.name)
    assert [c for c in state["claims"] if c["stance"] == "dead_end"] == []
    assert loop_acceptance_block(sess) == "verification runtime"


def test_verification_scrubs_output_and_passes_only_the_command_criterion(loop_env):
    s_mgr = loop_env["s_mgr"]
    proj = loop_env["proj"]
    ch = loop_env["ch"]
    wt_dir = loop_env["wt_dir"]
    command = "python3 -c \"print('sk-' + ('a' * 24))\""
    sess = s_mgr.create_session(
        channel_id=ch.id,
        project=proj.name,
        description="Scrub verification output",
        agent_provider="diagnostic",
        worktree_mode="isolated",
        worktree_path=str(wt_dir),
        acceptance_criteria=[
            "do not skip verification of auth",
            command,
        ],
        metadata={"supervised": True, "verification_command": command},
    )
    res = run_verification_sync(sess)
    stored = res["data"]["stdout"]
    assert "sk-" not in stored
    assert "[REDACTED]" in stored
    rows = s_mgr._db().execute(
        "SELECT criterion, status FROM session_criteria WHERE session_id = ? ORDER BY criterion_index",
        (sess.id,),
    ).fetchall()
    assert rows[0]["criterion"] == "do not skip verification of auth"
    assert rows[0]["status"] == "unevaluated"
    assert rows[1]["status"] == "passed"


def test_stalled_session_complete_requires_override(loop_env):
    from fastapi.testclient import TestClient

    from remote_dev_ctrl.server.app import app
    from remote_dev_ctrl.server.auth import Role, get_auth_manager

    s_mgr = loop_env["s_mgr"]
    proj = loop_env["proj"]
    ch = loop_env["ch"]
    sess = s_mgr.create_session(
        channel_id=ch.id,
        project=proj.name,
        description="Stalled goal",
        metadata={
            "supervised": True,
            "loop": {"round": 2, "max_rounds": 3, "status": "stalled", "exit_reason": "stall"},
        },
    )
    sess.status = SessionStatus.VERIFYING
    s_mgr._persist(sess)
    token, _ = get_auth_manager().create_token("loop-override-test", Role.ADMIN)
    client = TestClient(app)
    headers = {"Authorization": f"Bearer {token}"}
    accepted = client.post(f"/sessions/{sess.id}/complete", headers=headers, json={})
    assert accepted.status_code == 200
    completed = s_mgr.get(sess.id)
    assert completed.status == SessionStatus.COMPLETED
    assert any("advisory warnings" in r for r in completed.unresolved_risks)


def test_isolated_worktree_uses_project_root_venv(loop_env):
    s_mgr = loop_env["s_mgr"]
    proj = loop_env["proj"]
    proj_dir = loop_env["proj_dir"]
    wt_dir = loop_env["wt_dir"]
    ch = loop_env["ch"]

    # Create a .venv/bin executable only in proj_dir (not in wt_dir)
    venv_bin = proj_dir / ".venv" / "bin"
    venv_bin.mkdir(parents=True, exist_ok=True)
    custom_runner = venv_bin / "custom-verify-runner"
    custom_runner.write_text(
        "#!/bin/sh\npython3 -c \"import os, sys; assert 'VIRTUAL_ENV' in os.environ; sys.exit(0)\"\n",
        encoding="utf-8",
    )
    custom_runner.chmod(0o755)

    sess = s_mgr.create_session(
        channel_id=ch.id,
        project=proj.name,
        description="Worktree with root .venv",
        agent_provider="diagnostic",
        worktree_mode="isolated",
        worktree_path=str(wt_dir),
        metadata={
            "supervised": True,
            "verification_command": "custom-verify-runner",
            "loop": {"round": 1, "max_rounds": 3},
        },
    )

    res = asyncio.run(handle_agent_turn_completed(sess, "Done in worktree", agent_exit_code=0))
    assert res["action"] == "finish"
    assert res["loop"]["status"] == "passed"
    assert res["loop"]["exit_reason"] == "success"
    assert loop_acceptance_block(sess) is None


def test_loop_aborts_if_session_cancelled_during_verification(loop_env):
    s_mgr = loop_env["s_mgr"]
    proj = loop_env["proj"]
    ch = loop_env["ch"]
    wt_dir = loop_env["wt_dir"]

    sess = s_mgr.create_session(
        channel_id=ch.id,
        project=proj.name,
        description="Cancelled mid-verify",
        agent_provider="diagnostic",
        worktree_mode="isolated",
        worktree_path=str(wt_dir),
        metadata={
            "supervised": True,
            "verification_command": "python3 -c \"import sys; sys.exit(1)\"",
            "loop": {"round": 1, "max_rounds": 3},
        },
    )

    orig_run = run_verification_sync

    def _cancel_while_verifying(session_obj, *args, **kwargs):
        out = orig_run(session_obj, *args, **kwargs)
        s_mgr.update_status(session_obj.id, SessionStatus.CANCELLED)
        return out

    with (
        patch("remote_dev_ctrl.server.session_loop.run_verification_sync", side_effect=_cancel_while_verifying),
        patch("remote_dev_ctrl.server.session_controls.instruct_session") as mock_inst,
    ):
        res = asyncio.run(handle_agent_turn_completed(sess, "Attempt 1", agent_exit_code=0))
        assert not mock_inst.called

    assert res["action"] == "aborted"
    assert s_mgr.get(sess.id).status == SessionStatus.CANCELLED


def test_human_instruction_resets_loop_and_manual_verify_clears_block(loop_env):
    from fastapi.testclient import TestClient

    from remote_dev_ctrl.server.app import app
    from remote_dev_ctrl.server.auth import Role, get_auth_manager
    from remote_dev_ctrl.server.session_controls import instruct_session

    s_mgr = loop_env["s_mgr"]
    proj = loop_env["proj"]
    ch = loop_env["ch"]
    wt_dir = loop_env["wt_dir"]

    sess = s_mgr.create_session(
        channel_id=ch.id,
        project=proj.name,
        description="Stalled then guided",
        agent_provider="diagnostic",
        worktree_mode="isolated",
        worktree_path=str(wt_dir),
        metadata={
            "supervised": True,
            "verification_command": "python3 -c \"import sys; sys.exit(0)\"",
            "loop": {
                "round": 3,
                "max_rounds": 3,
                "status": "budget_exhausted",
                "exit_reason": "budget",
                "history": [{"round": 3, "exit_code": 1, "signature": "sig-abc"}],
            },
        },
    )
    sess.status = SessionStatus.VERIFYING
    sess.blocker = "Verification failed after 3/3 rounds"
    s_mgr._persist(sess)

    # 1. Human follow-up instruction resets round to 1 and clears blocker
    with patch("remote_dev_ctrl.server.supervised_sessions.start_supervised_session", return_value={"success": True}):
        instruct_session(sess.id, "Try fixing the edge case in parser.py")

    reloaded = s_mgr.get(sess.id)
    assert reloaded.metadata["loop"]["round"] == 1
    assert reloaded.metadata["loop"]["status"] == "running"
    assert reloaded.metadata["loop"]["exit_reason"] is None
    assert reloaded.metadata["loop"]["history"] == []
    assert reloaded.blocker is None

    # 2. Manual verification pass via endpoint clears a stalled/runtime loop block
    reloaded.status = SessionStatus.VERIFYING
    reloaded.metadata["loop"] = {"round": 2, "max_rounds": 3, "status": "stalled", "exit_reason": "stall"}
    reloaded.blocker = "Stalled on round 2/3"
    s_mgr._persist(reloaded)
    assert loop_acceptance_block(s_mgr.get(sess.id)) == "verification stall"

    token, _ = get_auth_manager().create_token("manual-verify-test", Role.ADMIN)
    client = TestClient(app)
    headers = {"Authorization": f"Bearer {token}"}
    v_resp = client.post(f"/sessions/{sess.id}/evidence/verification", headers=headers, json={})
    assert v_resp.status_code == 200
    assert v_resp.json()["data"]["exit_code"] == 0

    after_verify = s_mgr.get(sess.id)
    assert after_verify.metadata["loop"]["status"] == "passed"
    assert after_verify.metadata["loop"]["exit_reason"] == "success"
    assert after_verify.blocker is None
    assert loop_acceptance_block(after_verify) is None


def test_round2_monitor_starts_from_worker_thread_and_survives_rollover(loop_env, monkeypatch):
    """Round 2+ runs instruct_session inside asyncio.to_thread and reuses terminal_id.

    Verify that:
    1. _start_terminal_monitor schedules the Round 2 monitor onto the main loop
       even when called from a worker thread (no running loop on that thread).
    2. Round 1's monitor cleanup does NOT clobber Round 2's monitor entry when
       both rounds reuse the same terminal_id.
    3. _monitor_terminal still detects __RDC_EXIT:0 after ring-buffer rollover
       (_output_buffer stays capped at _buffer_max while _total_bytes grows).
    """
    from remote_dev_ctrl.server.terminal import TerminalSession, TerminalStatus, get_terminal_manager

    s_mgr = loop_env["s_mgr"]
    proj = loop_env["proj"]
    ch = loop_env["ch"]
    wt_dir = loop_env["wt_dir"]
    tm = get_terminal_manager()

    sess = s_mgr.create_session(
        channel_id=ch.id,
        project=proj.name,
        description="Verify multi-round monitor scheduling",
        agent_provider="diagnostic",
        worktree_mode="isolated",
        worktree_path=str(wt_dir),
        status=SessionStatus.RUNNING,
        metadata={"supervised": True},
    )

    real_sleep = asyncio.sleep
    monkeypatch.setattr(
        "remote_dev_ctrl.server.session_manager.asyncio.sleep",
        lambda _delay: real_sleep(0.01),
    )

    term_id = "term-reused-round"
    finished_rounds: list[int] = []

    async def _run():
        loop = asyncio.get_running_loop()
        s_mgr.set_loop(loop)
        tm.set_loop(loop)

        # Round 1 terminal with rolled-over buffer (_buffer_max = 64 bytes)
        term1 = TerminalSession(
            id=term_id,
            project=proj.name,
            command="echo round1",
            cwd=str(wt_dir),
            status=TerminalStatus.RUNNING,
            _buffer_max=64,
        )
        tm._sessions[term_id] = term1

        round2_term = TerminalSession(
            id=term_id,
            project=proj.name,
            command="echo round2",
            cwd=str(wt_dir),
            status=TerminalStatus.RUNNING,
            _buffer_max=64,
        )

        async def _fake_finish_or_loop(session, cm, *, exit_code, default_content, stream_report=None):
            round_num = len(finished_rounds) + 1
            finished_rounds.append(round_num)
            if round_num == 1:
                # Simulate session_loop.py launching Round 2 inside asyncio.to_thread
                def _worker_launch_round2():
                    tm._sessions[term_id] = round2_term
                    s_mgr.link_terminal(session.id, term_id)

                await asyncio.to_thread(_worker_launch_round2)
                # Give call_soon_threadsafe a turn to schedule Round 2's monitor
                await real_sleep(0.02)
            else:
                s_mgr.update_status(session.id, SessionStatus.VERIFYING, output_summary="Round 2 done")

        monkeypatch.setattr(s_mgr, "_finish_or_loop_turn", _fake_finish_or_loop)

        # Start Round 1 monitor on main loop
        s_mgr.link_terminal(sess.id, term_id)
        await real_sleep(0.03)

        # Fill Round 1 buffer past _buffer_max so it rolls over, then emit __RDC_EXIT:0
        chunk1 = b"x" * 64
        term1._output_buffer.extend(chunk1)
        term1._total_bytes += len(chunk1)
        await real_sleep(0.03)

        chunk2 = b"y" * 40 + b"\n__RDC_EXIT:0\n"
        term1._output_buffer.extend(chunk2)
        term1._total_bytes += len(chunk2)
        term1._output_buffer = term1._output_buffer[-term1._buffer_max:]

        # Wait for Round 1 to finish and schedule Round 2 monitor
        for _ in range(50):
            if len(finished_rounds) >= 1 and f"{sess.id}:{term_id}" in s_mgr._monitors:
                break
            await real_sleep(0.02)

        assert finished_rounds == [1]
        assert f"{sess.id}:{term_id}" in s_mgr._monitors

        # Emit Round 2 exit signal — Round 2 monitor must observe it and finish!
        r2_out = b"round 2 fixed\n__RDC_EXIT:0\n"
        round2_term._output_buffer.extend(r2_out)
        round2_term._total_bytes += len(r2_out)

        for _ in range(50):
            if len(finished_rounds) >= 2:
                break
            await real_sleep(0.02)

        assert finished_rounds == [1, 2]
        assert s_mgr.get(sess.id).status == SessionStatus.VERIFYING
        tm._sessions.pop(term_id, None)

    asyncio.run(_run())


def test_worktree_node_runner_preflight_and_non_retryable_auth_error(loop_env, tmp_path):
    """Category 3: npx/project-local node binaries require worktree node_modules, and auth errors fail fast."""
    from remote_dev_ctrl.server.session_loop import (
        detect_non_retryable_agent_error,
        verification_runtime_blocker,
    )

    project_root = tmp_path / "node_proj"
    (project_root / "node_modules" / ".bin").mkdir(parents=True)
    (project_root / "node_modules" / ".bin" / "custom-runner").write_text("#!/bin/sh\n", encoding="utf-8")

    wt = tmp_path / "node_wt"
    wt.mkdir()
    (wt / "package.json").write_text('{"name":"demo"}', encoding="utf-8")

    # Both npx and project-local node_modules/.bin executables must be blocked when worktree lacks node_modules
    assert verification_runtime_blocker("npx vitest", wt, project_root) is not None
    assert verification_runtime_blocker("vitest run", wt, project_root) is not None
    assert verification_runtime_blocker("custom-runner --check", wt, project_root) is not None

    # Auth/token expiration errors must fail fast without burning verify/retry rounds
    assert detect_non_retryable_agent_error(
        '{"type":"error","message":"Your access token could not be refreshed. Please log out and sign in again."}'
    ) is not None

    s_mgr = loop_env["s_mgr"]
    proj = loop_env["proj"]
    ch = loop_env["ch"]
    wt_dir = loop_env["wt_dir"]
    sess = s_mgr.create_session(
        channel_id=ch.id,
        project=proj.name,
        description="Auth expired run",
        agent_provider="codex",
        worktree_mode="isolated",
        worktree_path=str(wt_dir),
        metadata={
            "supervised": True,
            "verification_command": "python3 -c \"import sys; sys.exit(1)\"",
            "loop": {"round": 1, "max_rounds": 3},
        },
    )
    with patch("remote_dev_ctrl.server.session_controls.instruct_session") as mock_inst:
        res = asyncio.run(
            handle_agent_turn_completed(
                sess,
                "Failed to refresh token: Your access token could not be refreshed. Please log out and sign in again.",
                agent_exit_code=1,
            )
        )
        assert not mock_inst.called

    assert res["action"] == "finish"
    assert res["end_status"] == SessionStatus.FAILED
    assert res["loop"]["exit_reason"] == "agent_auth"
    assert "authentication" in (sess.blocker or "").lower()


def test_api_route_permission_coverage_and_public_metadata():
    """Category 2: Prevent new route prefixes from silently falling through to admin-only SYSTEM_CONTROL."""
    from fastapi.testclient import TestClient
    from remote_dev_ctrl.server.app import app
    from remote_dev_ctrl.server.auth import Permission
    from remote_dev_ctrl.server.middleware import get_required_permission, is_public_path

    # Explicitly admin-only prefixes allowed to require SYSTEM_CONTROL
    allowed_system_control_prefixes = {"admin", "system", "docs", "openapi.json", "redoc", "caddy", "workers"}

    for route in app.routes:
        path = getattr(route, "path", None)
        methods = getattr(route, "methods", None) or set()
        if not path or path == "/{path:path}" or is_public_path(path):
            continue
        seg = path.strip("/").split("/", 1)[0]
        for method in methods - {"HEAD", "OPTIONS"}:
            perm = get_required_permission(method, path)
            if perm == Permission.SYSTEM_CONTROL:
                assert seg in allowed_system_control_prefixes, (
                    f"{method} {path} unexpectedly fell through to SYSTEM_CONTROL (breaks operator devices)"
                )

    assert get_required_permission("GET", "/herd/agents") == Permission.SESSIONS_READ
    assert get_required_permission("POST", "/herd/agents") == Permission.SESSIONS_CONTROL
    assert get_required_permission("GET", "/caddy/status") == Permission.SETTINGS_READ
    assert is_public_path("/apple-touch-icon.png")
    assert is_public_path("/apple-touch-icon-precomposed.png")

    client = TestClient(app)
    head_resp = client.head("/")
    assert head_resp.status_code in (200, 404)  # 404 only if dist missing, never 405


def test_pty_relay_fast_exit_preserves_socket_and_output(tmp_path):
    """Category 4: PtyRelay binds sockets before spawning child and holds sockets open for fast exits."""
    from remote_dev_ctrl.server.pty_relay import PtyRelay

    relay = PtyRelay(
        name="rdc-fast-test",
        cmd="exit 1",
        cwd=str(tmp_path),
        cols=80,
        rows=24,
        socket_dir=str(tmp_path),
    )

    order: list[str] = []
    relay._cleanup_stale_sockets = lambda: order.append("cleanup")
    relay._bind_sockets = lambda: order.append("bind")
    relay._write_pid_file = lambda: order.append("pid")
    relay._install_signals = lambda: order.append("signals")
    relay._spawn_child = lambda: order.append("spawn")
    relay._event_loop = lambda: order.append("loop")
    relay.start()

    # Sockets MUST be bound before the child is spawned so fast-exiting commands cannot race startup
    assert order.index("bind") < order.index("spawn") < order.index("loop")

    # Fast-exiting child before any client connects must NOT immediately terminate the relay
    relay2 = PtyRelay(
        name="rdc-fast-grace",
        cmd="exit 1",
        cwd=str(tmp_path),
        cols=80,
        rows=24,
        socket_dir=str(tmp_path),
    )
    relay2._child_alive = False
    relay2._client_ever_connected = False
    ticks = {"n": 0}

    def _fake_select(timeout=1.0):
        ticks["n"] += 1
        if ticks["n"] == 2:
            # Simulate server connecting on tick 2
            relay2._client_ever_connected = True
        return []

    relay2.sel.select = _fake_select
    relay2._drain_pty = lambda: None
    relay2._cleanup = lambda: None
    relay2._event_loop()

    # Loop stayed alive on tick 1 (waiting for client) and exited cleanly once client connected on tick 2
    assert ticks["n"] == 2


def test_advisory_and_no_check_goals_default_to_single_pass(loop_env):
    """Advisory goals skip repo test_command by default and no-check goals always resolve to 1 pass."""
    from remote_dev_ctrl.server.session_loop import resolve_max_rounds, resolve_verification_command

    s_mgr = loop_env["s_mgr"]
    proj = loop_env["proj"]
    ch = loop_env["ch"]
    wt_dir = loop_env["wt_dir"]

    # Advisory goal (e.g. Plan / Review / Audit) on a coding project with test_command configured
    advisory = s_mgr.create_session(
        channel_id=ch.id,
        project=proj.name,
        description="Plan architecture options",
        agent_provider="diagnostic",
        worktree_mode="isolated",
        worktree_path=str(wt_dir),
        metadata={"supervised": True, "review_mode": "advisory", "recipe_id": "design-plan"},
    )
    assert resolve_verification_command(advisory) is None
    assert resolve_max_rounds(advisory, has_verification_command=False) == 1

    # Explicit session-level verification_command still works even on advisory goals
    advisory_explicit = s_mgr.create_session(
        channel_id=ch.id,
        project=proj.name,
        description="Audit with explicit check",
        agent_provider="diagnostic",
        worktree_mode="isolated",
        worktree_path=str(wt_dir),
        metadata={
            "supervised": True,
            "review_mode": "advisory",
            "verification_command": "pytest -q",
        },
    )
    assert resolve_verification_command(advisory_explicit) == "pytest -q"

    # Even if metadata had max_rounds=3, a goal with no verification command never loops
    no_check = s_mgr.create_session(
        channel_id=ch.id,
        project=proj.name,
        description="Write a blog post",
        agent_provider="diagnostic",
        worktree_mode="direct",
        metadata={"supervised": True, "max_rounds": 3},
    )
    assert resolve_max_rounds(no_check, has_verification_command=False) == 1


def test_port_set_and_project_actions_stay_in_sync(loop_env):
    """Saving a port via /ports/set or /projects/{name}/actions updates the live action & command."""
    from fastapi.testclient import TestClient
    from remote_dev_ctrl.server import app as app_mod
    from remote_dev_ctrl.server.app import app
    from remote_dev_ctrl.server.auth import Role, get_auth_manager
    from remote_dev_ctrl.server.db.repositories import EventRepository, ProjectRepository
    from remote_dev_ctrl.server.processes import get_process_manager

    app_mod.project_repo = ProjectRepository()
    app_mod.event_repo = EventRepository()
    proj = loop_env["proj"]
    pm = get_process_manager()
    app_mod.process_manager = pm
    token, _ = get_auth_manager().create_token("port-sync-test", Role.ADMIN)
    headers = {"Authorization": f"Bearer {token}"}
    client = TestClient(app)

    # 1. Save action via PUT /projects/{name}/actions
    save_resp = client.put(
        f"/projects/{proj.name}/actions",
        headers=headers,
        json=[
            {
                "name": "Web Dev",
                "command": "npx vite --port=5173",
                "port": 5173,
                "kind": "service",
                "discovered_by": "manual",
            }
        ],
    )
    assert save_resp.status_code == 200
    action = pm.find_action(proj.name, "Web Dev")
    assert action is not None
    assert action.port == 5173

    # 2. Update port via POST /ports/set -> must sync immediately into ProcessManager + command
    set_resp = client.post(
        "/ports/set?force=true",
        headers=headers,
        json={"project": proj.name, "service": "Web Dev", "port": 5199},
    )
    assert set_resp.status_code == 200
    assert set_resp.json()["action_updated"] is True
    updated = pm.find_action(proj.name, "Web Dev")
    assert updated is not None
    assert updated.port == 5199
    assert "--port 5199" in updated.command

    # 3. GET /ports reflects the live action port
    ports_resp = client.get(f"/ports?project={proj.name}", headers=headers)
    assert ports_resp.status_code == 200
    matches = [p for p in ports_resp.json() if p["project"] == proj.name and p["service"] == "Web Dev"]
    assert len(matches) == 1
    assert matches[0]["port"] == 5199

    # 4. Updating port in PUT /projects/{name}/actions rewrites embedded port flag too
    save2 = client.put(
        f"/projects/{proj.name}/actions",
        headers=headers,
        json=[
            {
                "name": "Web Dev",
                "command": updated.command,
                "port": 5210,
                "kind": "service",
                "discovered_by": "manual",
            }
        ],
    )
    assert save2.status_code == 200
    updated2 = pm.find_action(proj.name, "Web Dev")
    assert updated2 is not None
    assert updated2.port == 5210
    assert "--port 5210" in updated2.command


def test_scaffold_escapes_multiline_description_and_generates_valid_configs(tmp_path):
    """Bootstrapped projects with multi-line/quoted descriptions must produce valid TOML, JSON, and Vite config."""
    import json
    import tomllib
    from remote_dev_ctrl.scaffold import (
        create_express_backend,
        create_fastapi_backend,
        create_react_frontend,
    )

    tricky_desc = 'Line 1 with "quotes" and\n\nLine 2 about swimming apps.'

    py_dir = tmp_path / "py-app"
    py_dir.mkdir()
    create_fastapi_backend(py_dir, "follow-my-swimmer", {"description": tricky_desc})
    parsed_toml = tomllib.loads((py_dir / "pyproject.toml").read_text(encoding="utf-8"))
    assert parsed_toml["project"]["name"] == "follow-my-swimmer"
    assert "Line 2" in parsed_toml["project"]["description"]
    assert parsed_toml["tool"]["hatch"]["build"]["targets"]["wheel"]["packages"] == ["app"]

    ex_dir = tmp_path / "ex-app"
    ex_dir.mkdir()
    create_express_backend(ex_dir, "ex-app", {"description": tricky_desc})
    parsed_json = json.loads((ex_dir / "package.json").read_text(encoding="utf-8"))
    assert "Line 2" in parsed_json["description"]

    create_react_frontend(py_dir, "follow-my-swimmer", {"type": "fullstack"})
    vite_cfg = (py_dir / "frontend" / "vite.config.js").read_text(encoding="utf-8")
    assert "process.env.PORT" in vite_cfg
    assert "process.env.VITE_API_TARGET" in vite_cfg


def test_project_control_terminal_tools_open_read_and_send():
    """Project Control can spawn a live tab, read ANSI-stripped output, and send input to its PTY."""
    from types import SimpleNamespace
    from remote_dev_ctrl.server.intent import (
        ActionExecutor,
        ORCHESTRATOR_TOOLS,
        OrchestratorContext,
        TOOLS_WITH_OUTPUT,
    )
    from remote_dev_ctrl.server.terminal import TerminalStatus

    tool_names = {t["function"]["name"] for t in ORCHESTRATOR_TOOLS}
    assert {"open_terminal", "send_to_terminal", "read_terminal_output"} <= tool_names
    assert {"open_terminal", "send_to_terminal", "read_terminal_output"} <= TOOLS_WITH_OUTPUT

    fake_session = SimpleNamespace(
        id="term-demo-1",
        project="demo",
        command="claude",
        status=TerminalStatus.RUNNING,
        _output_buffer=bytearray(b"\x1b[32mhello\x1b[0m\r\nWaiting for input > "),
    )
    written: list[tuple[str, bytes]] = []
    linked: list[tuple[str, str]] = []

    class FakeTM:
        def create(self, project, command=None, **_kwargs):
            fake_session.command = command or "/bin/zsh"
            return fake_session

        def list(self):
            return [fake_session]

        def get(self, tid):
            return fake_session if tid == fake_session.id else None

        def is_waiting_for_input(self, _tid):
            return True

        def write(self, tid, data: bytes):
            written.append((tid, data))
            return True

    class FakeCM:
        def link_terminal(self, tid, ch_id):
            linked.append((tid, ch_id))

    class FakeSM:
        async def _broadcast_state(self):
            pass

    ctx = OrchestratorContext(
        project="demo",
        projects=["demo"],
        active_workstream_id="ch-demo",
    )
    executor = ActionExecutor()

    with (
        patch("remote_dev_ctrl.server.terminal.get_terminal_manager", return_value=FakeTM()),
        patch("remote_dev_ctrl.server.channel_manager.get_channel_manager", return_value=FakeCM()),
        patch("remote_dev_ctrl.server.state_machine.get_state_machine", return_value=FakeSM()),
    ):
        opened = asyncio.run(executor.execute("open_terminal", {"project": "demo", "command": "claude"}, ctx))
        assert opened["success"] is True
        assert opened["terminal_id"] == "term-demo-1"
        assert opened["command"] == "claude"
        assert linked == [("term-demo-1", "ch-demo")]

        read_res = asyncio.run(executor.execute("read_terminal_output", {"terminal_id": "term-demo-1"}, ctx))
        assert read_res["success"] is True
        assert read_res["waiting_for_input"] is True
        assert "hello" in read_res["output"]
        assert "\x1b[" not in read_res["output"]

        sent = asyncio.run(executor.execute("send_to_terminal", {"text": "pytest -q"}, ctx))
        assert sent["success"] is True
        assert written == [("term-demo-1", b"pytest -q\r")]


def test_caddy_manager_reaps_stale_processes_and_recreates_client(tmp_path, monkeypatch):
    """CaddyManager cleans up orphaned RDC Caddy processes on start and recreates a closed HTTP client."""
    import io
    from types import SimpleNamespace
    from remote_dev_ctrl.server.caddy import CaddyManager
    from remote_dev_ctrl.server.config import CaddyConfig

    monkeypatch.setattr("remote_dev_ctrl.server.caddy.get_rdc_home", lambda: tmp_path)
    fake_bin = tmp_path / "bin" / "caddy"
    fake_bin.parent.mkdir(parents=True, exist_ok=True)
    fake_bin.write_text("#!/bin/sh\n", encoding="utf-8")
    fake_bin.chmod(0o755)

    cm = CaddyManager(CaddyConfig(enabled=True, base_domain="example.test"))

    # Simulate stale RDC caddy + unrelated user caddy with Caddyfile + unrelated python process
    fake_procs = [
        SimpleNamespace(info={"pid": 9001, "name": "caddy", "cmdline": [str(fake_bin), "run", "--config", "-"]}),
        SimpleNamespace(info={"pid": 9002, "name": "caddy", "cmdline": ["/opt/homebrew/bin/caddy", "run", "--config", "/etc/Caddyfile"]}),
        SimpleNamespace(info={"pid": 9003, "name": "python", "cmdline": ["python3", "app.py"]}),
    ]
    killed_pids: list[tuple[int, int]] = []

    def fake_kill(pid, sig):
        if sig == 0:
            raise ProcessLookupError()
        killed_pids.append((pid, sig))

    with (
        patch("psutil.process_iter", return_value=fake_procs),
        patch("os.kill", side_effect=fake_kill),
    ):
        count = cm._cleanup_stale_caddy()

    assert count == 1
    assert [p for p, _ in killed_pids] == [9001]

    # Closing the client on stop() must not break a subsequent start()
    class FakeProc:
        pid = 42424
        stdin = io.BytesIO()
        def poll(self):
            return None
        def send_signal(self, _sig):
            pass
        def wait(self, timeout=None):
            return 0

    cm._process = FakeProc()
    asyncio.run(cm.stop())
    assert cm._client.is_closed is True

    with (
        patch.object(cm, "_cleanup_stale_caddy", return_value=0),
        patch("subprocess.Popen", return_value=FakeProc()),
        patch("shutil.which", return_value=str(fake_bin)),
    ):
        ok = asyncio.run(cm.start())
    assert ok is True
    assert cm._client.is_closed is False
    assert (tmp_path / "caddy.pid").read_text(encoding="utf-8").strip() == "42424"
    asyncio.run(cm.stop())


def test_terminal_waiting_for_input_ignores_idle_prompts_and_clears_on_write():
    """Generic shell/TUI prompts must not trigger stale Needs Input; real confirmations clear on write."""
    import time
    from remote_dev_ctrl.server.terminal import TerminalManager, TerminalSession, TerminalStatus

    tm = TerminalManager()
    sess = TerminalSession(
        id="term-prompt-test",
        project="demo",
        command="agy",
        cwd="/tmp",
        status=TerminalStatus.RUNNING,
    )
    sess._last_output_at = time.monotonic() - 10.0
    tm._sessions[sess.id] = sess

    # Normal shell prompt & TUI input lines must NOT trigger Needs Input
    for benign in (
        b"user@mac:~/repo $ ",
        b"\x1b[34m> lets do both 1 and 2 ?\x1b[0m\r\n? for shortcuts",
        b"Thought for 1m 23s\r\n> ",
    ):
        sess._output_buffer = bytearray(benign)
        assert tm.is_waiting_for_input(sess.id) is False

    # Explicit confirmation prompt triggers Needs Input
    sess._output_buffer = bytearray(b"\x1b[33mDo you want to proceed? (y/n)\x1b[0m")
    assert tm.is_waiting_for_input(sess.id) is True

    # Sending user input clears Needs Input immediately
    sess._last_input_at = time.monotonic()
    assert tm.is_waiting_for_input(sess.id) is False


def test_remote_connectivity_tailscale_cloudflare_lan_and_dual_previews(tmp_path, monkeypatch):
    """rdc remote supports Tailscale Serve, Cloudflare+Caddy, and LAN, plus dual preview URLs."""
    from types import SimpleNamespace
    from remote_dev_ctrl.server import remote as remote_mod
    from remote_dev_ctrl.server.config import Config
    from remote_dev_ctrl.server.state_machine import ServerStateMachine

    monkeypatch.setattr("remote_dev_ctrl.server.config.get_rdc_home", lambda: tmp_path)
    calls: list[list[str]] = []

    def fake_run(cmd, **_kwargs):
        calls.append(cmd)
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(remote_mod.subprocess, "run", fake_run)
    monkeypatch.setattr(
        remote_mod,
        "get_tailscale_status",
        lambda: {
            "installed": True,
            "binary": "/usr/local/bin/tailscale",
            "running": True,
            "backend_state": "Running",
            "dns_name": "mac.tailnet.ts.net",
            "ips": ["100.64.0.1"],
            "serve_active": True,
        },
    )
    monkeypatch.setattr(remote_mod, "find_tailscale_bin", lambda: "/usr/local/bin/tailscale")
    monkeypatch.setattr(remote_mod, "detect_lan_ip", lambda: "192.168.1.42")

    # 1. Enable Tailscale Serve -> locks bind host to 127.0.0.1 and configures serve
    res_ts = remote_mod.enable_remote("tailscale", port=8420, previews=True)
    assert res_ts["success"] is True
    assert res_ts["url"] == "https://mac.tailnet.ts.net"
    assert res_ts["bind_host"] == "127.0.0.1"
    assert ["/usr/local/bin/tailscale", "serve", "--bg", "http://127.0.0.1:8420"] in calls

    # 2. TailscalePreviewManager exposes port via --https=<port> and enriches process state
    ts_mgr = remote_mod.TailscalePreviewManager(hostname="mac.tailnet.ts.net", binary="/usr/local/bin/tailscale")
    url = asyncio.run(ts_mgr.add_route("proc-web", 5174))
    assert url == "https://mac.tailnet.ts.net:5174"
    assert ["/usr/local/bin/tailscale", "serve", "--bg", "--https=5174", "http://127.0.0.1:5174"] in calls

    fake_proc = SimpleNamespace(
        id="proc-web",
        kind="service",
        model_dump=lambda mode="json": {"id": "proc-web", "name": "Frontend", "port": 5174},
    )
    remote_mod.set_tailscale_preview_manager(ts_mgr)
    try:
        # Tailscale-only preview URL
        with patch("remote_dev_ctrl.server.caddy.get_caddy_manager", return_value=None):
            enriched = ServerStateMachine._enrich_processes([fake_proc])
            assert enriched[0]["preview_url"] == "https://mac.tailnet.ts.net:5174"
            assert enriched[0]["tailscale_preview_url"] == "https://mac.tailnet.ts.net:5174"

        # Dual mode (Caddy + Tailscale both active): Caddy subdomain is primary, Tailscale URL also exposed
        fake_caddy = SimpleNamespace(get_preview_url=lambda _pid: "https://app-frontend.example.com")
        with patch("remote_dev_ctrl.server.caddy.get_caddy_manager", return_value=fake_caddy):
            enriched_dual = ServerStateMachine._enrich_processes([fake_proc])
            assert enriched_dual[0]["preview_url"] == "https://app-frontend.example.com"
            assert enriched_dual[0]["tailscale_preview_url"] == "https://mac.tailnet.ts.net:5174"
    finally:
        asyncio.run(ts_mgr.stop())
        remote_mod.set_tailscale_preview_manager(None)
    assert ["/usr/local/bin/tailscale", "serve", "--https=5174", "off"] in calls

    # 3. Enable LAN -> binds 0.0.0.0; Disable -> resets Tailscale Serve & locks back to 127.0.0.1
    res_lan = remote_mod.enable_remote("lan", port=8420)
    assert res_lan["success"] is True
    assert res_lan["bind_host"] == "0.0.0.0"
    assert res_lan["url"] == "http://192.168.1.42:8420"

    res_off = remote_mod.disable_remote()
    assert res_off["success"] is True
    assert res_off["provider"] == "local"
    assert res_off["bind_host"] == "127.0.0.1"
    loaded = Config.load()
    assert loaded.remote.provider == "local"
    assert loaded.server.host == "127.0.0.1"

    # 4. Cloudflare mode keeps bind_host locked to 127.0.0.1 and preserves Caddy settings
    res_cf = remote_mod.enable_remote("cloudflare", port=8420, base_domain="example.com", rdc_domain="rdc.example.com")
    assert res_cf["success"] is True
    assert res_cf["bind_host"] == "127.0.0.1"
    assert res_cf["url"] == "https://rdc.example.com"
    loaded_cf = Config.load()
    assert loaded_cf.remote.provider == "cloudflare"
    assert loaded_cf.caddy.enabled is True
