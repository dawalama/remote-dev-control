from pathlib import Path

import pytest
from typer.testing import CliRunner

from remote_dev_ctrl.cli import app
from remote_dev_ctrl.server.channel_manager import get_channel_manager
from remote_dev_ctrl.server.db.models import Collection, Project
from remote_dev_ctrl.server.db.repositories import get_collection_repo, get_project_repo

runner = CliRunner()


def test_collection_commands() -> None:
    repo = get_collection_repo()
    result = runner.invoke(app, ["collections", "add", "CLI Client", "--role", "client"])
    assert result.exit_code == 0
    item = repo.get("CLI Client")
    assert item.id in result.output and item.role == "client"
    assert runner.invoke(app, ["collections", "add", "cli client"]).exit_code != 0
    assert runner.invoke(app, ["collections", "add", "   "]).exit_code != 0
    assert runner.invoke(app, ["collections", "add", "Invalid", "--role", "bad"]).exit_code != 0
    listed = runner.invoke(app, ["collections", "list"])
    assert item.id in listed.output and item.name in listed.output
    for key in ("cli CLIENT", item.id):
        shown = runner.invoke(app, ["collections", "show", key])
        assert shown.exit_code == 0 and item.id in shown.output
    repo.archive(item.id)
    assert item.id not in runner.invoke(app, ["collections", "list"]).output
    assert item.id in runner.invoke(app, ["collections", "list", "--all"]).output
    assert runner.invoke(app, ["collections", "add", item.name]).exit_code != 0


def test_add_unknown_collection(tmp_path: Path) -> None:
    args = ["add", str(tmp_path), "-n", "cli-prompt", "-d", "test", "-c", "CLI Prompt"]
    cancelled = runner.invoke(app, args, input="n\n")
    assert cancelled.exit_code != 0
    assert not (tmp_path / ".ai").exists()
    assert not get_collection_repo().get("CLI Prompt")
    assert not get_project_repo().get("cli-prompt")
    (tmp_path / "rdc.yaml").touch()
    added = runner.invoke(app, args, input="y\n")
    assert added.exit_code == 0
    item = get_collection_repo().get("CLI Prompt")
    project = get_project_repo().get("cli-prompt")
    assert project.collection_id == item.id
    assert item.id in added.output
    assert get_channel_manager().get_project_default_channel(project.id).collection_id == item.id


@pytest.mark.parametrize("key", ["cli-existing", "CLI Existing Name"])
def test_add_existing_collection(tmp_path: Path, key: str) -> None:
    repo = get_collection_repo()
    item = repo.get("cli-existing") or repo.create(
        Collection(id="cli-existing", name="CLI Existing Name")
    )
    (tmp_path / "rdc.yaml").touch()
    name = f"project-{key}"
    result = runner.invoke(app, ["add", str(tmp_path), "-n", name, "-d", "test", "-c", key])
    assert result.exit_code == 0
    assert get_project_repo().get(name).collection_id == item.id


def test_move_project(tmp_path: Path) -> None:
    repo = get_project_repo()
    item = get_collection_repo().create(Collection(name="CLI Destination"))
    project = repo.create(Project(name="cli-move", path=str(tmp_path)))
    other = repo.create(Project(name="cli-other", path=str(tmp_path / "other")))
    manager = get_channel_manager()
    sole = manager.ensure_project_channel(project.id, project.name)
    shared = manager.create_channel(name="#cli-shared", project_ids=[project.id, other.id])
    args = ["collections", "move", project.name]
    assert runner.invoke(app, [*args, "general"]).exit_code == 0
    assert runner.invoke(app, [*args, "missing", "-y"]).exit_code != 0
    assert runner.invoke(app, [*args, item.name], input="n\n").exit_code != 0
    assert repo.get(project.name).collection_id == "general"
    assert project.id in manager.get_channel(shared.id).project_ids
    result = runner.invoke(app, [*args, item.id, "-y"])
    assert result.exit_code == 0
    assert repo.get(project.name).collection_id == item.id
    assert manager.get_channel(sole.id).collection_id == item.id
    assert manager.get_channel(shared.id).project_ids == [other.id]
    assert project.name in runner.invoke(app, ["collections", "show", item.name]).output
