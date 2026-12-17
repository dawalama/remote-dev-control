"""Middleware for RDC Command Center (auth, rate limiting, etc.)."""

import os
import time
import secrets
from collections import defaultdict
from datetime import datetime
from typing import Callable, Optional
from urllib.parse import urlparse

from fastapi import Request, HTTPException, WebSocket, status
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware

from .auth import (
    get_auth_manager, Permission, TokenInfo, ROLE_PERMISSIONS,
    validate_websocket_ticket,
)
from .audit import audit, AuditAction


class RateLimiter:
    """Bounded in-memory rate limiter with periodic cleanup."""

    def __init__(
        self,
        requests_per_minute: int = 300,
        requests_per_second: int = 50,
        max_clients: int = 10_000,
    ):
        self.rpm = requests_per_minute
        self.rps = requests_per_second
        self.max_clients = max_clients
        self._minute_requests: dict[str, list[float]] = defaultdict(list)
        self._second_requests: dict[str, list[float]] = defaultdict(list)
        self._last_cleanup: float = time.time()

    def _maybe_cleanup(self, now: float) -> None:
        if now - self._last_cleanup >= 60 or len(self._minute_requests) > self.max_clients:
            self.cleanup(now)

    def is_limited(self, client_id: str) -> tuple[bool, Optional[str]]:
        """Check whether client_id is currently over limit without recording a request."""
        now = time.time()
        self._maybe_cleanup(now)

        second_ago = now - 1
        sec = [t for t in self._second_requests.get(client_id, ()) if t > second_ago]
        if sec:
            self._second_requests[client_id] = sec
        elif client_id in self._second_requests:
            del self._second_requests[client_id]
        if len(sec) >= self.rps:
            return True, f"Rate limit exceeded: {self.rps} requests/second"

        minute_ago = now - 60
        mins = [t for t in self._minute_requests.get(client_id, ()) if t > minute_ago]
        if mins:
            self._minute_requests[client_id] = mins
        elif client_id in self._minute_requests:
            del self._minute_requests[client_id]
        if len(mins) >= self.rpm:
            return True, f"Rate limit exceeded: {self.rpm} requests/minute"

        return False, None

    def record(self, client_id: str) -> None:
        """Record a request/event for client_id."""
        now = time.time()
        self._second_requests[client_id].append(now)
        self._minute_requests[client_id].append(now)
        self._maybe_cleanup(now)

    def check(self, client_id: str) -> tuple[bool, Optional[str]]:
        """Check if request is allowed and record it if so. Returns (allowed, reason)."""
        limited, reason = self.is_limited(client_id)
        if limited:
            return False, reason
        self.record(client_id)
        return True, None

    def cleanup(self, now: Optional[float] = None):
        """Remove old entries and cap total tracked clients to prevent memory bloat."""
        if now is None:
            now = time.time()
        self._last_cleanup = now
        minute_ago = now - 60

        for client_id in list(self._minute_requests.keys()):
            recent = [t for t in self._minute_requests[client_id] if t > minute_ago]
            if recent:
                self._minute_requests[client_id] = recent
            else:
                del self._minute_requests[client_id]
                self._second_requests.pop(client_id, None)

        if len(self._minute_requests) > self.max_clients:
            # Evict oldest clients by most recent request timestamp
            ordered = sorted(
                self._minute_requests.items(),
                key=lambda item: item[1][-1] if item[1] else 0.0,
            )
            excess = len(self._minute_requests) - self.max_clients
            for client_id, _ in ordered[:excess]:
                self._minute_requests.pop(client_id, None)
                self._second_requests.pop(client_id, None)


