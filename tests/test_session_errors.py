from datetime import datetime
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi.testclient import TestClient

from remote_dev_ctrl.server import app as server
from remote_dev_ctrl.server import terminal
from remote_dev_ctrl.server.agents import AgentManager
from remote_dev_ctrl.server.auth import Role, get_auth_manager
from remote_dev_ctrl.server.db.models import AgentState, AgentStatus, Project
from remote_dev_ctrl.server.db.repositories import get_agent_state_repo, get_project_repo


@pytest.fixture
def client(monkeypatch):
    machine = Mock(_broadcast_state=AsyncMock())
    monkeypatch.setattr(server, "get_state_machine", lambda: machine)
    monkeypatch.setattr(server, "event_repo", Mock())
    token, info = get_auth_manager().create_token("cleanup-test", Role.OPERATOR)
    yield TestClient(server.app, headers={"Authorization": f"Bearer {token}"})
    get_auth_manager().revoke_token(info.id)


def test_clear_inactive_error_keeps_registry_and_does_not_stop_process(client, monkeypatch):
    project = get_project_repo().create(Project(name="cleanup-test", path="/tmp/cleanup-test"))
    repo = get_agent_state_repo()
    state = AgentState(
        project_id=project.id,
        project=project.name,
        status=AgentStatus.ERROR,
        error="Failed to launch",
        started_at=datetime.now(),
        provider="cursor",
    )
    repo.upsert(state)
    manager = AgentManager(Mock())
    monkeypatch.setattr(server, "agent_manager", manager)
    endpoint = f"/agents/{project.name}/clear-error"
    process = Mock()
    manager._processes[project.name] = process
    process.poll.return_value = None
    assert client.post(endpoint).status_code == 409
    process.terminate.assert_not_called()
    process.poll.return_value = 1
    repo.update_status(project.id, "working")
    assert client.post(endpoint).status_code == 409
    assert repo.get(project.id).status == AgentStatus.WORKING
    repo.upsert(state)
    assert client.post(endpoint).status_code == 200
    assert manager.get(project.name).status == AgentStatus.STOPPED
    saved = repo.get(project.id)
    assert saved.status == AgentStatus.STOPPED and saved.error is None
    assert saved.provider == state.provider
    assert client.post(endpoint).status_code == 409
    process.terminate.assert_not_called()


@pytest.mark.parametrize(
    "changes",
    [
        {"status": terminal.TerminalStatus.RUNNING},
        {"status": terminal.TerminalStatus.STOPPED},
        {"pid": 42},
        {"relay_name": "live"},
        {"fd": 3},
        {},
    ],
)
def test_remove_terminal_only_if_inactive_failure(client, monkeypatch, changes):
    manager = Mock()
    session = terminal.TerminalSession(
        id="fixture",
        project="demo",
        command="shell",
        cwd="/tmp",
        status=terminal.TerminalStatus.ERROR,
    )
    for field, value in changes.items():
        setattr(session, field, value)
    manager.get.return_value = session
    monkeypatch.setattr(terminal, "get_terminal_manager", lambda: manager)
    response = client.delete("/terminals/fixture/error")
    if changes:
        assert response.status_code == 409
        manager.destroy.assert_not_called()
    else:
        assert response.status_code == 200
        manager.destroy.assert_called_once_with("fixture")


def test_viewer_cannot_clear_errors():
    token, info = get_auth_manager().create_token("view-test", Role.VIEWER)
    client = TestClient(server.app, headers={"Authorization": f"Bearer {token}"})
    try:
        assert client.delete("/terminals/fixture/error").status_code == 403
        assert client.delete("/channels/demo/messages").status_code == 403
        assert client.post("/agents/demo/clear-error").status_code == 403
    finally:
        get_auth_manager().revoke_token(info.id)


def test_clear_control_log_is_scoped_and_keeps_later_posts(client, monkeypatch):
    from remote_dev_ctrl.server import channel_manager

    manager = channel_manager.ChannelManager()
    monkeypatch.setattr(channel_manager, "get_channel_manager", lambda: manager)
    broadcast = AsyncMock()
    server.get_state_machine()._broadcast_event = broadcast
    first = manager.create_channel("clear-log-test")
    other = manager.create_channel("keep-log-test")
    manager.post_message(first.id, "user", "Earlier question")
    through = manager.post_message(first.id, "system", "Activity")
    later = manager.post_message(first.id, "orchestrator", "New message")
    keep = manager.post_message(other.id, "user", "Other workstream")

    def clear(message_id):
        return client.request(
            "DELETE", f"/channels/{first.id}/messages", json={"through_id": message_id}
        )

    assert clear(keep.id).status_code == 409
    assert len(manager.list_messages(first.id)) == 3
    response = clear(through.id)
    assert response.status_code == 200 and response.json() == {"cleared": 2}
    assert manager.list_messages(first.id) == [later]
    assert manager.list_messages(other.id) == [keep]
    assert manager.get_channel(first.id) is not None
    assert clear(through.id).status_code == 409
    assert manager.list_messages(first.id) == [later]
    broadcast.assert_awaited_once_with("channel_message", {"channel_id": first.id})
