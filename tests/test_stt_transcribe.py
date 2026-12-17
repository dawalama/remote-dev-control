"""Tests for pluggable /stt/status and /stt/transcribe endpoints."""

from __future__ import annotations

from types import SimpleNamespace

import httpx
from fastapi.testclient import TestClient

from remote_dev_ctrl.server.app import app
from remote_dev_ctrl.server.auth import Role, get_auth_manager


def _op_headers() -> dict[str, str]:
    token, _ = get_auth_manager().create_token("stt-test-op", Role.OPERATOR)
    return {"Authorization": f"Bearer {token}"}


def test_stt_status_and_503_when_no_provider_configured(monkeypatch):
    monkeypatch.setattr("remote_dev_ctrl.server.app.get_secret", lambda _k: None)
    monkeypatch.delenv("DEEPGRAM_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("RDC_LOCAL_STT_URL", raising=False)
    monkeypatch.delenv("RDC_STT_PROVIDER", raising=False)

    client = TestClient(app)
    headers = _op_headers()

    status_resp = client.get("/stt/status", headers=headers)
    assert status_resp.status_code == 200
    assert status_resp.json() == {"available": False, "provider": None, "providers": []}

    tx_resp = client.post(
        "/stt/transcribe",
        headers={**headers, "Content-Type": "audio/webm"},
        content=b"\x00\x01\x02\x03",
    )
    assert tx_resp.status_code == 503


def test_stt_transcribe_prefers_local_whisper_and_falls_back_to_openai(monkeypatch):
    monkeypatch.setattr("remote_dev_ctrl.server.app.get_secret", lambda _k: None)
    monkeypatch.setenv("RDC_LOCAL_STT_URL", "http://127.0.0.1:9999/v1/audio/transcriptions")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-key")
    monkeypatch.delenv("DEEPGRAM_API_KEY", raising=False)
    monkeypatch.delenv("RDC_STT_PROVIDER", raising=False)

    calls: list[str] = []

    class FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url, **kwargs):
            calls.append(url)
            if "127.0.0.1:9999" in url:
                raise httpx.ConnectError("local whisper offline")
            return SimpleNamespace(
                status_code=200,
                text='{"text": "approve claude"}',
                json=lambda: {"text": "approve claude"},
            )

    monkeypatch.setattr(httpx, "AsyncClient", FakeAsyncClient)

    client = TestClient(app)
    headers = _op_headers()

    status_resp = client.get("/stt/status", headers=headers)
    assert status_resp.status_code == 200
    assert status_resp.json()["providers"] == ["local", "openai"]

    tx_resp = client.post(
        "/stt/transcribe",
        headers={**headers, "Content-Type": "audio/mp4"},
        content=b"fake-audio-bytes",
    )
    assert tx_resp.status_code == 200
    body = tx_resp.json()
    assert body["transcript"] == "approve claude"
    assert body["provider"] == "openai"
    assert len(calls) == 2
    assert "127.0.0.1:9999" in calls[0]
    assert "api.openai.com" in calls[1]
