import asyncio
from io import BytesIO

import pytest
from fastapi import HTTPException, UploadFile

from remote_dev_ctrl.server import app, browser
from remote_dev_ctrl.server.db.models import Project
from remote_dev_ctrl.server.db.repositories import get_project_repo


def test_manage_attachment_without_moving_stored_file(tmp_path, monkeypatch):
    monkeypatch.setattr(browser, "CONTEXTS_DIR", tmp_path)
    project = get_project_repo().create(Project(name="attachment-test", path=str(tmp_path)))
    original = get_project_repo().create(Project(name="initial-test", path=str(tmp_path / "original")))
    upload = UploadFile(file=BytesIO(b"sample"), filename="sample.jpg")
    result = asyncio.run(app.upload_context(file=upload, project=original.name, description=""))
    key = result["id"]
    preview = asyncio.run(app.get_context_screenshot(key))
    assert preview.media_type == "image/jpeg"
    assert preview.path.parent == tmp_path

    def update(title, project=None):
        return asyncio.run(app.update_context(key, app.ContextUpdate(title=title, project=project)))

    update(" Review ", project.name)
    detail = asyncio.run(app.get_context(key))
    assert detail["title"] == "Review"
    assert detail["project"] == project.name
    assert detail["screenshot_path"] == result["path"]
    with pytest.raises(HTTPException) as exc:
        update("Invalid", "no-such-attachment-project")
    assert exc.value.status_code == 404
    assert asyncio.run(app.get_context(key))["title"] == "Review"

    update("Another name")
    assert asyncio.run(app.get_context(key))["project"] == project.name
    with pytest.raises(HTTPException):
        update("Shared", "")
    assert preview.path.read_bytes() == b"sample"
    asyncio.run(app.delete_context(key))
    assert not preview.path.exists()
    with pytest.raises(HTTPException) as exc:
        update("Missing")
    assert exc.value.status_code == 404


def test_failed_context_registration_does_not_leave_file(tmp_path, monkeypatch):
    monkeypatch.setattr(browser, "CONTEXTS_DIR", tmp_path)
    upload = UploadFile(file=BytesIO(b"sample"), filename="test.png")
    with pytest.raises(HTTPException) as exc:
        asyncio.run(app.upload_context(file=upload, project="unknown-project", description=""))
    assert exc.value.status_code == 422
    assert not list(tmp_path.iterdir())
