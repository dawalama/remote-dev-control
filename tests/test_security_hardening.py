"""Security hardening regression tests (P0-1, P1-1..P1-7, P2-5, P2-10)."""

from __future__ import annotations

import asyncio
import os
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from remote_dev_ctrl.server.agents.tools import _git_diff, _resolve_path
from remote_dev_ctrl.server.app import app, handle_telegram_command
from remote_dev_ctrl.server.auth import Role, get_auth_manager
from remote_dev_ctrl.server.channels.telegram import TelegramBot
from remote_dev_ctrl.server.intent import ActionExecutor, OrchestratorContext
from remote_dev_ctrl.server.middleware import (
    AuthMiddleware,
    RateLimiter,
    get_client_id,
    is_public_path,
)


def _find_auth_middleware() -> AuthMiddleware | None:
    """Locate the live AuthMiddleware instance on the FastAPI app stack."""
    stack = app.middleware_stack
    while stack is not None:
        if isinstance(stack, AuthMiddleware):
            return stack
        stack = getattr(stack, "app", None)
    return None


def _reset_rate_limiters() -> None:
    mw = _find_auth_middleware()
    if mw is not None:
        mw.rate_limiter._minute_requests.clear()
        mw.rate_limiter._second_requests.clear()
        mw.auth_failure_limiter._minute_requests.clear()
        mw.auth_failure_limiter._second_requests.clear()


# ---------------------------------------------------------------------------
# P0-1: Unauthenticated terminal takeover & full HTTP route auth matrix
# ---------------------------------------------------------------------------

def test_terminal_http_routes_reject_unauthenticated_and_invalid_tokens():
    client = TestClient(app)
    _reset_rate_limiters()

    cases = [
        ("GET", "/terminals/term-victim"),
        ("DELETE", "/terminals/term-victim"),
        ("POST", "/terminals/term-victim/input"),
        ("POST", "/terminals/term-victim/resize"),
        ("POST", "/terminals/term-victim/restart"),
    ]
    for method, path in cases:
        resp_no_auth = client.request(method, path, json={"text": "id\n"})
        assert resp_no_auth.status_code == 401, f"{method} {path} allowed without token"

        resp_bad_auth = client.request(
            method,
            path,
            headers={"Authorization": "Bearer totally-bogus-token"},
            json={"text": "id\n"},
        )
        assert resp_bad_auth.status_code == 401, f"{method} {path} allowed with bogus token"

    _reset_rate_limiters()


def test_every_non_public_http_route_returns_401_without_token():
    client = TestClient(app)
    _reset_rate_limiters()

    leaked: list[str] = []
    for route in app.routes:
        if not isinstance(route, APIRoute):
            continue
        concrete_path = re.sub(r"\{[^}]+\}", "test-id", route.path)
        if is_public_path(concrete_path):
            continue
        if concrete_path == "/auth/pair/claim":
            continue

        for method in sorted(route.methods or {"GET"}):
            if method in {"HEAD", "OPTIONS"}:
                continue
            _reset_rate_limiters()
            resp = client.request(method, concrete_path)
            if resp.status_code != 401:
                leaked.append(f"{method} {route.path} -> {resp.status_code}")

    _reset_rate_limiters()
    assert leaked == [], f"Protected routes did not return 401 without token: {leaked}"


# ---------------------------------------------------------------------------
# P1-1 & P2-10: Telegram fail-closed auth & /logs path traversal
# ---------------------------------------------------------------------------

def test_telegram_bot_fails_closed_when_allowed_users_empty():
    assert TelegramBot(token="x", allowed_users=[])._is_authorized(999) is False
    assert TelegramBot(token="x", allowed_users=None)._is_authorized(999) is False

    bot = TelegramBot(token="x", allowed_users=[12345])
    assert bot._is_authorized(12345) is True
    assert bot._is_authorized(999) is False


def test_telegram_logs_blocks_path_traversal():
    result = asyncio.run(handle_telegram_command("logs", "../../etc/passwd", user_id=1))
    assert "Invalid log target" in result


# ---------------------------------------------------------------------------
# P1-2 & P1-3: Agent tool shell injection, path traversal, intent run_command
# ---------------------------------------------------------------------------

def test_agent_resolve_path_blocks_sibling_prefix_escape(tmp_path: Path):
    proj = tmp_path / "proj"
    sibling = tmp_path / "proj-secret"
    proj.mkdir()
    sibling.mkdir()
    secret = sibling / "secret.txt"
    secret.write_text("top-secret")

    with pytest.raises(ValueError, match="escapes project directory"):
        _resolve_path(str(proj), "../proj-secret/secret.txt")

    # Valid path inside project still resolves
    inside = proj / "ok.txt"
    inside.write_text("ok")
    assert _resolve_path(str(proj), "ok.txt") == inside.resolve()