# Path patterns that don't require authentication
# These serve HTML that handles auth via JS (token stored in localStorage)
PUBLIC_PATHS = {
    "/",           # React SPA (auth via JS)
    "/app",        # React SPA base route (auth via JS)
    "/pair-approve",  # Pair approval route (auth via JS)
    "/kb",         # Knowledge base SPA route (auth via JS)
    "/v1",         # Legacy dashboard (auth via JS)
    "/health",     # Health check (minimal info, no secrets)
    "/status",     # Server status (used by CLI from localhost)
    "/favicon.ico", # Browser favicon request
    "/apple-touch-icon.png",
    "/apple-touch-icon-precomposed.png",
    "/manifest.json",
    "/robots.txt",
    "/browser/viewer",  # Static viewer shell; its CDP socket requires a ticket
}

# Path prefixes that don't require authentication
PUBLIC_PATH_PREFIXES = [
    "/app/",         # React SPA nested routes (e.g. /app/pair-approve)
    "/kb/",          # Knowledge base SPA sub-routes
    "/static/",  # Static assets (CSS, JS)
    "/assets/",       # React SPA static assets
]

def is_public_path(path: str) -> bool:
    """Return whether an HTTP path is deliberately unauthenticated."""
    if path in PUBLIC_PATHS:
        return True
    if os.environ.get("RDC_EXPOSE_API_DOCS") == "1" and (
        path == "/openapi.json" or path.startswith("/docs") or path.startswith("/redoc")
    ):
        return True
    return any(path.startswith(prefix) for prefix in PUBLIC_PATH_PREFIXES)

# Endpoint to permission mapping
ENDPOINT_PERMISSIONS: dict[tuple[str, str], Permission] = {
    ("POST", "/auth/ws-ticket"): Permission.STATUS_READ,
    # Agents
    ("GET", "/agents"): Permission.AGENTS_READ,
    ("POST", "/agents/spawn"): Permission.AGENTS_SPAWN,
    ("POST", "/agents/{project}/stop"): Permission.AGENTS_STOP,
    ("POST", "/agents/{project}/retry"): Permission.AGENTS_SPAWN,
    ("GET", "/agents/{project}"): Permission.AGENTS_READ,
    ("GET", "/agents/{project}/logs"): Permission.LOGS_READ,
    ("POST", "/agents/{project}/assign"): Permission.AGENTS_SPAWN,
    
    # Tasks
    ("GET", "/tasks"): Permission.TASKS_READ,
    ("POST", "/tasks"): Permission.TASKS_CREATE,
    ("GET", "/tasks/{task_id}"): Permission.TASKS_READ,
    ("POST", "/tasks/{task_id}/cancel"): Permission.TASKS_CANCEL,
    ("GET", "/tasks/stats"): Permission.TASKS_READ,
    
    # Projects
    ("GET", "/projects"): Permission.PROJECTS_READ,
    
    # Status
    ("GET", "/status"): Permission.STATUS_READ,
    
    # Events
    ("GET", "/events"): Permission.LOGS_READ,
    
    # Config (admin only)
    ("GET", "/config"): Permission.CONFIG_WRITE,
    ("POST", "/config"): Permission.CONFIG_WRITE,
    # Project-scoped evidence hooks are an operator project mutation, not a
    # server-wide configuration change.
    ("POST", "/settings/evidence-providers/entire/enable"): Permission.PROJECTS_CONTROL,
    
    # Tokens (admin only)
    ("GET", "/tokens"): Permission.TOKENS_MANAGE,
    ("POST", "/tokens"): Permission.TOKENS_MANAGE,
    ("DELETE", "/tokens/{token_id}"): Permission.TOKENS_MANAGE,
    
    # Audit (admin only)
    ("GET", "/audit"): Permission.TOKENS_MANAGE,
    # Remote connectivity status
    ("GET", "/remote/status"): Permission.STATUS_READ,
}


def get_client_ip(request: Request) -> str:
    """Get the client IP, trusting proxy headers only when RDC_TRUST_PROXY=1.

    When behind a trusted reverse proxy, prefers CF-Connecting-IP if present,
    otherwise takes the rightmost X-Forwarded-For entry (appended by the proxy,
    not the client-spoofable leftmost value).
    """
    if os.environ.get("RDC_TRUST_PROXY") == "1":
        cf_ip = request.headers.get("CF-Connecting-IP")
        if cf_ip:
            return cf_ip.strip()
        forwarded = request.headers.get("X-Forwarded-For")
        if forwarded:
            return forwarded.split(",")[-1].strip()

    client = request.client
    return client.host if client else "unknown"


