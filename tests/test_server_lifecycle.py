"""Exercise the real FastAPI startup and shutdown lifecycle in isolation."""

from fastapi.testclient import TestClient

from remote_dev_ctrl.server.app import app
from remote_dev_ctrl.server.auth import Role, get_auth_manager


def test_server_lifecycle_and_authenticated_session_surface():
    token, _ = get_auth_manager().create_token("lifecycle-test", Role.ADMIN)
    headers = {"Authorization": f"Bearer {token}"}

    with TestClient(app) as client:
        health = client.get("/health")
        assert health.status_code == 200

        identity = client.get("/auth/me", headers=headers)
        assert identity.status_code == 200
        assert identity.json()["role"] == "admin"

        sessions = client.get("/sessions", headers=headers)
        assert sessions.status_code == 200


def test_viewer_state_socket_uses_ticket_and_rejects_control_messages():
    token, _ = get_auth_manager().create_token("lifecycle-viewer", Role.VIEWER)
    headers = {"Authorization": f"Bearer {token}"}

    with TestClient(app) as client:
        ticket_response = client.post(
            "/auth/ws-ticket", headers=headers, json={"path": "/ws/state"}
        )
        assert ticket_response.status_code == 200
        ticket = ticket_response.json()["ticket"]

        with client.websocket_connect(f"/ws/state?ticket={ticket}") as socket:

            def receive_type(expected: str):
                for _ in range(5):
                    message = socket.receive_json()
                    if message["type"] == expected:
                        return message
                raise AssertionError(f"Did not receive {expected}")

            initial = socket.receive_json()
            assert initial["type"] == "state"
            socket.send_json(
                {"type": "register", "client_id": "viewer-test", "client_name": "Viewer"}
            )
            receive_type("registered")
            socket.send_json({"type": "client_action", "data": {"action": "restart_server"}})
            denied = receive_type("error")
            assert "state.control" in denied["data"]["message"]


def test_server_restart_pkill_patterns_never_match_pty_relay():
    """Regression: `rdc server restart` pkill regexes must never match pty_relay.py processes."""
    import re
    from pathlib import Path

    cli_src = (Path(__file__).parent.parent / "src" / "remote_dev_ctrl" / "cli.py").read_text()
    patterns = re.findall(r'\["pkill",[^\]]*?"-f",\s*r?"([^"]+)"\]', cli_src)
    assert len(patterns) >= 2

    relay_cmd = (
        "/Users/dawa/remote-dev-control/.venv/bin/python3 "
        "/Users/dawa/remote-dev-control/src/remote_dev_ctrl/server/pty_relay.py "
        "--name rdc-Youth-Soccer-intel --cmd agy"
    )
    uvicorn_cmd = (
        "/Users/dawa/remote-dev-control/.venv/bin/python3 -m uvicorn "
        "remote_dev_ctrl.server.app:app --host 0.0.0.0 --port 8420 --reload"
    )
    module_cmd = "/Users/dawa/remote-dev-control/.venv/bin/python3 -m remote_dev_ctrl.server"

    for pat in patterns:
        assert not re.search(pat, relay_cmd), f"pkill pattern {pat!r} wrongly matches pty_relay.py!"

    assert any(re.search(pat, uvicorn_cmd) for pat in patterns)
    assert any(re.search(pat, module_cmd) for pat in patterns)


def test_terminal_resize_mobile_to_desktop_and_snapshot_filtering():
    """Switching from a narrow mobile client to a wide desktop client resizes PTY and skips stale mobile snapshots."""
    from remote_dev_ctrl.server.terminal import TerminalManager, TerminalSession, TerminalStatus

    tm = TerminalManager()
    resizes: list[tuple[int, int, bool]] = []

    sess = TerminalSession(
        id="term-demo",
        project="demo",
        command="agy",
        cwd="/tmp",
        cols=48,
        rows=30,
        status=TerminalStatus.RUNNING,
    )
    sess.fd = 99
    tm._sessions["term-demo"] = sess

    def fake_resize(session_id: str, cols: int, rows: int, force: bool = False) -> bool:
        resizes.append((cols, rows, force))
        sess.cols = cols
        sess.rows = rows
        return True

    tm._resize_pty = fake_resize  # type: ignore[method-assign]

    # 1. Mobile connects at 48x30 and stores a narrow 48x30 snapshot
    tm.resize("term-demo", 48, 30, client_id="mobile-1")
    tm.store_snapshot("term-demo", cols=48, rows=30, data="MOBILE-48-COL-FRAME")
    assert (sess.cols, sess.rows) == (48, 30)

    # 2. Desktop connects at 140x40 while mobile is still connected (handshake defers resize until on_output)
    tm.resize("term-demo", 140, 40, client_id="desktop-1", apply_resize=False)
    # Narrow 48x30 mobile snapshot must NOT be replayed onto wide 140x40 desktop
    assert tm.get_best_snapshot("term-demo", 140, 40) is None
    # Nearby mobile snapshot (e.g. 50x30) IS still compatible for mobile
    assert tm.get_best_snapshot("term-demo", 50, 30) == "MOBILE-48-COL-FRAME"

    # 3. redraw_for_client transitions PTY cleanly from 48x30 -> 140x40 with a single genuine resize
    resizes.clear()
    tm.redraw_for_client("term-demo", "desktop-1")
    assert resizes == [(140, 40, True)]
    assert (sess.cols, sess.rows) == (140, 40)

    # 4. Subsequent desktop layout settle resize (148x42) ALSO resizes PTY even with mobile still connected
    resizes.clear()
    tm.resize("term-demo", 148, 42, client_id="desktop-1")
    assert resizes == [(148, 42, False)]
    assert (sess.cols, sess.rows) == (148, 42)

    # 5. When desktop disconnects, remaining mobile client gets its 48x30 size restored
    resizes.clear()
    tm.unregister_client("term-demo", "desktop-1")
    assert resizes == [(48, 30, False)]
    assert (sess.cols, sess.rows) == (48, 30)