def test_git_diff_does_not_execute_shell_injection(tmp_path: Path):
    marker = tmp_path / "pwned"
    proj = tmp_path / "repo"
    proj.mkdir()

    payload = f"a; touch {marker}; echo"
    asyncio.run(_git_diff(str(proj), file=payload))
    assert not marker.exists(), "Shell injection executed via _git_diff!"


def test_intent_run_command_is_disabled_and_read_file_blocks_prefix_escape(
    tmp_path: Path, monkeypatch
):
    proj = tmp_path / "rdcp"
    sibling = tmp_path / "rdcp-secret"
    proj.mkdir()
    sibling.mkdir()
    (sibling / "x.txt").write_text("SECRET_CONTENT")

    executor = ActionExecutor()
    ctx = OrchestratorContext(project="rdcp")

    res = asyncio.run(executor.execute("run_command", {"command": "echo hi"}, ctx))
    assert res["success"] is False
    assert "disabled" in res["error"].lower()

    monkeypatch.setattr(
        "remote_dev_ctrl.server.intent._resolve_project_path",
        lambda name: str(proj) if name == "rdcp" else None,
    )
    read_res = asyncio.run(
        executor.execute("read_file", {"project": "rdcp", "path": "../rdcp-secret/x.txt"}, ctx)
    )
    assert read_res["success"] is False
    assert "escapes" in read_res["error"].lower()


# ---------------------------------------------------------------------------
# P1-4: Rate limiter XFF trust, bounding, and failed-auth throttling
# ---------------------------------------------------------------------------

def test_get_client_id_ignores_xff_unless_trust_proxy_enabled(monkeypatch):
    req = SimpleNamespace(
        headers={
            "Authorization": "Bearer random-token-123",
            "X-Forwarded-For": "203.0.113.5",
        },
        client=SimpleNamespace(host="127.0.0.1"),
    )
    monkeypatch.delenv("RDC_TRUST_PROXY", raising=False)
    assert get_client_id(req) == "ip:127.0.0.1"

    monkeypatch.setenv("RDC_TRUST_PROXY", "1")
    assert get_client_id(req) == "ip:203.0.113.5"


def test_rate_limiter_bounds_tracked_clients():
    limiter = RateLimiter(requests_per_minute=10, requests_per_second=10, max_clients=5)
    for i in range(12):
        limiter.check(f"ip:10.0.0.{i}")
    assert len(limiter._minute_requests) <= 5


def test_failed_auth_attempts_are_throttled_even_with_rotating_tokens():
    client = TestClient(app)
    _reset_rate_limiters()

    statuses = []
    for i in range(25):
        resp = client.get(
            "/projects",
            headers={
                "Authorization": f"Bearer bad-token-{i}",
                "X-Forwarded-For": f"198.51.100.{i}",
            },
        )
        statuses.append(resp.status_code)

    _reset_rate_limiters()
    assert 429 in statuses, f"Expected 429 throttling on repeated bad tokens, got {statuses}"


# ---------------------------------------------------------------------------
# P1-5: Paired token expiry inheritance and cascade revocation
# ---------------------------------------------------------------------------

def test_paired_token_inherits_expiry_and_revokes_with_parent():
    manager = get_auth_manager()
    parent_plain, parent_info = manager.create_token(
        "parent-short-lived", Role.ADMIN, expires_in_days=1
    )
    child_plain, child_info = manager.create_paired_token(parent_plain, device_name="Phone")

    assert child_info.expires_at is not None
    assert parent_info.expires_at is not None
    assert child_info.expires_at <= parent_info.expires_at
    assert manager.validate_token(child_plain) is not None

    # Revoking parent must invalidate child
    assert manager.revoke_token(parent_info.id) is True
    assert manager.validate_token(parent_plain) is None
    assert manager.validate_token(child_plain) is None


def test_paired_token_gets_default_expiry_when_parent_has_none():
    manager = get_auth_manager()
    parent_plain, parent_info = manager.create_token("parent-no-expiry", Role.OPERATOR)
    assert parent_info.expires_at is None

    child_plain, child_info = manager.create_paired_token(parent_plain, device_name="Tablet")
    assert child_info.expires_at is not None
    assert manager.validate_token(child_plain) is not None
    manager.revoke_token(parent_info.id)
    assert manager.validate_token(child_plain) is None