def get_client_id(request: Request) -> str:
    """Get a unique rate-limit identifier for the client (IP-based, unspoofable by rotating fake tokens)."""
    return f"ip:{get_client_ip(request)}"


def match_path_pattern(path: str, pattern: str) -> bool:
    """Check if a path matches a pattern with {param} placeholders."""
    path_parts = path.strip("/").split("/")
    pattern_parts = pattern.strip("/").split("/")
    
    if len(path_parts) != len(pattern_parts):
        return False
    
    for path_part, pattern_part in zip(path_parts, pattern_parts):
        if pattern_part.startswith("{") and pattern_part.endswith("}"):
            continue  # Wildcard match
        if path_part != pattern_part:
            return False
    
    return True


def get_required_permission(method: str, path: str) -> Optional[Permission]:
    """Get the permission required for an endpoint."""
    # Check exact match first
    key = (method, path)
    if key in ENDPOINT_PERMISSIONS:
        return ENDPOINT_PERMISSIONS[key]
    
    # Check pattern matches
    for (ep_method, ep_pattern), permission in ENDPOINT_PERMISSIONS.items():
        if ep_method == method and match_path_pattern(path, ep_pattern):
            return permission
    
    segment = path.strip("/").split("/", 1)[0]
    read = method in {"GET", "HEAD", "OPTIONS"}
    domain_permissions = {
        "terminals": (Permission.TERMINALS_READ, Permission.TERMINALS_CONTROL),
        "processes": (Permission.PROCESSES_READ, Permission.PROCESSES_CONTROL),
        "actions": (Permission.PROCESSES_READ, Permission.PROCESSES_CONTROL),
        "browser": (Permission.BROWSER_READ, Permission.BROWSER_CONTROL),
        "vnc": (Permission.BROWSER_READ, Permission.BROWSER_CONTROL),
        "screenshots": (Permission.CONTEXT_READ, Permission.CONTEXT_WRITE),
        "context": (Permission.CONTEXT_READ, Permission.CONTEXT_WRITE),
        "recordings": (Permission.CONTEXT_READ, Permission.CONTEXT_WRITE),
        "config": (Permission.SETTINGS_READ, Permission.CONFIG_WRITE),
        "settings": (Permission.SETTINGS_READ, Permission.CONFIG_WRITE),
        "sessions": (Permission.SESSIONS_READ, Permission.SESSIONS_CONTROL),
        "herd": (Permission.SESSIONS_READ, Permission.SESSIONS_CONTROL),
        "decision": (Permission.SESSIONS_READ, Permission.SESSIONS_CONTROL),
        "homebase": (Permission.SESSIONS_READ, Permission.SESSIONS_CONTROL),
        "channels": (Permission.SESSIONS_READ, Permission.SESSIONS_CONTROL),
        "chat": (Permission.SESSIONS_READ, Permission.SESSIONS_CONTROL),
        "conversation": (Permission.SESSIONS_READ, Permission.SESSIONS_CONTROL),
        "orchestrator": (Permission.SESSIONS_READ, Permission.SESSIONS_CONTROL),
        "projects": (Permission.PROJECTS_READ, Permission.PROJECTS_CONTROL),
        "collections": (Permission.PROJECTS_READ, Permission.PROJECTS_CONTROL),
        "recipes": (Permission.PROJECTS_READ, Permission.PROJECTS_CONTROL),
        "browse": (Permission.PROJECTS_CONTROL, Permission.PROJECTS_CONTROL),
        "activity": (Permission.LOGS_READ, Permission.LOGS_READ),
        "events": (Permission.LOGS_READ, Permission.LOGS_READ),
        "models": (Permission.SETTINGS_READ, Permission.CONFIG_WRITE),
        "caddy": (Permission.SETTINGS_READ, Permission.SYSTEM_CONTROL),
        "ports": (Permission.PROCESSES_READ, Permission.PROCESSES_CONTROL),
        "pinchtab": (Permission.BROWSER_READ, Permission.BROWSER_CONTROL),
        "tasks": (Permission.TASKS_READ, Permission.TASKS_CREATE),
        "voice": (Permission.VOICE_CONTROL, Permission.VOICE_CONTROL),
        "stt": (Permission.VOICE_CONTROL, Permission.VOICE_CONTROL),
        "tts": (Permission.VOICE_CONTROL, Permission.VOICE_CONTROL),
        "admin": (Permission.SYSTEM_CONTROL, Permission.SYSTEM_CONTROL),
        "workers": (Permission.WORKERS_READ, Permission.SYSTEM_CONTROL),
        "auth": (Permission.STATUS_READ, Permission.STATUS_READ),
        "state": (Permission.STATUS_READ, Permission.STATE_CONTROL),
        "debug": (Permission.STATUS_READ, Permission.STATE_CONTROL),
    }
    if segment in domain_permissions:
        return domain_permissions[segment][0 if read else 1]
    return Permission.SYSTEM_CONTROL