def test_pty_relay_delivers_sigwinch_to_child_on_resize(tmp_path):
    """Regression (macOS/BSD): pty_relay must acquire TIOCSCTTY and deliver SIGWINCH on resize."""
    import json
    import sys
    import time

    from remote_dev_ctrl.server.pty_relay import PtyRelay

    marker = tmp_path / "sigwinch_out.txt"
    child_py = tmp_path / "child.py"
    child_py.write_text(
        "import os, signal, sys, time\n"
        f"marker = {str(marker)!r}\n"
        "def on_winch(signum, frame):\n"
        "    sz = os.get_terminal_size()\n"
        "    with open(marker, 'w') as f:\n"
        "        f.write(f'{sz.columns}x{sz.lines}')\n"
        "signal.signal(signal.SIGWINCH, on_winch)\n"
        "print('READY', flush=True)\n"
        "time.sleep(5)\n"
    )

    class _DummyConn:
        def __init__(self):
            self.sent: list[bytes] = []

        def sendall(self, data: bytes) -> None:
            self.sent.append(data)

    relay = PtyRelay(
        name="rdc-winch",
        cmd=f"{sys.executable} {child_py}",
        cwd=str(tmp_path),
        cols=48,
        rows=30,
        socket_dir=str(tmp_path),
    )
    relay._spawn_child()
    try:
        # Wait briefly for child Python process to install its SIGWINCH handler
        time.sleep(0.25)

        conn = _DummyConn()
        relay._handle_ctrl_message(
            conn,  # type: ignore[arg-type]
            json.dumps({"type": "resize", "cols": 140, "rows": 40}).encode(),
        )
        assert conn.sent and json.loads(conn.sent[0].decode())["ok"] is True

        for _ in range(30):
            if marker.exists() and marker.read_text() == "140x40":
                break
            time.sleep(0.05)
        assert marker.exists() and marker.read_text() == "140x40"
    finally:
        relay._kill_child()
        try:
            relay.sel.close()
        except Exception:
            pass
        if relay.master_fd >= 0:
            import os
            try:
                os.close(relay.master_fd)
            except OSError:
                pass


def test_service_survives_server_restart_and_can_still_be_stopped(tmp_path):
    """Exercise real shutdown, database recovery, and explicit Stop on a disposable service."""
    import shlex
    import sys
    from remote_dev_ctrl.server.db.models import ActionKind, ProcessStatus, Project
    from remote_dev_ctrl.server.db.repositories import get_project_repo
    from remote_dev_ctrl.server.processes import get_process_manager

    child = command_child = None
    try:
        with TestClient(app):
            project = get_project_repo().create(Project(name="restart-test", path=str(tmp_path)))
            manager = get_process_manager()
            service = manager.register(
                project.name, "app",
                f"exec {shlex.quote(sys.executable)} -c 'import time; time.sleep(60)'",
                str(tmp_path),
            )
            manager.start(service.id)
            child = manager._subprocesses[service.id]
            command = manager.register(
                project.name, "build", service.command, str(tmp_path), kind=ActionKind.COMMAND,
            )
            manager.start(command.id)
            command_child = manager._subprocesses[command.id]

        command_child.wait(timeout=5)
        assert command.status == ProcessStatus.STOPPED
        assert child.poll() is None
        assert not manager._log_files
        assert service.status == ProcessStatus.RUNNING
        with TestClient(app):
            recovered = get_process_manager()
            assert recovered is not manager
            state = recovered.get(service.id)
            assert state.status == ProcessStatus.RUNNING
            assert state.pid == child.pid
            recovered.stop(service.id)
            child.wait(timeout=5)
            assert state.status == ProcessStatus.STOPPED
            assert state.pid is None
    finally:
        for proc in (child, command_child):
            if proc and proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)


def test_recovered_service_exit_is_detected_without_a_child_waiter(tmp_path):
    import subprocess
    import sys
    from remote_dev_ctrl.server.db.models import ProcessStatus, Project
    from remote_dev_ctrl.server.db.repositories import get_project_repo
    from remote_dev_ctrl.server.processes import ProcessManager

    project = get_project_repo().create(Project(name="detached-exit", path=str(tmp_path)))
    manager = ProcessManager()
    service = manager.register(project.name, "app", "unused", str(tmp_path))
    with subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"]) as child:
        try:
            service.status = ProcessStatus.RUNNING
            service.pid = child.pid
            manager._repo.upsert(service)
            recovered = ProcessManager()
            assert recovered.get(service.id).pid == child.pid
        finally:
            child.terminate()
    assert service.id not in {p.id for p in recovered.list_running()}
    assert recovered.get(service.id).status == ProcessStatus.STOPPED
    assert recovered._repo.get(service.id).pid is None