# ---------------------------------------------------------------------------
# P1-7 & P2-5: /debug auth and /browse permissions + PermissionError resilience
# ---------------------------------------------------------------------------

def test_debug_routes_require_auth():
    client = TestClient(app)
    _reset_rate_limiters()
    assert client.get("/debug").status_code == 401
    assert client.get("/debug/diagram").status_code == 401
    assert client.get("/debug/session/nonexistent").status_code == 401
    _reset_rate_limiters()


def test_browse_denies_viewer_and_handles_unreadable_child(tmp_path: Path):
    client = TestClient(app)
    _reset_rate_limiters()
    manager = get_auth_manager()

    viewer_tok, _ = manager.create_token("browse-viewer", Role.VIEWER)
    op_tok, _ = manager.create_token("browse-op", Role.OPERATOR)

    good_dir = tmp_path / "good_proj"
    good_dir.mkdir()
    (good_dir / ".git").mkdir()

    locked_dir = tmp_path / "locked_dir"
    locked_dir.mkdir()
    os.chmod(locked_dir, 0o000)

    try:
        resp_viewer = client.get(
            f"/browse?path={tmp_path}",
            headers={"Authorization": f"Bearer {viewer_tok}"},
        )
        assert resp_viewer.status_code == 403

        resp_op = client.get(
            f"/browse?path={tmp_path}",
            headers={"Authorization": f"Bearer {op_tok}"},
        )
        assert resp_op.status_code == 200
        names = {d["name"] for d in resp_op.json()["dirs"]}
        assert "good_proj" in names
    finally:
        os.chmod(locked_dir, 0o755)
        _reset_rate_limiters()


# ---------------------------------------------------------------------------
# Phase 2: Host file permissions, private vault writes, and MCP auth headers
# ---------------------------------------------------------------------------

def test_rdc_home_and_vault_private_write_permissions(tmp_path: Path, monkeypatch):
    from remote_dev_ctrl.server.config import ensure_rdc_home
    from remote_dev_ctrl.server.vault import _write_private_text

    home = tmp_path / "rdc-home"
    monkeypatch.setenv("RDC_HOME", str(home))
    created = ensure_rdc_home()
    assert created == home
    assert (os.stat(home).st_mode & 0o777) == 0o700

    secret_file = home / "secrets.json"
    _write_private_text(secret_file, '{"k":"v"}')
    assert (os.stat(secret_file).st_mode & 0o777) == 0o600
    assert secret_file.read_text() == '{"k":"v"}'


def test_mcp_headers_include_bearer_token_when_configured(monkeypatch):
    from remote_dev_ctrl.mcp.server import _rdc_headers

    monkeypatch.delenv("RDC_TOKEN", raising=False)
    monkeypatch.delenv("RDC_API_TOKEN", raising=False)
    assert _rdc_headers() == {}

    monkeypatch.setenv("RDC_TOKEN", "rdc_test_secret_token")
    assert _rdc_headers() == {"Authorization": "Bearer rdc_test_secret_token"}


# ---------------------------------------------------------------------------
# v0.6.3: gwd tools, fail-closed approval timeout, valid-token non-lockout,
# rightmost XFF / CF-Connecting-IP, and per-IP pairing cap
# ---------------------------------------------------------------------------

def test_gwd_resolve_path_and_git_diff_hardening(tmp_path: Path):
    from gwd.tools import _git_diff as gwd_git_diff
    from gwd.tools import _resolve_path as gwd_resolve_path

    proj = tmp_path / "proj"
    sibling = tmp_path / "proj-secret"
    proj.mkdir()
    sibling.mkdir()
    (sibling / "secret.txt").write_text("TOPSECRET")

    with pytest.raises(ValueError, match="escapes project directory"):
        gwd_resolve_path(str(proj), "../proj-secret/secret.txt")

    marker = tmp_path / "gwd-pwned"
    asyncio.run(gwd_git_diff(str(proj), file=f"a; touch {marker}; echo"))
    assert not marker.exists(), "Shell injection executed via gwd._git_diff!"


def test_web_provider_approval_timeout_fails_closed(monkeypatch):
    from remote_dev_ctrl.server.agents.web_provider import WebNativeProvider

    provider = WebNativeProvider()

    async def fake_wait_for(coro, timeout):
        coro.close()
        raise asyncio.TimeoutError()

    monkeypatch.setattr(asyncio, "wait_for", fake_wait_for)

    decision = asyncio.run(
        provider._request_approval(None, "run_command", {"command": "rm -rf /"}, "tc1", "/tmp")
    )
    assert decision is not None
    assert decision["decision"] == "reject"
    assert "timed out" in decision["feedback"].lower()