def is_websocket_origin_allowed(origin: str | None, host: str, configured: str = "") -> bool:
    """Allow explicit development origins or the same public host serving RDC."""
    if not origin:
        return True
    allowed_origins = {
        "http://127.0.0.1:8420", "http://localhost:8420",
        "http://127.0.0.1:5173", "http://localhost:5173",
        *(item.strip() for item in configured.split(",") if item.strip()),
    }
    if origin in allowed_origins:
        return True
    parsed = urlparse(origin)
    return parsed.scheme in {"http", "https"} and parsed.netloc.lower() == host.lower()


async def authenticate_websocket(websocket: WebSocket, permission: Permission) -> TokenInfo | None:
    """Authenticate and authorize a WebSocket before accepting it."""
    origin = websocket.headers.get("origin")
    configured = os.environ.get("RDC_ALLOWED_ORIGINS", "")
    if os.environ.get("RDC_TRUST_PROXY") == "1":
        public_host = websocket.headers.get("x-forwarded-host") or websocket.headers.get("host", "")
    else:
        public_host = websocket.headers.get("host", "")
    public_host = public_host.split(",", 1)[0].strip()
    if not is_websocket_origin_allowed(origin, public_host, configured):
        await websocket.close(code=4403, reason="Origin not allowed")
        return None
    ticket = websocket.query_params.get("ticket", "")
    token_info = validate_websocket_ticket(ticket, websocket.url.path) if ticket else None
    if not token_info:
        auth_header = websocket.headers.get("authorization", "")
        token = auth_header[7:] if auth_header.startswith("Bearer ") else auth_header
        token_info = get_auth_manager().validate_token(token) if token else None
    if not token_info:
        await websocket.close(code=4401, reason="Authentication required")
        return None
    if not get_auth_manager().has_permission(token_info, permission):
        await websocket.close(code=4403, reason="Permission denied")
        return None
    return token_info


