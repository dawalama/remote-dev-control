"""New projects must not be created inside the server's working directory."""

from pathlib import Path

from remote_dev_ctrl.server.config import resolve_projects_dir


def test_tilde_base_expands_to_home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(Path, "home", staticmethod(lambda: tmp_path))

    resolved = resolve_projects_dir("~/PersonalProjects/")

    assert resolved == (tmp_path / "PersonalProjects").resolve()
    assert resolved.is_absolute()


def test_relative_base_is_under_home_not_cwd(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(Path, "home", staticmethod(lambda: tmp_path))

    resolved = resolve_projects_dir("PersonalProjects")

    assert resolved == (tmp_path / "PersonalProjects").resolve()


def test_empty_base_defaults_to_home_projects(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(Path, "home", staticmethod(lambda: tmp_path))

    assert resolve_projects_dir("") == (tmp_path / "projects").resolve()
    assert resolve_projects_dir("   ") == (tmp_path / "projects").resolve()