def test_failed_auth_throttle_does_not_lock_out_valid_token():
    client = TestClient(app)
    _reset_rate_limiters()
    admin_tok, _ = get_auth_manager().create_token("non-lockout-admin", Role.ADMIN)

    # Exhaust failed-auth bucket from this IP
    statuses = [
        client.get("/projects", headers={"Authorization": f"Bearer bad-{i}"}).status_code
        for i in range(25)
    ]
    assert 429 in statuses

    # Owner's valid token from the same IP must still succeed
    ok = client.get("/projects", headers={"Authorization": f"Bearer {admin_tok}"})
    assert ok.status_code == 200
    _reset_rate_limiters()


def test_get_client_ip_prefers_cf_and_rightmost_xff_when_trust_proxy(monkeypatch):
    from remote_dev_ctrl.server.middleware import get_client_ip

    monkeypatch.setenv("RDC_TRUST_PROXY", "1")
    req_xff = SimpleNamespace(
        headers={"X-Forwarded-For": "1.2.3.4, 203.0.113.9"},
        client=SimpleNamespace(host="127.0.0.1"),
    )
    assert get_client_ip(req_xff) == "203.0.113.9"

    req_cf = SimpleNamespace(
        headers={
            "CF-Connecting-IP": "198.51.100.7",
            "X-Forwarded-For": "1.2.3.4, 203.0.113.9",
        },
        client=SimpleNamespace(host="127.0.0.1"),
    )
    assert get_client_ip(req_cf) == "198.51.100.7"


def test_pairing_requires_invitation_and_limits_attempts():
    from datetime import datetime
    from remote_dev_ctrl.server.app import _pin_pair_sessions

    client = TestClient(app)
    _reset_rate_limiters()
    assert client.post("/auth/pair").status_code == 401
    assert client.get("/auth/pair/unused").status_code == 401
    parent, _ = get_auth_manager().create_token("issuer", Role.OPERATOR)

    def invite():
        res = client.post("/auth/pair/pin", headers={"Authorization": f"Bearer {parent}"})
        assert res.status_code == 200
        return res.json()

    first = invite()
    second = invite()
    assert client.post("/auth/pair/claim", json=first).status_code == 401
    assert client.post("/auth/pair/claim", json={"pin": second["pin"]}).status_code == 400
    _pin_pair_sessions[second["code"]]["expires"] = datetime.min
    assert client.post("/auth/pair/claim", json=second).status_code == 401
    third = invite()
    wrong = "000000" if third["pin"] != "000000" else "111111"
    for _ in range(5):
        _reset_rate_limiters()
        assert client.post("/auth/pair/claim", json={**third, "pin": wrong}).status_code == 401
    assert client.post("/auth/pair/claim", json=third).status_code == 401
    _reset_rate_limiters()


def test_authenticated_pin_pairing_flow_is_one_time_and_cascades_revocation():
    from remote_dev_ctrl.server.app import _pin_pair_sessions

    client = TestClient(app)
    _pin_pair_sessions.clear()

    # Generating a PIN requires authentication
    assert client.post("/auth/pair/pin").status_code == 401

    manager = get_auth_manager()
    parent_plain, parent_info = manager.create_token("pin-parent", Role.OPERATOR)
    pin_resp = client.post(
        "/auth/pair/pin",
        headers={"Authorization": f"Bearer {parent_plain}"},
    )
    assert pin_resp.status_code == 200
    code = pin_resp.json()["code"]
    pin = pin_resp.json()["pin"]
    assert len(pin) == 6 and pin.isdigit()

    # Wrong PIN fails with 401
    wrong = client.post("/auth/pair/claim", json={"code": code, "pin": "000000" if pin != "000000" else "999999"})
    assert wrong.status_code == 401

    # Valid PIN mints a paired child token
    claim = client.post("/auth/pair/claim", json={"code": code, "pin": pin, "device_name": "iPhone"})
    assert claim.status_code == 200
    child_token = claim.json()["token"]
    assert manager.validate_token(child_token) is not None

    # PIN is one-time only
    reuse = client.post("/auth/pair/claim", json={"code": code, "pin": pin, "device_name": "Attacker"})
    assert reuse.status_code == 401

    # Revoking parent cascades to the PIN-claimed child
    assert manager.revoke_token(parent_info.id) is True
    assert manager.validate_token(child_token) is None
    _pin_pair_sessions.clear()