class AuthMiddleware(BaseHTTPMiddleware):
    """Authentication and authorization middleware."""
    
    def __init__(self, app, auth_enabled: bool = True):
        super().__init__(app)
        self.auth_enabled = auth_enabled
        self.auth_manager = get_auth_manager()
        self.rate_limiter = RateLimiter()
        self.auth_failure_limiter = RateLimiter(requests_per_minute=20, requests_per_second=5)

    async def dispatch(self, request: Request, call_next: Callable):
        # Generate request ID for tracing
        request_id = secrets.token_hex(8)
        request.state.request_id = request_id

        path = request.url.path
        method = request.method
        client_ip = get_client_ip(request)
        client_id = get_client_id(request)

        # Rate limiting
        allowed, reason = self.rate_limiter.check(client_id)
        if not allowed:
            audit(
                AuditAction.SECURITY_RATE_LIMIT,
                actor_type="client",
                actor_id=client_id,
                actor_ip=client_ip,
                request_id=request_id,
                channel="api",
                status="denied",
                error=reason,
            )
            return JSONResponse(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                content={"detail": reason},
            )

        # Skip auth for public paths
        if is_public_path(path):
            return await call_next(request)

        # Device pairing:
        # - Public: POST /auth/pair, GET /auth/pair/{id}, POST /auth/pair/claim
        # - Authenticated: POST /auth/pair/pin, POST /auth/pair/{id}/approve
        if path in {"/auth/pair", "/auth/pair/claim"} or (
            path.startswith("/auth/pair/")
            and path != "/auth/pair/pin"
            and not path.endswith("/approve")
        ):
            return await call_next(request)

        # Skip auth if disabled (dev mode)
        if not self.auth_enabled:
            request.state.token_info = None
            return await call_next(request)

        # Check for auth token (deny-by-default for all non-public HTTP routes).
        # Validate a presented token BEFORE consulting auth_failure_limiter so
        # bad requests from the same IP (e.g. behind a loopback tunnel) can never
        # lock out the owner's valid token.
        auth_header = request.headers.get("Authorization", "")
        if not auth_header:
            return JSONResponse(
                status_code=status.HTTP_401_UNAUTHORIZED,
                content={"detail": "Authentication required"},
                headers={"WWW-Authenticate": "Bearer"},
            )

        token_info = self.auth_manager.validate_token(auth_header)
        if not token_info:
            allowed_fail, auth_reason = self.auth_failure_limiter.check(client_id)
            if not allowed_fail:
                audit(
                    AuditAction.SECURITY_RATE_LIMIT,
                    actor_type="client",
                    actor_id=client_id,
                    actor_ip=client_ip,
                    request_id=request_id,
                    channel="api",
                    status="denied",
                    error=f"Auth failure {auth_reason}",
                )
                return JSONResponse(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    content={"detail": "Too many failed authentication attempts"},
                )
            audit(
                AuditAction.AUTH_LOGIN_FAILED,
                actor_type="client",
                actor_id=client_id,
                actor_ip=client_ip,
                request_id=request_id,
                channel="api",
                status="denied",
                error="Invalid or expired token",
            )
            return JSONResponse(
                status_code=status.HTTP_401_UNAUTHORIZED,
                content={"detail": "Invalid or expired token"},
                headers={"WWW-Authenticate": "Bearer"},
            )

        # Check permission
        required_permission = get_required_permission(method, path)
        if required_permission:
            if not self.auth_manager.has_permission(token_info, required_permission):
                audit(
                    AuditAction.AUTH_DENIED,
                    actor_type="user",
                    actor_id=token_info.id,
                    actor_ip=client_ip,
                    request_id=request_id,
                    channel="api",
                    status="denied",
                    error=f"Missing permission: {required_permission.value}",
                    resource_type="endpoint",
                    resource_id=path,
                )
                return JSONResponse(
                    status_code=status.HTTP_403_FORBIDDEN,
                    content={"detail": f"Permission denied: {required_permission.value}"},
                )

        # Store info in request state for handlers
        request.state.token_info = token_info
        request.state.client_ip = client_ip

        return await call_next(request)


def require_permission(permission: Permission):
    """Decorator to require a specific permission for an endpoint."""
    def decorator(func: Callable):
        async def wrapper(request: Request, *args, **kwargs):
            token_info = getattr(request.state, "token_info", None)
            if not token_info:
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Authentication required",
                )
            
            auth_manager = get_auth_manager()
            if not auth_manager.has_permission(token_info, permission):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail=f"Permission denied: {permission.value}",
                )
            
            return await func(request, *args, **kwargs)
        
        return wrapper
    return decorator
