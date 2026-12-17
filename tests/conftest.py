"""Shared isolated test environment.

Tests must never read from or write to the developer's real RDC home.
"""

import os
import shutil
import tempfile
from pathlib import Path

import pytest

TEST_RDC_HOME = Path(tempfile.mkdtemp(prefix="rdc-tests-"))
os.environ["RDC_HOME"] = str(TEST_RDC_HOME)

from remote_dev_ctrl.server.db import init_databases  # noqa: E402

init_databases()


@pytest.fixture(scope="session", autouse=True)
def isolated_rdc_home():
    yield TEST_RDC_HOME
    from remote_dev_ctrl.server.db import close_databases

    close_databases()
    shutil.rmtree(TEST_RDC_HOME, ignore_errors=True)


@pytest.fixture(autouse=True)
def reset_middleware_rate_limiters():
    """Prevent shared TestClient('testclient') requests from tripping 50 req/s across tests."""
    import sys

    app_mod = sys.modules.get("remote_dev_ctrl.server.app")
    if app_mod is not None:
        from remote_dev_ctrl.server.middleware import AuthMiddleware

        stack = getattr(app_mod.app, "middleware_stack", None)
        while stack is not None:
            if isinstance(stack, AuthMiddleware):
                stack.rate_limiter._minute_requests.clear()
                stack.rate_limiter._second_requests.clear()
                stack.auth_failure_limiter._minute_requests.clear()
                stack.auth_failure_limiter._second_requests.clear()
                break
            stack = getattr(stack, "app", None)
    yield
