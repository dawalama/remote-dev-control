"""Background assignment against isolated SQLite tables and a simulated agent manager."""

import asyncio
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from remote_dev_ctrl.server.agents import AgentStatus
from remote_dev_ctrl.server.db import connection
from remote_dev_ctrl.server.db.models import TaskPriority, TaskStatus
from remote_dev_ctrl.server.db.repositories import TaskRepository
from remote_dev_ctrl.server.orchestrator import Orchestrator


@pytest.fixture
def scheduler(tmp_path, monkeypatch):
    db = connection.DatabaseManager(tmp_path)
    for name, table in [("tasks", "tasks"), ("logs", "agent_runs")]:
        schema = (
            connection.get_db(name)
            .execute("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?", (table,))
            .fetchone()[0]
        )
        db.get_connection(name).execute(schema)
    projects = db.get_connection("rdc")
    projects.execute("CREATE TABLE projects (id TEXT PRIMARY KEY, name TEXT)")
    projects.executemany(
        "INSERT INTO projects VALUES (?, ?)", [("a", "Alpha"), ("b", "Beta"), ("c", "Gamma")]
    )
    projects.commit()
    monkeypatch.setattr(connection, "_db_manager", db)
    manager = Mock()
    manager.list.return_value = []
    manager.spawn.return_value = SimpleNamespace(provider="test", pid=123)
    config = SimpleNamespace(
        agents=SimpleNamespace(max_concurrent=2, escalation=SimpleNamespace(stuck_timeout=60))
    )
    orchestrator = Orchestrator(config, manager, TaskRepository(), Mock())
    monkeypatch.setattr(orchestrator, "_notify_dashboard", Mock())
    yield orchestrator
    db.close_all()


@pytest.mark.parametrize("busy_status", [AgentStatus.WORKING, AgentStatus.SPAWNING])
def test_busy_alpha_skipped_beta_claimed_and_launched(scheduler, busy_status):
    repo = scheduler.task_repo
    alpha = repo.create("a", "Alpha first", TaskPriority.URGENT)
    beta = repo.create("b", "Beta work", TaskPriority.HIGH)
    gamma = repo.create("c", "Gamma next")
    scheduler.agent_manager.list.return_value = [
        SimpleNamespace(project="Alpha", status=busy_status)
    ]

    asyncio.run(scheduler._assign_tasks())

    assert repo.get(alpha.id) == alpha
    assert repo.get(gamma.id) == gamma
    claimed = repo.get(beta.id)
    assert claimed.status == TaskStatus.IN_PROGRESS
    assert claimed.assigned_to == "Beta"
    assert claimed.started_at is not None
    scheduler.agent_manager.spawn.assert_called_once_with(project="Beta", task=beta.description)
    assert scheduler._agent_tasks == {"Beta": beta.id}
    run = scheduler.run_repo.get(scheduler._agent_runs["Beta"])
    assert (run.task_id, run.project_id, run.project, run.task) == (
        beta.id,
        "b",
        "Beta",
        beta.description,
    )
    scheduler.event_repo.log.assert_called_once_with(
        "agent.spawned",
        project="Beta",
        task_id=beta.id,
        message="Agent spawned for task: Beta work",
    )


def test_at_capacity_does_not_claim(scheduler):
    task = scheduler.task_repo.create("b", "Beta work")
    scheduler.max_concurrent = 1
    scheduler.agent_manager.list.return_value = [
        SimpleNamespace(project="Alpha", status=AgentStatus.WORKING)
    ]
    asyncio.run(scheduler._assign_tasks())
    assert scheduler.task_repo.get(task.id) == task
    scheduler.agent_manager.spawn.assert_not_called()


def test_lost_claim_does_not_consume_slot_or_substitute_next_task(scheduler, monkeypatch):
    repo = scheduler.task_repo
    first = repo.create("a", "Alpha work", TaskPriority.URGENT)
    second = repo.create("b", "Beta work")
    stale = repo.list_pending()
    winner = repo.start(first.id, "another worker")
    monkeypatch.setattr(repo, "list_pending", lambda limit: stale)
    scheduler.max_concurrent = 1

    asyncio.run(scheduler._assign_tasks())

    assert repo.get(first.id) == winner
    assert repo.get(second.id).assigned_to == "Beta"
    scheduler.agent_manager.spawn.assert_called_once_with(project="Beta", task=second.description)
    assert scheduler._agent_tasks == {"Beta": second.id}


@pytest.mark.parametrize(
    "change",
    [
        {"id": "other"},
        {"project": "Alpha"},
        {"project_id": "a"},
        {"status": TaskStatus.BLOCKED},
    ],
)
def test_unexpected_claim_never_launches(scheduler, monkeypatch, change):
    repo = scheduler.task_repo
    task = repo.create("b", "Beta work")
    mismatch = task.model_copy(update={"status": TaskStatus.IN_PROGRESS, **change})
    monkeypatch.setattr(repo, "claim_pending", Mock(return_value=mismatch))

    asyncio.run(scheduler._assign_tasks())

    scheduler.agent_manager.spawn.assert_not_called()
    scheduler.event_repo.log.assert_not_called()
    assert not scheduler._agent_tasks and not scheduler._agent_runs
    assert repo.get(task.id) == task


def test_claim_error_does_not_fail_unowned_task(scheduler, monkeypatch):
    repo = scheduler.task_repo
    task = repo.create("a", "Alpha work")
    monkeypatch.setattr(repo, "claim_pending", Mock(side_effect=sqlite3.OperationalError("busy")))
    asyncio.run(scheduler._assign_tasks())
    scheduler.agent_manager.spawn.assert_not_called()
    assert repo.get(task.id) == task


def test_claim_rejects_changed_project_and_blocked_task(scheduler):
    repo = scheduler.task_repo
    task = repo.create("b", "Beta work")
    assert repo.claim_pending(task.id, "a", "Alpha") is None
    assert repo.claim_pending(task.id, "b", "Alpha") is None
    assert repo.get(task.id) == task
    blocked = repo.block(task.id)
    assert repo.claim_pending(task.id, "b", "Beta") is None
    assert repo.get(task.id) == blocked


def test_concurrent_claim_has_one_winner(scheduler):
    repo = scheduler.task_repo
    task = repo.create("b", "Beta work")
    other = repo.create("b", "More work")
    barrier = Barrier(2)

    def claim():
        contender = TaskRepository()
        barrier.wait(timeout=5)
        return contender.claim_pending(task.id, task.project_id, task.project)

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(claim) for _ in range(2)]
        claims = [future.result(timeout=10) for future in futures]

    assert claims.count(None) == 1
    assert repo.get(task.id) in claims
    assert repo.get(task.id).status == TaskStatus.IN_PROGRESS
    assert repo.get(other.id) == other


def test_launch_uses_current_claimed_description(scheduler, monkeypatch):
    repo = scheduler.task_repo
    task = repo.create("b", "Old description")
    monkeypatch.setattr(repo, "list_pending", lambda limit: [task])
    with repo.db:
        repo.db.execute("UPDATE tasks SET description = ? WHERE id = ?", ("Updated", task.id))

    asyncio.run(scheduler._assign_tasks())

    scheduler.agent_manager.spawn.assert_called_once_with(project="Beta", task="Updated")
    assert scheduler.run_repo.get(scheduler._agent_runs["Beta"]).task == "Updated"
