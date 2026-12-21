"""FastAPI server for RDC Command Center."""

import asyncio
import json
import logging
import os
import re
import shlex
import subprocess
import sys
import time
import secrets
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

from fastapi import FastAPI, WebSocket, WebSocketDisconnect, HTTPException, Request, UploadFile, File, Form, Body, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, HTMLResponse, FileResponse
from pydantic import BaseModel, Field

from .debug_page import DEBUG_PAGE_HTML

from .config import Config, ensure_rdc_home, get_rdc_home
from .agents import AgentManager, AgentStatus
from .events import EventBus, Event, get_event_bus
from .events.bus import EventType
from .state_machine import get_state_machine, init_state_machine, MachineEvent
from .vault import get_secret
from .auth import get_auth_manager, issue_websocket_ticket, Permission, TokenInfo, Role
from .audit import audit, AuditAction, get_audit_logger
from .middleware import AuthMiddleware, authenticate_websocket
from .db import init_databases, close_databases, TaskRepository, EventRepository
from .db.repositories import get_project_repo, get_event_repo, resolve_project_id
from .orchestrator import Orchestrator, set_orchestrator


# Pydantic models for API
class SpawnRequest(BaseModel):
    project: str
    provider: str | None = None
    task: str | None = None
    worktree: str | None = None


class TaskRequest(BaseModel):
    project: str | None = None
    description: str = ""
    priority: str = "normal"
    requires_review: bool = False  # If true, task goes to awaiting_review first
    review_prompt: str | None = None  # What to show reviewer
    parent_task_id: str | None = None  # For task chaining
    recipe_id: str | None = None  # If set, description is rendered from recipe
    model: str | None = None  # cursor-agent model id (e.g. "opus-4.6", "sonnet-4.6")
    provider: str | None = None  # "cursor" (default), "web" (web-native agent)


class AssignRequest(BaseModel):
    task: str


class WebSocketTicketRequest(BaseModel):
    path: str


# Global state
config: Config | None = None
agent_manager: AgentManager | None = None
task_repo: TaskRepository | None = None
event_repo: EventRepository | None = None
event_bus: EventBus | None = None
orchestrator: Orchestrator | None = None
process_manager = None
caddy_manager = None
vnc_manager = None
telegram_bot = None
email_channel = None
auth_manager = None
connected_clients: set[WebSocket] = set()
_shutdown_event: asyncio.Event = asyncio.Event()  # Set by /admin/restart so WS handlers exit promptly
MAX_CONTEXT_UPLOAD_BYTES = 25 * 1024 * 1024


class _RedactQueryCredentials(logging.Filter):
    _pattern = re.compile(r"([?&](?:token|ticket)=)[^&\s\"]+")

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = self._pattern.sub(r"\1[REDACTED]", record.msg)
        if record.args:
            record.args = tuple(
                self._pattern.sub(r"\1[REDACTED]", value) if isinstance(value, str) else value
                for value in record.args
            )
        return True


def _install_log_redaction() -> None:
    redactor = _RedactQueryCredentials()
    for logger_name in ("uvicorn.access", "uvicorn.error"):
        target = logging.getLogger(logger_name)
        target.addFilter(redactor)
        for handler in target.handlers:
            handler.addFilter(redactor)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Startup and shutdown logic."""
    global config, agent_manager, task_repo, event_repo, event_bus, orchestrator, process_manager, caddy_manager, vnc_manager, telegram_bot, email_channel, auth_manager
    
    ensure_rdc_home()
    _shutdown_event.clear()
    _install_log_redaction()
    
    # Initialize SQLite databases
    init_databases()
    from .conversation import init_conversation_schema
    init_conversation_schema()
    task_repo = TaskRepository()
    event_repo = EventRepository()
    from .db import get_agent_run_repo
    try:
        get_agent_run_repo().reconcile_orphaned_runs()
    except Exception as e:
        logger.warning(f"Failed to reconcile agent runs on startup: {e}")

    # Ensure the #system workstream exists — control-plane intent routing
    # depends on it. Migration seeds it on fresh DBs; this is a belt-and-
    # braces check for older DBs or post-deletion recovery.
    try:
        from .channel_manager import get_channel_manager
        get_channel_manager().ensure_system_channel()
    except Exception:
        logger.exception("Failed to ensure #system channel on startup")
    
    config = Config.load()
    agent_manager = AgentManager(config)
    event_bus = get_event_bus()
    auth_manager = get_auth_manager()
    
    # Initialize state machine
    state_machine = await init_state_machine()
    
    # Initialize process manager
    from .processes import get_process_manager
    process_manager = get_process_manager()
    
    # Initialize VNC manager
    from .vnc import get_vnc_manager
    vnc_manager = get_vnc_manager()
    
    # Register process event handlers for real-time updates
    def on_process_event(event_name: str):
        def handler(process_id: str, *args):
            # Broadcast to WebSocket clients
            import asyncio
            state = process_manager.get(process_id)
            if state:
                msg = {
                    "type": f"process.{event_name}",
                    "process_id": process_id,
                    "project": state.project,
                    "status": state.status.value,
                    "error": state.error,
                }
                for client in list(connected_clients):
                    try:
                        asyncio.create_task(client.send_json(msg))
                    except Exception:
                        connected_clients.discard(client)
        return handler
    
    process_manager.on("started", on_process_event("started"))
    process_manager.on("stopped", on_process_event("stopped"))
    process_manager.on("exited", on_process_event("exited"))

    main_loop = asyncio.get_running_loop()

    # Initialize Caddy reverse proxy if configured
    if config.caddy.enabled:
        from .caddy import CaddyManager, set_caddy_manager, sanitize_subdomain
        caddy_manager = CaddyManager(config.caddy)
        set_caddy_manager(caddy_manager)
        if await caddy_manager.start():
            # Add routes for already-running processes
            for p in process_manager.list():
                if p.status.value == "running" and p.port:
                    sub = sanitize_subdomain(p.project, p.name)
                    await caddy_manager.add_route(p.id, sub, p.port)

            def _schedule_caddy(coro):
                if main_loop.is_running():
                    main_loop.call_soon_threadsafe(asyncio.ensure_future, coro)
                else:
                    coro.close()

            # Hook process events to manage routes dynamically (thread-safe: ProcessManager emits from worker threads)
            def on_caddy_started(process_id: str, state):
                if state.port:
                    sub = sanitize_subdomain(state.project, state.name)
                    _schedule_caddy(caddy_manager.add_route(process_id, sub, state.port))

            def on_caddy_stopped(process_id: str, *args):
                _schedule_caddy(caddy_manager.remove_route(process_id))

            process_manager.on("started", on_caddy_started)
            process_manager.on("stopped", on_caddy_stopped)
            process_manager.on("exited", on_caddy_stopped)
        else:
            caddy_manager = None
            set_caddy_manager(None)

    # Initialize Tailscale Serve per-port dev previews if enabled (works alongside or without Caddy)
    if config.remote.tailscale_previews and (
        config.remote.provider == "tailscale" or config.remote.tailscale_hostname
    ):
        from .remote import TailscalePreviewManager, get_tailscale_status, set_tailscale_preview_manager

        ts_host = config.remote.tailscale_hostname
        if not ts_host:
            ts_info = get_tailscale_status()
            if ts_info.get("running") and ts_info.get("dns_name"):
                ts_host = ts_info["dns_name"]
        if ts_host:
            ts_preview_mgr = TailscalePreviewManager(hostname=ts_host)
            if ts_preview_mgr.available:
                set_tailscale_preview_manager(ts_preview_mgr)
                for p in process_manager.list():
                    if p.status.value == "running" and p.port:
                        await ts_preview_mgr.add_route(p.id, p.port)

                def _schedule_ts(coro):
                    if main_loop.is_running():
                        main_loop.call_soon_threadsafe(asyncio.ensure_future, coro)
                    else:
                        coro.close()

                def on_ts_started(process_id: str, state):
                    if state.port:
                        _schedule_ts(ts_preview_mgr.add_route(process_id, state.port))

                def on_ts_stopped(process_id: str, *args):
                    _schedule_ts(ts_preview_mgr.remove_route(process_id))

                process_manager.on("started", on_ts_started)
                process_manager.on("stopped", on_ts_stopped)
                process_manager.on("exited", on_ts_stopped)

    # Initialize orchestrator
    orchestrator = Orchestrator(
        config=config,
        agent_manager=agent_manager,
        task_repo=task_repo,
        event_repo=event_repo,
    )
    orchestrator.set_loop(main_loop)
    set_orchestrator(orchestrator)
    try:
        from .terminal import get_terminal_manager
        get_terminal_manager().set_loop(main_loop)
    except Exception:
        logger.warning("Failed to attach event loop to TerminalManager", exc_info=True)
    try:
        from .session_manager import get_session_manager
        get_session_manager().set_loop(main_loop)
    except Exception:
        logger.warning("Failed to attach event loop to SessionManager", exc_info=True)
    
    # Create initial admin token if none exist
    if not auth_manager.has_any_tokens():
        token, info = auth_manager.create_initial_admin_token()
        if sys.stdout.isatty():
            print("\n" + "=" * 60)
            print("INITIAL ADMIN TOKEN CREATED")
            print("=" * 60)
            print(f"Token: {token}")
            print("\nSave this token! It will not be shown again.")
            print("Use it to authenticate API requests:")
            print("  curl -H 'Authorization: Bearer <token>' http://...")
            print("=" * 60 + "\n")
        else:
            # Never write plaintext admin tokens into daemon log files;
            # persist to a 0600 one-time bootstrap file instead.
            from .vault import _write_private_text
            bootstrap_path = get_rdc_home() / ".initial-admin-token"
            _write_private_text(bootstrap_path, f"{token}\n")
            logger.info(
                "Initial admin token created and saved to %s (mode 0600). "
                "Read it once and delete the file, or run 'rdc token create'.",
                bootstrap_path,
            )
        
        audit(
            AuditAction.AUTH_TOKEN_CREATED,
            actor_type="system",
            resource_type="token",
            resource_id=info.id,
            metadata={"name": info.name, "role": info.role.value},
        )
    
    # Recover active sessions from previous server run
    try:
        from .session_manager import get_session_manager
        get_session_manager().recover_sessions()
    except Exception:
        logger.debug("Session recovery failed", exc_info=True)

    # Subscribe to events to broadcast to WebSocket clients
    @event_bus.subscribe()
    async def broadcast_event(event: Event):
        if connected_clients:
            message = event.to_json()
            dead_clients: set[WebSocket] = set()
            for client in list(connected_clients):
                try:
                    await client.send_text(message)
                except Exception:
                    dead_clients.add(client)
            connected_clients.difference_update(dead_clients)
    
    # Start Telegram bot if configured (optional: server can run without network)
    if config.channels.telegram.enabled:
        token = get_secret("TELEGRAM_BOT_TOKEN") or config.channels.telegram.token
        if token:
            try:
                from .channels.telegram import TelegramBot

                dashboard_url = config.channels.telegram.dashboard_url if hasattr(config.channels.telegram, 'dashboard_url') else None

                telegram_bot = TelegramBot(
                    token=token,
                    allowed_users=config.channels.telegram.allowed_users,
                    on_command=handle_telegram_command,
                    dashboard_url=dashboard_url,
                )
                await telegram_bot.start()
            except Exception as e:
                import logging
                logging.getLogger(__name__).warning(
                    "Telegram bot failed to start (no network?): %s. Server running without Telegram.",
                    e,
                )
                telegram_bot = None

    # Start email channel if configured
    if config.channels.email.enabled:
        try:
            from .channels.email import EmailChannel

            email_user = get_secret("RDC_EMAIL_USER") or config.channels.email.username
            email_pass = get_secret("RDC_EMAIL_PASSWORD") or config.channels.email.password

            if email_user and email_pass:
                email_cfg = config.channels.email.model_copy(
                    update={"username": email_user, "password": email_pass}
                )

                async def _handle_email_message(ctx: dict) -> dict:
                    """Route inbound email through orchestrator."""
                    from .intent import (
                        get_intent_engine,
                        get_action_executor,
                        build_orchestrator_context,
                        TOOLS_WITH_OUTPUT,
                    )

                    project = ctx.get("thread_project_id")
                    # Build orchestrator message from email context
                    thread_context = ""
                    if ctx.get("thread_condensed_context"):
                        thread_context = f"\n\nThread context: {ctx['thread_condensed_context']}"

                    attachments_info = ""
                    if ctx.get("attachments"):
                        files = ", ".join(a["filename"] for a in ctx["attachments"])
                        attachments_info = f"\n\nAttachments: {files}"

                    message = (
                        f"[Email from {ctx['from']}] "
                        f"Subject: {ctx['subject']}\n\n"
                        f"{ctx.get('body', '')}"
                        f"{thread_context}"
                        f"{attachments_info}"
                    )

                    engine = get_intent_engine()
                    executor = get_action_executor()
                    orch_ctx = build_orchestrator_context(project, None, "email")

                    result = await engine.process(message, orch_ctx)

                    # Execute actions the engine didn't already run inside the tool loop.
                    task_id = None
                    resolved_project = project
                    for action in result.actions:
                        if action.name in TOOLS_WITH_OUTPUT:
                            outcome = action.result or {
                                "action": action.name,
                                "success": True,
                                "type": "server",
                                **action.params,
                            }
                        else:
                            outcome = await executor.execute(action.name, action.params, orch_ctx)
                        if outcome.get("action") == "create_task" and outcome.get("task_id"):
                            task_id = outcome["task_id"]
                        if outcome.get("project"):
                            resolved_project = outcome["project"]

                    condensed = result.response[:500] if result.response else None

                    return {
                        "task_id": task_id,
                        "project_id": resolved_project,
                        "condensed_context": condensed,
                        "response": result.response,
                    }

                email_channel = EmailChannel(
                    config=email_cfg,
                    on_message=_handle_email_message,
                )
                await email_channel.start()
                logger.info("Email channel started")
            else:
                logger.warning(
                    "Email channel enabled but missing credentials. Need: RDC_EMAIL_USER, RDC_EMAIL_PASSWORD"
                )
        except Exception as e:
            logger.warning("Email channel failed to start: %s", e)
            email_channel = None

    # Start the orchestrator (auto-assigns tasks to agents)
    if config.agents.auto_spawn:
        await orchestrator.start()
    
    # Ensure all existing projects have a default channel
    try:
        from .channel_manager import get_channel_manager
        from .db.repositories import ProjectRepository
        cm = get_channel_manager()
        for proj in ProjectRepository().list():
            cm.ensure_project_channel(proj.id, proj.name)
    except Exception as e:
        logger.warning(f"Channel sync for existing projects failed: {e}")

    # Re-attach to any relay terminal sessions that survived the last shutdown
    from .terminal import get_terminal_manager as _get_tm
    from .state_machine import get_state_machine
    await _get_tm().rediscover_sessions()

    # Reconcile orphaned sessions AFTER relay rediscovery so sessions whose
    # terminal relays survived the restart stay in 'running' state.
    try:
        from .session_manager import get_session_manager
        recovered_sessions = get_session_manager().reconcile_orphaned_sessions()
        if recovered_sessions:
            logger.info(f"Reconciled {recovered_sessions} orphaned running session(s) on startup")
    except Exception as e:
        logger.warning(f"Failed to reconcile sessions on startup: {e}")

    def _schedule_broadcast_on_stop(_session_id: str):
        try:
            loop = asyncio.get_event_loop()
            asyncio.ensure_future(get_state_machine()._broadcast_state(), loop=loop)
        except Exception:
            pass

    _get_tm()._on_session_stopped = _schedule_broadcast_on_stop

    # Register SIGUSR1 handler so CLI commands (e.g. `rdc add .`) can trigger an
    # immediate dashboard channel/project refresh without needing an HTTP token.
    try:
        import signal as _signal

        _loop = asyncio.get_running_loop()

        def _on_sigusr1():
            async def _refresh_dashboards():
                try:
                    sm = get_state_machine()
                    await sm._broadcast({"type": "projects_changed"})
                    await sm._broadcast_state()
                except Exception:
                    logger.debug("SIGUSR1 dashboard refresh failed", exc_info=True)

            asyncio.ensure_future(_refresh_dashboards())

        _loop.add_signal_handler(_signal.SIGUSR1, _on_sigusr1)
        # Record active worker PID so CLI commands can signal the worker even under --reload
        try:
            worker_pid_path = get_rdc_home() / "worker.pid"
            worker_pid_path.parent.mkdir(parents=True, exist_ok=True)
            worker_pid_path.write_text(str(os.getpid()))
        except OSError:
            pass
    except (NotImplementedError, AttributeError, ValueError, RuntimeError):
        pass

    # Emit server started event
    event_bus.emit(EventType.SERVER_STARTED)

    from .channel_manager import emit
    emit("system.server_started", data={"version": "0.1.1"})
    
    try:
        yield
    finally:
        # Cleanup runs on normal shutdown and on Ctrl+C (cancellation)
        if orchestrator:
            try:
                await orchestrator.stop()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Orchestrator stop error")
        if telegram_bot:
            try:
                await asyncio.wait_for(telegram_bot.stop(), timeout=10.0)
            except asyncio.TimeoutError:
                logger.warning("Telegram bot stop timed out after 10s")
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Telegram bot stop error")
        if email_channel:
            try:
                await email_channel.stop()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Email channel stop error")
        if caddy_manager:
            try:
                await caddy_manager.stop()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Caddy stop error")
        try:
            from .remote import get_tailscale_preview_manager, set_tailscale_preview_manager
            ts_preview_mgr = get_tailscale_preview_manager()
            if ts_preview_mgr:
                await ts_preview_mgr.stop()
                set_tailscale_preview_manager(None)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Tailscale preview cleanup error")
        if vnc_manager:
            vnc_manager.stop_all()
        try:
            from .browser import get_browser_manager
            await get_browser_manager().stop_all()
        except asyncio.CancelledError:
            raise
        except Exception:
            pass
        if process_manager:
            process_manager.stop_all()
        # Destroy all terminal sessions so background PTY tasks don't block shutdown
        from .terminal import get_terminal_manager
        get_terminal_manager().destroy_all()
        event_bus.emit(EventType.SERVER_STOPPED)
        close_databases()
        from . import browser as browser_module
        from . import channel_manager as channel_module
        from . import processes as processes_module
        from . import session_manager as session_module
        from . import state_machine as state_machine_module
        from . import streaming as streaming_module
        from . import terminal as terminal_module
        from . import vnc as vnc_module
        from .events import bus as event_bus_module

        browser_module._browser_manager = None
        channel_module._channel_manager = None
        processes_module._process_manager = None
        session_module._manager = None
        state_machine_module._machine = None
        streaming_module._stream_manager = None
        terminal_module._terminal_manager = None
        vnc_module._vnc_manager = None
        event_bus_module._bus = None


_TELEGRAM_PENDING_DRAFTS: dict[int, str] = {}


async def handle_telegram_command(command: str, args: str, user_id: int) -> Any:
    """Handle commands from Telegram for goal sessions, workstreams, and reviews."""
    from .session_manager import get_session_manager, SessionStatus
    from .processes import get_process_manager
    from .channel_manager import get_channel_manager
    from .db.repositories import get_project_repo, resolve_project_id
    from .brief import build_homebase_brief

    sm = get_session_manager()

    try:
        if command == "status":
            all_sessions = sm.list_all(limit=50)
            running_sessions = [s for s in all_sessions if s.status == SessionStatus.RUNNING]
            verifying_sessions = [s for s in all_sessions if s.status == SessionStatus.VERIFYING]
            pending_sessions = [s for s in all_sessions if s.status == SessionStatus.PENDING]
            waiting_sessions = [s for s in all_sessions if s.status == SessionStatus.WAITING]

            db = sm._db()
            approval_row = db.execute("SELECT COUNT(*) as count FROM session_approvals WHERE status = 'pending'").fetchone()
            approval_count = approval_row["count"] if approval_row else 0

            pm = get_process_manager()
            processes = pm.list() if pm else []
            running_procs = len([p for p in processes if p.status == "running"])

            from .agent_herd import get_agent_herd_manager
            herd = get_agent_herd_manager()
            herd_workers = herd.list_workers()
            herd_tasks = herd.list_tasks()
            todo_count = len([t for t in herd_tasks if t.status == "todo"])

            review_badge = f" ({len(verifying_sessions)})" if verifying_sessions else ""
            approval_badge = f" ({approval_count})" if approval_count else ""

            buttons = [
                [(f"🤖 Agents ({len(herd_workers)})", "show_agents"), (f"📋 Tasks ({todo_count})", "show_tasks")],
                [("🎯 Sessions", "show_sessions"), (f"🔍 Reviews{review_badge}", "show_reviews")],
                [("⚡ New Goal", "show_projects"), ("🧭 Brief Me", "show_brief")],
            ]
            if approval_count:
                buttons.insert(0, [(f"⚠️ Approvals Pending{approval_badge}", "show_approvals")])
            buttons.append([("📁 Projects", "show_projects"), ("⚙️ Services", "show_processes")])
            buttons.append([("🔄 Refresh", "refresh_status")])

            text = (
                "📊 *RDC Command Center Status*\n\n"
                f"🤖 *Resident Agents:* `{len(herd_workers)}` active · `{todo_count}` todo cards\n"
                f"🎯 *Goal Sessions:*\n"
                f"• `{len(running_sessions)}` running, `{len(verifying_sessions)}` awaiting review 🔍\n"
                f"• `{len(pending_sessions)}` queued, `{len(waiting_sessions)}` waiting input\n\n"
                f"⚠️ *Approvals Pending:* `{approval_count}`\n"
                f"⚙️ *Services:* `{running_procs}` running / `{len(processes)}` total\n"
                f"👥 *Connected Clients:* `{len(connected_clients)}`"
            )
            return {"text": text, "buttons": buttons}

        elif command == "agents":
            from .agent_herd import get_agent_herd_manager

            herd = get_agent_herd_manager()
            workers = herd.list_workers()
            if not workers:
                return {
                    "text": "🤖 *Resident Agents*\n\nNo local agents running right now.\n\nStart an agent on your laptop in Agent Mode, or queue tasks with `/todo <title>`.",
                    "buttons": [
                        [("📋 Tasks", "show_tasks"), ("➕ Add Task", "add_task_prompt:")],
                        [("⬅️ Main Menu", "main_menu")],
                    ],
                }

            tasks = herd.list_tasks()
            in_prog_by_agent = {
                t.agent_id: t for t in tasks if t.status == "in_progress" and t.agent_id
            }
            todo_count = len([t for t in tasks if t.status == "todo"])

            lines = [f"🤖 *Resident Agents ({len(workers)})*\n"]
            buttons = []
            for w in workers[:6]:
                w_dict = w.to_dict()
                t_state = w_dict.get("terminal_state", "none")
                icon = (
                    "🔵"
                    if t_state == "streaming" or w.status == "working"
                    else "🟢"
                    if t_state == "idle"
                    else "🔴"
                    if t_state == "exited"
                    else "⚪"
                )
                active_task = in_prog_by_agent.get(w.id)
                task_note = f" · `{active_task.id}`" if active_task else ""
                state_label = {
                    "streaming": "working",
                    "idle": "ready",
                    "exited": "exited",
                }.get(t_state, "standby")
                lines.append(f"{icon} *{w.name}* (`{w.project}`) — _{state_label}_{task_note}")
                if active_task:
                    lines.append(f"    📌 _{active_task.title[:60]}_")
                else:
                    tail = herd.get_worker_clean_tail(w.id, max_lines=2)
                    if tail:
                        lines.append(f"    `{tail[-1][:70]}`")
                row = [
                    (f"👀 Update", f"agent_peek:{w.id}"),
                    (f"💬 Send", f"agent_send_prompt:{w.id}"),
                ]
                if active_task:
                    row.append(("✅ Done", f"agent_done_task:{active_task.id}"))
                elif todo_count > 0:
                    row.append(("⚡ Pull", f"agent_pull:{w.id}"))
                buttons.append(row)

            buttons.append([("📋 Tasks", "show_tasks"), ("🔄 Refresh", "show_agents")])
            buttons.append([("⬅️ Main Menu", "main_menu")])
            return {"text": "\n".join(lines), "buttons": buttons}

        elif command == "agent_peek":
            from .agent_herd import get_agent_herd_manager

            herd = get_agent_herd_manager()
            worker = herd.get(args.strip())
            if not worker:
                return "❌ Agent not found."
            w_dict = worker.to_dict()
            t_state = w_dict.get("terminal_state", "none")
            tail = herd.get_worker_clean_tail(worker.id, max_lines=16)
            tasks = herd.list_tasks(channel_id=worker.channel_id, project=worker.project)
            active_task = next(
                (t for t in tasks if t.status == "in_progress" and t.agent_id == worker.id),
                None,
            )

            lines = [f"🤖 *{worker.name}* (`{worker.project}`) · _{t_state}_"]
            if active_task:
                lines.append(f"📌 *Task:* `{active_task.id}` — _{active_task.title}_")
            lines.append("")
            if tail:
                lines.append("*Latest Output:*")
                lines.append("```")
                lines.extend(tail)
                lines.append("```")
            else:
                lines.append("_No recent output captured yet._")

            buttons = [
                [
                    ("👍 Yes (y)", f"agent_quick_key:{worker.id}|y"),
                    ("↩️ Enter", f"agent_quick_key:{worker.id}|"),
                    ("💬 Send", f"agent_send_prompt:{worker.id}"),
                ],
                [("⚡ Pull Task", f"agent_pull:{worker.id}"), ("🔄 Refresh", f"agent_peek:{worker.id}")],
                [("⬅️ Agents", "show_agents")],
            ]
            if active_task:
                buttons[1].insert(0, ("✅ Mark Done", f"agent_done_task:{active_task.id}"))
            return {"text": "\n".join(lines), "buttons": buttons}

        elif command == "agent_quick_key":
            from .agent_herd import get_agent_herd_manager

            agent_id, key_text = args.split("|", 1)
            herd = get_agent_herd_manager()
            res = herd.send_to_worker(agent_id.strip(), key_text)
            w_name = (res.get("worker") or {}).get("name", agent_id)
            label = key_text or "Enter"
            return {
                "text": f"⌨️ Sent `{label}` to `{w_name}`",
                "buttons": [[("👀 Update", f"agent_peek:{agent_id.strip()}"), ("⬅️ Agents", "show_agents")]],
            }

        elif command == "agent_done_task":
            from .agent_herd import get_agent_herd_manager

            herd = get_agent_herd_manager()
            card = herd.update_task(args.strip(), status="done", result_note="Completed via Telegram")
            return {
                "text": f"✅ *Task Completed*\n\n`{card.id}`: _{card.title}_",
                "buttons": [[("🤖 Agents", "show_agents"), ("📋 Tasks", "show_tasks")]],
            }

        elif command == "herd_tasks":
            from .agent_herd import get_agent_herd_manager

            herd = get_agent_herd_manager()
            tasks = herd.list_tasks()
            todo = [t for t in tasks if t.status == "todo"]
            in_prog = [t for t in tasks if t.status == "in_progress"]
            done = [t for t in tasks if t.status == "done"]

            lines = [
                f"📋 *Herd Task Board* (`{len(todo)}` todo · `{len(in_prog)}` active · `{len(done)}` done)\n"
            ]
            if in_prog:
                lines.append("*🔵 In Progress:*")
                for t in in_prog[:4]:
                    lines.append(f"• `{t.id}` ({t.project}) {t.title[:55]}")
                lines.append("")
            if todo:
                lines.append("*⏳ To Do (Queue):*")
                for t in todo[:6]:
                    lines.append(f"• `{t.id}` ({t.project}) {t.title[:55]}")
                lines.append("")
            if not todo and not in_prog:
                lines.append("_Queue is empty. Tap ➕ Add Task or send `/todo <title>`._\n")

            buttons = [
                [("➕ Add Task", "add_task_prompt:"), ("🤖 Agents", "show_agents")],
                [("🔄 Refresh", "show_tasks"), ("⬅️ Main Menu", "main_menu")],
            ]
            return {"text": "\n".join(lines), "buttons": buttons}

        elif command == "draft_to_task":
            draft = _TELEGRAM_PENDING_DRAFTS.pop(user_id, "").strip()
            if not draft:
                return "No pending message draft found."
            return await handle_telegram_command("add_task", draft, user_id)

        elif command == "draft_to_agent":
            draft = _TELEGRAM_PENDING_DRAFTS.pop(user_id, "").strip()
            if not draft:
                return "No pending message draft found."
            return await handle_telegram_command("agent_send", draft, user_id)

        elif command == "draft_to_goal":
            draft = _TELEGRAM_PENDING_DRAFTS.pop(user_id, "").strip()
            if not draft:
                return "No pending message draft found."
            db_projects = get_project_repo().list()
            if not db_projects:
                return "❌ No projects registered to run a goal session."
            return await handle_telegram_command("goal", f"{db_projects[0].name} {draft}", user_id)

        elif command == "agent_pull":
            from .agent_herd import get_agent_herd_manager

            herd = get_agent_herd_manager()
            try:
                res = herd.pull_next_task_for_worker(args.strip())
            except ValueError as exc:
                return {
                    "text": f"ℹ️ {exc}",
                    "buttons": [[("➕ Add Task", "add_task_prompt:"), ("🤖 Agents", "show_agents")]],
                }
            if res.get("task"):
                t = res["task"]
                return {
                    "text": f"⚡ *Task Pulled*\n\n`{t['id']}` sent to `{res['worker']['name']}`:\n_{t['title']}_",
                    "buttons": [[("🤖 Agents", "show_agents"), ("📋 Tasks", "show_tasks")]],
                }
            return {
                "text": f"ℹ️ {res.get('message', 'No Todo tasks available.')}",
                "buttons": [[("➕ Add Task", "add_task_prompt:"), ("🤖 Agents", "show_agents")]],
            }

        elif command == "agent_send":
            from .agent_herd import get_agent_herd_manager

            herd = get_agent_herd_manager()
            workers = herd.list_workers()
            if not workers:
                return "❌ No active resident agents running. Start one on your laptop or queue `/todo <task>`."
            target = workers[0]
            herd.send_to_worker(target.id, args.strip())
            return {
                "text": f"💬 *Sent to* `{target.name}`\n\n`{args.strip()[:200]}`",
                "buttons": [[("🤖 Agents", "show_agents"), ("⬅️ Main Menu", "main_menu")]],
            }

        elif command == "agent_send_id":
            from .agent_herd import get_agent_herd_manager

            agent_id, text = args.split("|", 1)
            herd = get_agent_herd_manager()
            res = herd.send_to_worker(agent_id.strip(), text.strip())
            w_name = (res.get("worker") or {}).get("name", agent_id)
            return {
                "text": f"💬 *Sent to* `{w_name}`\n\n`{text.strip()[:200]}`",
                "buttons": [[("🤖 Agents", "show_agents"), ("⬅️ Main Menu", "main_menu")]],
            }

        elif command == "add_task":
            from .agent_herd import get_agent_herd_manager

            if "|" in args:
                project, title = args.split("|", 1)
                project = project.strip()
                title = title.strip()
            else:
                project = ""
                title = args.strip()

            if not project:
                db_projects = get_project_repo().list()
                project = db_projects[0].name if db_projects else "default"

            ch_mgr = get_channel_manager()
            proj_obj = get_project_repo().get(project)
            default_ch = ch_mgr.get_project_default_channel(proj_obj.id) if proj_obj else None
            channel_id = default_ch.id if default_ch else "ch-system"

            herd = get_agent_herd_manager()
            card = herd.create_task(
                channel_id=channel_id,
                project=project,
                title=title,
                created_by="user",
            )
            return {
                "text": f"📋 *Task Card Queued*\n\n`{card.id}` (`{project}`)\n_{card.title}_",
                "buttons": [[("🤖 Agents", "show_agents"), ("📋 Tasks", "show_tasks")]],
            }

        elif command in ("brief", "homebase"):
            brief_data = build_homebase_brief()
            needs_you = brief_data.get("needs_you") or []
            active_sessions = brief_data.get("active_sessions") or []
            recommended = brief_data.get("recommended_next") or {}

            lines = ["🧭 *HomeBase Control-Plane Brief*\n"]
            if needs_you:
                lines.append(f"⚠️ *Needs Your Attention ({len(needs_you)}):*")
                for item in needs_you[:3]:
                    lines.append(f"• {item.get('summary', 'Action required')} (`{item.get('session_id', '')[:8]}`)")
                lines.append("")

            if active_sessions:
                lines.append(f"🎯 *Active Workstreams ({len(active_sessions)}):*")
                for s in active_sessions[:4]:
                    st = s.get("status_label", s.get("status", ""))
                    lines.append(f"• `{s.get('project', '')}`: {s.get('goal', '')[:40]} [{st}]")
                lines.append("")
            else:
                lines.append("🎯 *No sessions currently active.*\n")

            if recommended.get("summary"):
                lines.append(f"💡 *Recommendation:*\n_{recommended['summary']}_")

            buttons = [
                [("🔍 Reviews", "show_reviews"), ("🎯 Sessions", "show_sessions")],
                [("⚡ New Goal", "show_projects"), ("🔄 Refresh", "show_brief")],
            ]
            return {"text": "\n".join(lines), "buttons": buttons}

        elif command == "sessions":
            all_sessions = sm.list_all(limit=10)
            if not all_sessions:
                return {
                    "text": "🎯 *Goal Sessions*\n\nNo sessions found.\n\nUse `/goal <project> <description>` to launch your first session!",
                    "buttons": [[("⚡ New Goal", "show_projects")]]
                }

            status_icons = {
                "running": "🟢",
                "verifying": "🔍",
                "pending": "⏳",
                "waiting": "⚠️",
                "completed": "✅",
                "done": "✅",
                "failed": "🔴",
                "cancelled": "⬛",
            }

            lines = ["🎯 *Recent & Active Goal Sessions*\n"]
            buttons = []
            for s in all_sessions[:8]:
                icon = status_icons.get(s.status.value, "⚪")
                goal_str = (s.goal or s.description or "")[:45]
                lines.append(f"{icon} `{s.id[:13]}` *{s.project}* ({s.status.value})")
                lines.append(f"    _{goal_str}_")

                if s.status.value == "verifying":
                    buttons.append([
                        (f"✅ Accept {s.project}", f"accept_session:{s.id}"),
                        (f"📋 Proof {s.project}", f"proof_session:{s.id}"),
                    ])
                elif s.status.value == "running":
                    buttons.append([
                        (f"💬 Instruct {s.project}", f"instruct_prompt:{s.id}"),
                        (f"🛑 Cancel {s.project}", f"cancel_session:{s.id}"),
                    ])

            buttons.append([("⚡ New Goal", "show_projects"), ("🔄 Refresh", "show_sessions")])
            return {"text": "\n".join(lines), "buttons": buttons}

        elif command == "reviews":
            verifying = [s for s in sm.list_all(limit=50) if s.status == SessionStatus.VERIFYING]
            if not verifying:
                return {
                    "text": "🔍 *Sessions Awaiting Review*\n\n✅ All caught up! No sessions are waiting for review right now.",
                    "buttons": [[("🎯 Active Sessions", "show_sessions"), ("⚡ New Goal", "show_projects")]]
                }

            lines = [f"🔍 *Sessions Awaiting Review ({len(verifying)})*\n"]
            buttons = []
            for s in verifying[:4]:
                summary = s.output_summary or "Ready for human review and acceptance."
                lines.append(f"📂 *{s.project}* (`{s.id[:13]}`)")
                lines.append(f"🎯 Goal: _{s.goal or s.description}_\n📊 Outcome: `{summary[:120]}`\n")
                buttons.append([
                    (f"✅ Accept {s.project}", f"accept_session:{s.id}"),
                    (f"📋 View Proof", f"proof_session:{s.id}"),
                ])
                buttons.append([
                    (f"💬 Instruct {s.project}", f"instruct_prompt:{s.id}"),
                    (f"🛑 Cancel", f"cancel_session:{s.id}"),
                ])

            buttons.append([("🔄 Refresh", "show_reviews")])
            return {"text": "\n".join(lines), "buttons": buttons}

        elif command == "accept_session":
            session_id = args.strip()
            if not session_id:
                return "Usage: `/accept <session_id>`"

            session = sm.get(session_id)
            if not session:
                return f"❌ Session not found: `{session_id}`"

            # Check if there are criteria to waive or mark passed
            now = datetime.now().isoformat()
            sm._db().execute(
                """UPDATE session_criteria SET status = 'waived', note = 'Accepted via Telegram review',
                   evaluated_by = 'telegram-user', evaluated_at = ?
                   WHERE session_id = ? AND status NOT IN ('passed', 'waived')""",
                (now, session_id),
            )
            sm._db().commit()

            sm._save_terminal_log(session)
            from .terminal import get_terminal_manager
            tm = get_terminal_manager()
            for tid in session.terminal_ids:
                try:
                    tm.destroy(tid)
                except Exception:
                    pass

            sm.update_status(session.id, SessionStatus.COMPLETED, output_summary=session.output_summary or "Accepted via Telegram")
            sm.log_event(session, "session.completed", {"decided_by": "telegram"})

            buttons = [
                [("🎯 Active Sessions", "show_sessions"), ("🔍 Other Reviews", "show_reviews")],
                [("⚡ New Goal", "show_projects")],
            ]
            text = (
                f"✅ *Session Accepted & Completed!*\n\n"
                f"📂 Project: `{session.project}`\n"
                f"🆔 Session: `{session.id}`\n"
                f"🎯 Goal: _{session.goal or session.description}_\n\n"
                f"All terminals released and outcome recorded."
            )
            return {"text": text, "buttons": buttons}

        elif command == "proof_session":
            session_id = args.strip()
            if not session_id:
                return "Usage: `/proof <session_id>`"

            session = sm.get(session_id)
            if not session:
                return f"❌ Session not found: `{session_id}`"

            criteria_rows = sm._db().execute(
                "SELECT criterion, status FROM session_criteria WHERE session_id = ? ORDER BY criterion_index", (session_id,)
            ).fetchall()
            crit_lines = []
            for c in criteria_rows:
                c_icon = "✅" if c["status"] in ("passed", "waived") else "⏳"
                crit_lines.append(f"{c_icon} {c['criterion']}")

            crit_text = "\n".join(crit_lines) if crit_lines else "• All criteria passed or waived"

            text = (
                f"📋 *Proof Artifact: {session.project}*\n"
                f"🆔 Session: `{session.id}`\n"
                f"🎯 Goal: _{session.goal or session.description}_\n\n"
                f"*Outcome & Summary:*\n"
                f"```\n{session.output_summary or 'No summary recorded.'}\n```\n\n"
                f"*Acceptance Criteria:*\n{crit_text}"
            )
            buttons = [
                [("✅ Accept & Complete", f"accept_session:{session.id}")],
                [("💬 Instruct Agent", f"instruct_prompt:{session.id}"), ("⬅️ Back to Reviews", "show_reviews")],
            ]
            return {"text": text, "buttons": buttons}

        elif command in ("goal", "create_goal"):
            from .supervised_sessions import create_supervised_session, start_supervised_session

            parts = args.split(maxsplit=1)
            project = ""
            goal_text = ""

            # Check if first word is a registered project
            valid_projects = [p.name.lower() for p in get_project_repo().list()]
            if parts and parts[0].lower() in valid_projects:
                project = parts[0]
                goal_text = parts[1] if len(parts) > 1 else ""
            elif len(parts) >= 2:
                project = parts[0]
                goal_text = parts[1]
            else:
                goal_text = args.strip()

            if not project:
                return {
                    "text": "*Select a project for your new goal:*",
                    "buttons": [
                        [(f"⚡ {p.name}", f"quick_goal:{p.name}")] for p in get_project_repo().list()[:8]
                    ]
                }

            if not goal_text:
                return f"Usage: `/goal {project} <what you want the agent to do>`"

            pid = resolve_project_id(project)
            if not pid:
                return f"❌ Unknown project: `{project}`"

            cm = get_channel_manager()
            channel = cm.get_project_default_channel(pid) or cm.ensure_project_channel(pid, project)

            try:
                session = create_supervised_session(
                    channel_id=channel.id,
                    project=project,
                    goal=goal_text,
                    provider="orchestrated",
                    acceptance_criteria=["Requested outcome completed", "Verification passes"],
                )
                start_supervised_session(session.id, provider="orchestrated")
            except Exception as e:
                return f"❌ Failed to start goal session: `{e}`"

            buttons = [
                [("💬 Instruct", f"instruct_prompt:{session.id}"), ("🛑 Cancel", f"cancel_session:{session.id}")],
                [("🎯 All Sessions", "show_sessions")],
            ]
            text = (
                f"🎯 *Goal Session Launched!*\n\n"
                f"📂 Project: `{project}`\n"
                f"🎯 Goal: _{goal_text}_\n"
                f"🆔 Session: `{session.id}`\n"
                f"🤖 Provider: `orchestrated`\n"
                f"Status: 🟢 `running`"
            )
            return {"text": text, "buttons": buttons}

        elif command == "instruct_session":
            parts = args.split(maxsplit=1)
            if len(parts) < 2:
                return "Usage: `/instruct <session_id> <instruction text>`"

            session_id, instruction = parts[0], parts[1].strip()
            session = sm.get(session_id)
            if not session:
                return f"❌ Session not found: `{session_id}`"

            from .terminal import get_terminal_manager
            tm = get_terminal_manager()
            delivered = False
            for tid in session.terminal_ids:
                try:
                    tm.write(tid, f"\n{instruction}\n".encode())
                    delivered = True
                    break
                except Exception:
                    pass

            sm.log_event(session, "session.instruction_received", {"instruction": instruction, "source": "telegram", "delivered_to_terminal": delivered})
            buttons = [
                [("🎯 Sessions", "show_sessions"), ("🔍 Reviews", "show_reviews")]
            ]
            delivery_status = "Delivered to live terminal" if delivered else "Queued in session events"
            return {
                "text": f"💬 *Instruction Delivered ({delivery_status})*\n\nSession: `{session.id[:13]}`\nInstruction: _{instruction}_",
                "buttons": buttons
            }

        elif command == "cancel_session":
            session_id = args.strip()
            if not session_id:
                return "Usage: `/cancel <session_id>`"

            session = sm.get(session_id)
            if not session:
                return f"❌ Session not found: `{session_id}`"

            from .terminal import get_terminal_manager
            tm = get_terminal_manager()
            for tid in session.terminal_ids:
                try:
                    tm.destroy(tid)
                except Exception:
                    pass

            sm.update_status(session.id, SessionStatus.CANCELLED)
            sm.log_event(session, "session.cancelled", {"channel": "telegram"})
            buttons = [
                [("🎯 Active Sessions", "show_sessions"), ("⚡ New Goal", "show_projects")]
            ]
            return {"text": f"🛑 *Session Cancelled*\n\nSession `{session_id[:13]}` ({session.project}) was stopped.", "buttons": buttons}

        elif command == "retry_session":
            session_id = args.strip()
            if not session_id:
                return "Usage: `/retry <session_id>`"

            from .supervised_sessions import start_supervised_session
            try:
                start_supervised_session(session_id, provider="orchestrated")
                return {"text": f"🔄 *Session Retried*\n\nSession `{session_id[:13]}` is running again.", "buttons": [[("🎯 Sessions", "show_sessions")]]}
            except Exception as e:
                return f"❌ Retry failed: `{e}`"

        elif command == "approvals":
            db = sm._db()
            rows = db.execute(
                "SELECT * FROM session_approvals WHERE status = 'pending' ORDER BY requested_at DESC LIMIT 5"
            ).fetchall()
            if not rows:
                return {
                    "text": "✅ *Approvals*\n\nNo terminal command approvals are currently pending.",
                    "buttons": [[("🎯 Sessions", "show_sessions"), ("📊 Status", "refresh_status")]]
                }

            lines = ["⚠️ *Pending Approvals*\n"]
            buttons = []
            for r in rows:
                lines.append(f"• *Session:* `{r['session_id'][:13]}`")
                lines.append(f"  Summary: _{r['summary']}_\n")
                buttons.append([
                    (f"👍 Approve ({r['id'][:8]})", f"approve_cmd:{r['id']}"),
                    (f"👎 Reject ({r['id'][:8]})", f"reject_cmd:{r['id']}"),
                ])
            buttons.append([("🔄 Refresh", "show_approvals")])
            return {"text": "\n".join(lines), "buttons": buttons}

        elif command == "decide_approval":
            parts = args.split(maxsplit=1)
            if len(parts) < 2:
                return "Usage: approval decision required"

            approval_id, decision = parts[0], parts[1].strip().lower()
            if decision not in ("approved", "rejected"):
                return "Decision must be approved or rejected"

            row = sm._db().execute("SELECT * FROM session_approvals WHERE id = ?", (approval_id,)).fetchone()
            if not row:
                return f"❌ Approval not found: `{approval_id}`"

            if row["status"] != "pending":
                return f"Approval `{approval_id[:8]}` was already resolved ({row['status']})."

            now = datetime.now().isoformat()
            sm._db().execute(
                "UPDATE session_approvals SET status = ?, decided_by = 'telegram-user', decided_at = ? WHERE id = ?",
                (decision, now, approval_id)
            )
            sm._db().commit()

            import json
            details = json.loads(row["details"] or "{}")
            terminal_id = details.get("terminal_id")
            if terminal_id:
                from .terminal import get_terminal_manager
                get_terminal_manager().write(terminal_id, b"y\n" if decision == "approved" else b"n\n")

            session = sm.get(row["session_id"])
            if session:
                session.control_owner = "agent"
                session.blocker = None
                sm._persist(session)
                sm.update_status(session.id, SessionStatus.RUNNING)
                sm.log_event(session, "session.approval_decided", {"approval_id": approval_id, "decision": decision, "channel": "telegram"})

            action_emoji = "👍 Approved" if decision == "approved" else "👎 Rejected"
            return {
                "text": f"{action_emoji} *Command Decision Recorded*\n\nApproval `{approval_id[:8]}` resolved for session `{row['session_id'][:13]}`.",
                "buttons": [[("🎯 Active Sessions", "show_sessions"), ("🔍 Reviews", "show_reviews")]]
            }

        elif command in ("workstreams", "channels"):
            cm = get_channel_manager()
            channels = cm.list_channels()
            if not channels:
                return "🌊 *Workstreams*\n\nNo workstream channels found."

            lines = ["🌊 *Active Workstreams & Channels*\n"]
            for ch in channels[:10]:
                sessions = sm.list_for_channel(ch.id)
                active = len([s for s in sessions if s.status in (SessionStatus.RUNNING, SessionStatus.VERIFYING, SessionStatus.PENDING)])
                lines.append(f"• *{ch.name}* (`{ch.id[:8]}`)")
                lines.append(f"  Sessions: `{len(sessions)}` total, `{active}` active\n")

            buttons = [
                [("🎯 Active Sessions", "show_sessions"), ("⚡ New Goal", "show_projects")],
                [("🔄 Refresh", "show_workstreams")]
            ]
            return {"text": "\n".join(lines), "buttons": buttons}

        elif command == "projects":
            from .db.repositories import get_project_repo
            db_projects = get_project_repo().list()
            if not db_projects:
                return "📁 *Projects*\n\nNo projects registered."

            lines = ["📁 *Registered Projects*\n"]
            buttons = []
            for i in range(0, len(db_projects), 2):
                row = []
                for p in db_projects[i:i+2]:
                    lines.append(f"• `{p.name}`")
                    row.append((f"📂 {p.name}", f"select_project:{p.name}"))
                buttons.append(row)

            buttons.append([("⬅️ Main Menu", "main_menu")])
            return {"text": "\n".join(lines), "buttons": buttons}

        elif command == "processes":
            pm = get_process_manager()
            processes = pm.list() if pm else []
            if not processes:
                return "⚙️ *Processes*\n\nNo processes configured."

            lines = ["⚙️ *Processes & Services*\n"]
            buttons = []
            for p in processes[:10]:
                status_icon = "🟢" if p.status == "running" else "⬛"
                port_info = f":{p.port}" if p.port else ""
                lines.append(f"{status_icon} `{p.id}`{port_info} - {p.project}")
                if p.status == "running":
                    buttons.append([(f"🛑 Stop {p.id}", f"stop_action:{p.id}")])
                else:
                    buttons.append([(f"▶️ Start {p.id}", f"start_action:{p.id}")])

            buttons.append([("⬅️ Main Menu", "main_menu"), ("🔄 Refresh", "show_processes")])
            return {"text": "\n".join(lines), "buttons": buttons}

        elif command == "start_action":
            process_id = args.strip()
            pm = get_process_manager()
            try:
                pm.start(process_id)
                return f"▶️ *Action Started*\n\n`{process_id}`"
            except Exception as e:
                return f"❌ Failed to start: `{e}`"

        elif command == "stop_action":
            process_id = args.strip()
            pm = get_process_manager()
            try:
                pm.stop(process_id)
                return f"🛑 *Action Stopped*\n\n`{process_id}`"
            except Exception as e:
                return f"❌ Failed to stop: `{e}`"

        elif command == "logs":
            parts = args.split()
            target = parts[0] if parts else ""
            lines = int(parts[1]) if len(parts) > 1 else 20

            if not target:
                return "Usage: `/logs <project_or_session_id> [lines]`"

            if "/" in target or "\\" in target or ".." in target:
                return "Invalid log target"

            from .config import get_rdc_home
            agents_dir = (get_rdc_home() / "agents").resolve()
            sessions_dir = (get_rdc_home() / "sessions").resolve()
            log_file = (agents_dir / f"{target}.log").resolve()
            if not log_file.is_relative_to(agents_dir) or not log_file.exists():
                session_log = (sessions_dir / f"{target}.log").resolve()
                if session_log.is_relative_to(sessions_dir) and session_log.exists():
                    log_file = session_log
                else:
                    return f"No logs found for `{target}`"

            try:
                content = log_file.read_text()
                log_lines = content.strip().split("\n")
                recent = log_lines[-lines:]
                return "\n".join(recent)[-3000:]
            except Exception as e:
                return f"Error reading logs: `{e}`"

        elif command == "message":
            import re
            text = args.lower().strip()
            original_text = args.strip()

            # Natural language routing
            if any(p in text for p in ("brief", "brief me", "homebase", "what's going on", "what's up", "overview")):
                return await handle_telegram_command("brief", "", user_id)

            if any(p in text for p in ("agents", "my agents", "who's running", "herd")):
                return await handle_telegram_command("agents", "", user_id)

            if any(p in text for p in ("tasks", "task board", "board", "todo list")):
                return await handle_telegram_command("herd_tasks", "", user_id)

            if text.startswith("todo:") or text.startswith("add task "):
                title = original_text.split(":", 1)[1].strip() if text.startswith("todo:") else original_text[9:].strip()
                if title:
                    return await handle_telegram_command("add_task", title, user_id)

            if any(p in text for p in ("review", "reviews", "what needs review", "ready for review")):
                return await handle_telegram_command("reviews", "", user_id)

            if any(p in text for p in ("sessions", "active sessions", "show sessions")):
                return await handle_telegram_command("sessions", "", user_id)

            if any(p in text for p in ("status", "how are things", "system status")):
                return await handle_telegram_command("status", "", user_id)

            if "approval" in text:
                return await handle_telegram_command("approvals", "", user_id)

            if text.startswith("approve") or text == "approve":
                db = sm._db()
                row = db.execute("SELECT id FROM session_approvals WHERE status = 'pending' ORDER BY requested_at DESC LIMIT 1").fetchone()
                if row:
                    return await handle_telegram_command("decide_approval", f"{row['id']} approved", user_id)
                return "No pending approvals to approve."

            if text.startswith("reject") or text == "reject":
                db = sm._db()
                row = db.execute("SELECT id FROM session_approvals WHERE status = 'pending' ORDER BY requested_at DESC LIMIT 1").fetchone()
                if row:
                    return await handle_telegram_command("decide_approval", f"{row['id']} rejected", user_id)
                return "No pending approvals to reject."

            if text.startswith("accept"):
                parts = original_text.split(maxsplit=1)
                if len(parts) > 1:
                    return await handle_telegram_command("accept_session", parts[1], user_id)
                else:
                    # Accept oldest verifying session
                    verifying = [s for s in sm.list_all(limit=10) if s.status == SessionStatus.VERIFYING]
                    if verifying:
                        return await handle_telegram_command("accept_session", verifying[0].id, user_id)
                    return "No sessions currently awaiting review."

            # Goal creation regex: "run <goal> on <project>", "goal for <project>: <goal>", "add <goal> to <project>"
            goal_match = re.search(r'(?:goal\s+for|run|start|launch)\s+["\']?([a-zA-Z0-9_-]+)["\']?[:\s]+(.+)', text)
            if goal_match:
                proj = goal_match.group(1)
                valid_projs = [p.name.lower() for p in get_project_repo().list()]
                if proj in valid_projs:
                    return await handle_telegram_command("goal", f"{proj} {goal_match.group(2)}", user_id)

            goal_match2 = re.search(r'(?:run|do|fix|implement)\s+(.+)\s+(?:in|on|for)\s+["\']?([a-zA-Z0-9_-]+)["\']?', text)
            if goal_match2:
                g_text = goal_match2.group(1)
                proj = goal_match2.group(2)
                valid_projs = [p.name.lower() for p in get_project_repo().list()]
                if proj in valid_projs:
                    return await handle_telegram_command("goal", f"{proj} {g_text}", user_id)

            if "project" in text:
                return await handle_telegram_command("projects", "", user_id)

            if "process" in text or "service" in text:
                return await handle_telegram_command("processes", "", user_id)

            from .agent_herd import get_agent_herd_manager

            _TELEGRAM_PENDING_DRAFTS[user_id] = original_text
            herd = get_agent_herd_manager()
            workers = herd.list_workers()

            intent_buttons: list[list[tuple[str, str]]] = [
                [("📋 Queue as Task Card", "draft_to_task")],
            ]
            if workers:
                intent_buttons.append([(f"💬 Send to {workers[0].name}", "draft_to_agent")])
            intent_buttons.append([("🎯 Run as Goal Session", "draft_to_goal")])
            intent_buttons.append([("🧭 Brief Me", "show_brief"), ("🤖 Agents", "show_agents")])

            return {
                "text": (
                    "💬 *What should I do with this?*\n\n"
                    f"_{original_text[:220]}_"
                ),
                "buttons": intent_buttons,
            }

        else:
            return f"Unknown command: `{command}`"

    except Exception as e:
        logger.error(f"Telegram command error: {e}")
        return f"❌ *Error*\n\n`{e}`"


import logging
import traceback

# Configure logging to show errors
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("rdc.server")
logging.getLogger("httpx").setLevel(logging.WARNING)


# Suppress noisy access logs for high-frequency polling endpoints
class _QuietPollFilter(logging.Filter):
    """Filter out repetitive access log lines for polling endpoints."""
    _QUIET_PATHS = ("/browser/sessions", "/recordings", "/ws/state", "/pinchtab/status")

    def filter(self, record: logging.LogRecord) -> bool:
        msg = record.getMessage()
        return not any(p in msg for p in self._QUIET_PATHS)


logging.getLogger("uvicorn.access").addFilter(_QuietPollFilter())

app = FastAPI(
    title="RDC Command Center",
    description="Agent orchestration and task management",
    version="0.1.0",
    lifespan=lifespan,
)

project_repo = get_project_repo()
event_repo = get_event_repo()

# Mount static files for vendor assets
from fastapi.staticfiles import StaticFiles
STATIC_DIR = Path(__file__).parent / "static"
if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

# Mount React frontend (built with Vite): prefer local dev build, fall back to wheel-bundled assets
_REPO_FRONTEND_DIST = Path(__file__).resolve().parent.parent.parent.parent / "frontend" / "dist"
_PKG_FRONTEND_DIST = Path(__file__).resolve().parent / "frontend_dist"
FRONTEND_DIST = (
    _REPO_FRONTEND_DIST
    if (_REPO_FRONTEND_DIST / "index.html").exists()
    else (_PKG_FRONTEND_DIST if (_PKG_FRONTEND_DIST / "index.html").exists() else _REPO_FRONTEND_DIST)
)
if FRONTEND_DIST.exists() and (FRONTEND_DIST / "assets").exists():
    app.mount("/assets", StaticFiles(directory=str(FRONTEND_DIST / "assets")), name="frontend-assets")


@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    """Log all unhandled exceptions with full traceback."""
    tb = traceback.format_exc()
    logger.error(f"Unhandled exception on {request.method} {request.url.path}:\n{tb}")
    return JSONResponse(
        status_code=500,
        content={"detail": "Internal server error", "request_id": getattr(request.state, "request_id", None)},
    )

# Auth middleware (can be disabled via config)
# Set auth_enabled=False for development without tokens
app.add_middleware(AuthMiddleware, auth_enabled=True)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://127.0.0.1:8420", "http://localhost:8420",
        "http://127.0.0.1:5173", "http://localhost:5173",
        *(item.strip() for item in os.environ.get("RDC_ALLOWED_ORIGINS", "").split(",") if item.strip()),
    ],
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "X-Request-ID"],
)

@app.middleware("http")
async def add_permissions_policy(request, call_next):
    """Add Permissions-Policy header for clipboard access in iframes."""
    response = await call_next(request)
    response.headers["Permissions-Policy"] = "clipboard-read=*, clipboard-write=*"
    return response


# =============================================================================
# Health & Status
# =============================================================================

@app.get("/debug", response_class=HTMLResponse)
async def debug_page():
    """Serve the state machine debug page."""
    return DEBUG_PAGE_HTML


@app.get("/debug/diagram")
async def state_diagram():
    """Get the server state machine diagram in Mermaid format."""
    machine = get_state_machine()
    
    # Get session info
    sessions = []
    for sid, session in machine._sessions.items():
        sessions.append({
            "id": sid,
            "state": session.state,
            "project": session.project,
            "terminal_project": session.terminal_project,
            "preview_process": session.preview_process,
            "client_name": getattr(session, 'client_name', None),
        })
    
    return {
        "current_state": machine.current_state,
        "diagram": machine.get_state_diagram(),
        "sessions": sessions,
        "format": "mermaid",
    }


@app.get("/debug/session/{session_id}")
async def session_state(session_id: str):
    """Get a specific session's state and diagram."""
    machine = get_state_machine()
    session = machine._sessions.get(session_id)
    
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")
    
    # Generate session state diagram
    diagram = f"""stateDiagram-v2
    [*] --> connected
    connected --> authenticated: authenticate
    authenticated --> idle: ready
    idle --> working: start_work
    working --> idle: stop_work
    working --> working: activity"""
    
    return {
        "id": session_id,
        "state": session.state,
        "project": session.project,
        "terminal_project": session.terminal_project,
        "preview_process": session.preview_process,
        "client_id": session.client_id,
        "client_name": session.client_name,
        "connected_at": session.connected_at.isoformat(),
        "last_activity": session.last_activity.isoformat(),
        "diagram": diagram,
        "current_state": session.state,
    }


@app.get("/events")
async def get_events(
    minutes: int = 30,
    event_type: Optional[str] = None,
    direction: Optional[str] = None,
    project: Optional[str] = None,
    limit: int = 500,
):
    """Get events from the event store."""
    from .event_store import get_event_store
    
    store = get_event_store()
    start_time = datetime.now() - timedelta(minutes=minutes)
    
    events = store.query(
        start_time=start_time,
        event_type=event_type,
        direction=direction,
        project=project,
        limit=limit,
    )
    
    return {"events": events, "count": len(events)}


@app.get("/events/stats")
async def get_event_stats(minutes: int = 30):
    """Get event statistics."""
    from .event_store import get_event_store
    
    store = get_event_store()
    return store.get_stats(minutes=minutes)


@app.get("/state")
async def get_ui_state():
    """Get current UI state for AI consumption."""
    from .db.repositories import get_task_repo, get_project_repo
    from .processes import get_process_manager
    from .vnc import get_vnc_manager
    
    try:
        task_repo = get_task_repo()
        project_repo = get_project_repo()
        pm = get_process_manager()
        vnc = get_vnc_manager()
        
        tasks = task_repo.list()
        projects = project_repo.list()
        
        processes = []
        for pid, proc in pm._processes.items():
            processes.append({
                "id": pid,
                "name": proc.get("name", pid),
                "status": proc.get("status", "unknown"),
                "port": proc.get("port"),
            })
        
        vnc_sessions = [
            {"id": s.id, "process_id": s.process_id, "status": s.status.value}
            for s in vnc.list_sessions()
        ]
        
        # Build available actions based on current state
        available_actions = []
        available_actions.append({"action": "SET_TAB", "options": ["tasks", "processes", "workers", "system"]})
        available_actions.append({"action": "SELECT_PROJECT", "options": [p.get("name") for p in projects]})
        
        for proc in processes:
            if proc["status"] == "running":
                available_actions.append({"action": "STOP_PROCESS", "target": proc["id"]})
                available_actions.append({"action": "START_PREVIEW", "target": proc["id"]})
            else:
                available_actions.append({"action": "START_PROCESS", "target": proc["id"]})
        
        return {
            "state": {
                "projects": [p.get("name") for p in projects],
                "tasks": [{"id": t.get("id"), "title": t.get("title"), "status": t.get("status")} for t in tasks[:20]],
                "processes": processes,
                "vncSessions": vnc_sessions,
            },
            "availableActions": available_actions,
        }
    except Exception as e:
        return {"error": str(e), "state": {}, "availableActions": []}


@app.get("/health")
async def health():
    """Health check endpoint."""
    return {"status": "healthy", "timestamp": datetime.now().isoformat()}


@app.get("/status")
async def status():
    """Get overall system status."""
    agents = agent_manager.list() if agent_manager else []
    queue_stats = task_repo.stats() if task_repo else {}
    
    return {
        "agents": {
            "total": len(agents),
            "running": len([a for a in agents if a.status not in (AgentStatus.STOPPED, AgentStatus.ERROR)]),
            "agents": [
                {
                    "project": a.project,
                    "status": a.status.value,
                    "provider": a.provider,
                    "task": a.current_task,
                }
                for a in agents
            ],
        },
        "queue": queue_stats,
        "connected_clients": len(connected_clients),
    }


# =============================================================================
# Available Models
# =============================================================================

_MODELS_CACHE_FILE = "models_cache.json"
_MODELS_IN_MEMORY: list[dict] | None = None


def _models_cache_path() -> Path:
    return get_rdc_home() / "data" / _MODELS_CACHE_FILE


def _classify_model(m: dict) -> dict:
    """Transform a raw OpenRouter model entry into the normalized catalog shape."""
    model_id = m.get("id", "")
    name = m.get("name", model_id)
    provider = model_id.split("/")[0] if "/" in model_id else ""

    pricing = m.get("pricing") or {}
    prompt_cost = float(pricing.get("prompt") or 0)
    completion_cost = float(pricing.get("completion") or 0)
    ctx = m.get("context_length") or 0

    supported = m.get("supported_parameters") or []
    has_reasoning = "reasoning" in supported or "include_reasoning" in supported
    has_tools = "tools" in supported
    has_vision = False
    arch = m.get("architecture") or {}
    input_mods = arch.get("input_modalities") or []
    if "image" in input_mods:
        has_vision = True
    output_mods = arch.get("output_modalities") or ["text"]

    from .model_catalog import normalize_model

    # normalize_model derives source, variant, cost tier, and tags from these fields.
    return normalize_model({
        "id": model_id,
        "label": name,
        "provider": provider,
        "context_length": ctx,
        "prompt_cost": prompt_cost,
        "completion_cost": completion_cost,
        "has_reasoning": has_reasoning,
        "has_tools": has_tools,
        "has_vision": has_vision,
        "created": int(m.get("created") or 0),
        "text_output": "text" in output_mods,
    })


def _load_models_from_disk() -> list[dict] | None:
    """Load cached models from disk. Cache never expires — refresh manually from settings."""
    path = _models_cache_path()
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text())
        return data.get("models") or None
    except Exception:
        return None


def _save_models_to_disk(models: list[dict]) -> None:
    """Persist models to disk cache."""
    path = _models_cache_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        path.write_text(json.dumps({
            "cached_at": datetime.now().isoformat(),
            "count": len(models),
            "models": models,
        }, indent=2))
    except Exception as e:
        logger.warning(f"Failed to write models cache: {e}")


async def _fetch_and_classify_openrouter() -> list[dict]:
    """Fetch from OpenRouter, classify each model, return enriched list."""
    import httpx

    from .vault import get_secret
    api_key = get_secret("OPENROUTER_API_KEY") or os.getenv("OPENROUTER_API_KEY")
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}

    async with httpx.AsyncClient(timeout=15) as client:
        resp = await client.get(
            "https://openrouter.ai/api/v1/models",
            headers=headers,
        )
        resp.raise_for_status()

    data = resp.json()
    models = []
    for m in data.get("data", []):
        models.append(_classify_model(m))
    return models


async def _fetch_custom_provider_models() -> list[dict]:
    from .llm_providers import fetch_custom_models

    try:
        return await asyncio.to_thread(fetch_custom_models)
    except Exception:
        logger.warning("Custom provider model fetch failed")
        return []


async def _fetch_tinfoil_models() -> list[dict]:
    """Chat models served inside Tinfoil enclaves. Empty when no key is set."""
    from .inference import fetch_tinfoil_catalog

    try:
        return await asyncio.to_thread(fetch_tinfoil_catalog)
    except Exception:
        logger.warning("Tinfoil model fetch failed")
        return []


async def _fetch_ollama_models() -> list[dict]:
    """Fetch available models from local Ollama."""
    import httpx
    try:
        async with httpx.AsyncClient(timeout=3) as client:
            resp = await client.get("http://localhost:11434/api/tags")
            if resp.status_code != 200:
                return []
        data = resp.json()
        models = []
        for m in data.get("models", []):
            name = m.get("name", "")
            display = name.replace(":latest", "")
            models.append({
                "id": f"ollama/{display}",
                "label": f"Ollama — {display}",
                "provider": "ollama",
                "tags": ["free", "local"],
                "cost_tier": "free",
                "context_length": 0,
                "prompt_cost": 0,
                "completion_cost": 0,
                "has_reasoning": False,
                "has_tools": False,
                "has_vision": False,
                "tag_str": "[free] [local]",
            })
        return models
    except Exception:
        return []


async def _get_all_models(refresh: bool = False) -> list[dict]:
    """Get models from memory → disk → API, with cascading fallback."""
    global _MODELS_IN_MEMORY

    if not refresh and _MODELS_IN_MEMORY is not None:
        return _MODELS_IN_MEMORY

    # Try disk cache (unless forcing refresh)
    if not refresh:
        disk = _load_models_from_disk()
        if disk:
            _MODELS_IN_MEMORY = disk
            return disk

    async def _safe(coro, label: str) -> list[dict]:
        try:
            return await coro
        except Exception:
            logger.warning("%s model fetch failed", label)
            return []

    openrouter_models, ollama_models, tinfoil_models, custom_models = await asyncio.gather(
        _safe(_fetch_and_classify_openrouter(), "OpenRouter"),
        _safe(_fetch_ollama_models(), "Ollama"),
        _safe(_fetch_tinfoil_models(), "Tinfoil"),
        _safe(_fetch_custom_provider_models(), "Custom providers"),
    )
    if not openrouter_models and not ollama_models and not tinfoil_models and not custom_models:
        disk = _load_models_from_disk()
        if disk:
            _MODELS_IN_MEMORY = disk
            return disk
        if _MODELS_IN_MEMORY:
            return _MODELS_IN_MEMORY
        return []

    all_models = openrouter_models + tinfoil_models + custom_models + ollama_models

    # Persist and cache in memory
    _save_models_to_disk(all_models)
    _MODELS_IN_MEMORY = all_models
    return all_models


@app.get("/models")
async def list_models(refresh: bool = False):
    """List available models from OpenRouter, Tinfoil, and local Ollama.

    Returns enriched model objects with cost tier, tags, and capability flags.
    Results are cached to disk (24h) and memory. Use ?refresh=true to re-fetch.
    """
    models = await _get_all_models(refresh=refresh)

    # Invalidate model router cache so it picks up new models
    if refresh:
        try:
            from .intent import _get_model_router
            _get_model_router().invalidate()
        except Exception:
            pass

    from .model_catalog import normalize_models

    # Prepend the "Default" option
    default = {"id": "", "label": "Default", "provider": "", "tags": [], "cost_tier": "", "tag_str": ""}
    return [default] + normalize_models(models)


@app.get("/models/recommendations")
async def model_recommendations(provider: str | None = None):
    """What auto-routing would pick per complexity tier, and why.

    Scoped to one provider (default: the orchestrator's configured provider), because
    the orchestrator only auto-routes inside the provider it is configured for.
    """
    from .inference import canonical_provider, matches_llm_provider
    from .intent import load_nanobot_config
    from .model_catalog import recommendations

    scoped = canonical_provider(provider or load_nanobot_config().get("llm_provider"))
    models = [m for m in await _get_all_models() if matches_llm_provider(m, scoped)]
    return {"provider": scoped, "model_count": len(models), **recommendations(models)}


# =============================================================================
# Device Pairing
# =============================================================================

# A public invitation code locates the session. The PIN is entered separately.
_pin_pair_sessions: dict[str, dict] = {}
_MAX_PIN_SESSIONS = 20


@app.post("/auth/pair/pin")
async def create_pin_pair_session(request: Request):
    auth_header = request.headers.get("authorization", "")
    parent_token = auth_header.removeprefix("Bearer ")
    parent = get_auth_manager().validate_token(parent_token) if auth_header.startswith("Bearer ") else None
    if not parent:
        raise HTTPException(401, "Token required to generate a pairing PIN")
    if parent.parent_token_id:
        raise HTTPException(403, "Generate invitations on the original device")

    now = datetime.now()
    for code, invitation in list(_pin_pair_sessions.items()):
        if invitation["expires"] <= now or invitation["parent_id"] == parent.id:
            del _pin_pair_sessions[code]
    if len(_pin_pair_sessions) >= _MAX_PIN_SESSIONS:
        raise HTTPException(429, "Too many pending invitations")

    code = secrets.token_hex(6)
    pin = f"{secrets.randbelow(1_000_000):06d}"
    _pin_pair_sessions[code] = {
        "parent_token": parent_token,
        "parent_id": parent.id,
        "pin": pin,
        "attempts": 5,
        "expires": now + timedelta(minutes=5),
    }
    return JSONResponse({"code": code, "pin": pin, "expires_in": 300}, headers={"Cache-Control": "no-store"})


@app.post("/auth/pair/claim")
async def claim_pin_pair_session(request: Request):
    import hmac

    try:
        body = await request.json()
    except ValueError:
        raise HTTPException(400, "Invalid JSON body")
    if not isinstance(body, dict):
        raise HTTPException(400, "Invalid pairing request")
    code = body.get("code")
    pin = body.get("pin")
    if not isinstance(code, str) or not isinstance(pin, str) or len(pin) != 6 or not pin.isascii() or not pin.isdigit():
        raise HTTPException(400, "Enter the invitation code and 6-digit PIN")

    entry = _pin_pair_sessions.get(code)
    if entry and entry["expires"] <= datetime.now():
        del _pin_pair_sessions[code]
        entry = None
    if not entry or not hmac.compare_digest(entry["pin"], pin):
        if entry:
            entry["attempts"] -= 1
            if not entry["attempts"]:
                del _pin_pair_sessions[code]
        raise HTTPException(401, "Invalid or expired invitation or PIN")

    del _pin_pair_sessions[code]
    device_name = str(body.get("device_name", "")).strip()[:80] or "Paired Device"
    try:
        child_token, child_info = get_auth_manager().create_paired_token(
            entry["parent_token"], device_name=device_name
        )
    except ValueError:
        raise HTTPException(401, "Invitation no longer valid")

    audit(
        AuditAction.AUTH_TOKEN_CREATED,
        actor_type="user",
        actor_id=child_info.parent_token_id,
        resource_type="token",
        resource_id=child_info.id,
        metadata={"method": "pin_pair", "device_name": device_name},
    )
    return JSONResponse(
        {"status": "complete", "token": child_token, "device_name": device_name},
        headers={"Cache-Control": "no-store"},
    )


@app.get("/auth/me")
async def get_auth_me(request: Request):
    """Return identity info and effective permissions for the current token."""
    from .auth import ROLE_PERMISSIONS

    token_info = getattr(request.state, "token_info", None)
    if not token_info:
        raise HTTPException(401, "Not authenticated")
    perms = sorted(p.value for p in ROLE_PERMISSIONS.get(token_info.role, set()))
    return {
        "id": token_info.id,
        "name": token_info.name,
        "role": token_info.role.value,
        "permissions": perms,
        "device_name": token_info.device_name,
        "parent_token_id": token_info.parent_token_id,
        "is_parent": token_info.parent_token_id is None,
    }


@app.post("/auth/ws-ticket")
async def create_websocket_ticket(body: WebSocketTicketRequest, request: Request):
    """Exchange bearer authentication for a short-lived path-bound ticket."""
    token_info = getattr(request.state, "token_info", None)
    if not token_info:
        raise HTTPException(status_code=401, detail="Authentication required")
    if not body.path.startswith("/") or "?" in body.path or "#" in body.path:
        raise HTTPException(status_code=400, detail="Invalid WebSocket path")
    return {"ticket": issue_websocket_ticket(token_info, body.path), "expires_in": 60}


@app.get("/auth/sessions")
async def list_paired_sessions(request: Request):
    """List paired device sessions scoped to the caller's token."""
    token_info = getattr(request.state, "token_info", None)
    if token_info:
        sessions = auth_manager.list_paired_sessions_for_token(token_info)
    else:
        sessions = auth_manager.list_paired_sessions()
    return [s.model_dump(mode="json") for s in sessions]


@app.delete("/auth/sessions/{token_id}")
async def revoke_paired_session(token_id: str, request: Request):
    """Revoke a paired device session with ownership check."""
    caller = getattr(request.state, "token_info", None)
    target = auth_manager.get_token_by_id(token_id)
    if not target or target.revoked:
        raise HTTPException(404, "Paired session not found")

    # Ownership check
    if caller:
        allowed = (
            caller.id == token_id  # self-disconnect
            or caller.id == target.parent_token_id  # parent revoking child
        )
        if not allowed:
            raise HTTPException(403, "Not allowed to revoke this session")

    if auth_manager.revoke_token(token_id):
        return {"status": "revoked"}
    raise HTTPException(404, "Session not found")


# =============================================================================
# Agent Management
# =============================================================================

@app.get("/agents")
async def list_agents():
    """List all agents."""
    agents = agent_manager.list() if agent_manager else []
    return [
        {
            "project": a.project,
            "status": a.status.value,
            "provider": a.provider,
            "pid": a.pid,
            "task": a.current_task,
            "worktree": a.worktree,
            "started_at": a.started_at.isoformat() if a.started_at else None,
            "last_activity": a.last_activity.isoformat() if a.last_activity else None,
            "error": a.error,
        }
        for a in agents
    ]


@app.post("/agents/spawn")
async def spawn_agent(req: SpawnRequest, request: Request):
    """Spawn a new agent."""
    token_info = getattr(request.state, "token_info", None)
    
    try:
        state = agent_manager.spawn(
            project=req.project,
            provider=req.provider,
            task=req.task,
            worktree=req.worktree,
        )
        
        audit(
            AuditAction.AGENT_SPAWN,
            actor_type="user" if token_info else "system",
            actor_id=token_info.id if token_info else None,
            resource_type="agent",
            resource_id=req.project,
            channel="api",
            metadata={"provider": state.provider, "task": req.task[:100] if req.task else None},
        )
        
        event_bus.emit(
            EventType.AGENT_SPAWNED,
            project=req.project,
            provider=state.provider,
            pid=state.pid,
        )
        
        return {
            "success": True,
            "agent": {
                "project": state.project,
                "status": state.status.value,
                "provider": state.provider,
                "pid": state.pid,
            },
        }
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.post("/agents/{project}/clear-error")
async def clear_agent_error(project: str):
    """Clear a failed agent record without stopping a running process."""
    if not agent_manager or not agent_manager.get(project):
        raise HTTPException(404, "Agent not found")
    if not agent_manager.clear_error(project):
        raise HTTPException(409, "Agent is no longer an inactive failure")
    await get_state_machine()._broadcast_state()
    return {"success": True}


@app.post("/agents/{project}/stop")
async def stop_agent(project: str, force: bool = False):
    """Stop an agent."""
    success = agent_manager.stop(project, force=force)
    
    if success:
        event_bus.emit(EventType.AGENT_STOPPED, project=project)
        return {"success": True}
    else:
        raise HTTPException(status_code=404, detail=f"Agent not found: {project}")


class RetryRequest(BaseModel):
    task: str | None = None  # Optional new task, otherwise retry with same


@app.post("/agents/{project}/retry")
async def retry_agent(project: str, request: Request, body: RetryRequest | None = None):
    """Retry a failed agent with optional new task."""
    agent = agent_manager.get(project)
    
    if not agent:
        raise HTTPException(status_code=404, detail=f"Agent not found: {project}")
    
    # Allow retry from error or stopped state
    if agent.status not in (AgentStatus.ERROR, AgentStatus.STOPPED):
        raise HTTPException(status_code=400, detail=f"Agent cannot be retried from state: {agent.status}")
    
    # Get task - use new one if provided, otherwise use the previous task
    task = None
    if body and body.task:
        task = body.task
    elif agent.current_task:
        task = agent.current_task
    
    try:
        # Stop first to clean up
        agent_manager.stop(project, force=True)
        
        # Respawn with task
        state = agent_manager.spawn(project, task=task)
        
        # Log to SQLite
        event_repo.log(
            "agent.retry",
            project=project,
            message=f"Agent retried with task: {task[:50] if task else 'none'}",
        )
        
        event_bus.emit(EventType.AGENT_STARTED, project=project, task=task)
        
        token_info = getattr(request.state, "token_info", None)
        audit(
            AuditAction.AGENT_RETRY,
            actor_type="user" if token_info else "system",
            actor_id=token_info.id if token_info else None,
            resource_type="agent",
            resource_id=project,
            channel="api",
        )
        
        return {
            "success": True,
            "agent": {
                "project": state.project,
                "status": state.status.value,
                "pid": state.pid,
                "task": state.current_task,
            }
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/agents/{project}")
async def get_agent(project: str):
    """Get agent status."""
    agent = agent_manager.get(project)
    if not agent:
        raise HTTPException(status_code=404, detail=f"Agent not found: {project}")
    
    return {
        "project": agent.project,
        "status": agent.status.value,
        "provider": agent.provider,
        "pid": agent.pid,
        "task": agent.current_task,
        "worktree": agent.worktree,
        "started_at": agent.started_at.isoformat() if agent.started_at else None,
        "last_activity": agent.last_activity.isoformat() if agent.last_activity else None,
        "error": agent.error,
        "retry_count": agent.retry_count,
    }


@app.get("/agents/{project}/logs")
async def get_agent_logs(project: str, lines: int = 100):
    """Get agent logs."""
    logs = agent_manager.get_logs(project, lines=lines)
    return {"project": project, "logs": logs}


@app.post("/agents/{project}/assign")
async def assign_to_agent(project: str, req: AssignRequest):
    """Assign a task to an agent."""
    try:
        state = agent_manager.assign_task(project, req.task)
        
        event_bus.emit(
            EventType.TASK_ASSIGNED,
            project=project,
            task=req.task,
        )
        
        return {
            "success": True,
            "agent": {
                "project": state.project,
                "status": state.status.value,
                "task": state.current_task,
            },
        }
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


# =============================================================================
# Task Queue
# =============================================================================

@app.get("/tasks")
async def list_tasks(
    project: str | None = None,
    status: str | None = None,
    include_completed: bool = True,
):
    """List tasks in the queue."""
    from .db.models import TaskStatus as DBTaskStatus
    
    status_filter = None
    if status:
        try:
            status_filter = DBTaskStatus(status)
        except ValueError:
            pass
    
    # Use SQLite repository — resolve name to UUID for filtering
    proj_id = resolve_project_id(project) if project else None
    tasks = task_repo.list(status=status_filter, project_id=proj_id, limit=100)
    
    # Filter out cancelled unless requested
    tasks = [t for t in tasks if t.status != DBTaskStatus.CANCELLED]
    
    return [
        {
            "id": t.id,
            "project": t.project,
            "description": t.description,
            "priority": t.priority.value,
            "status": t.status.value,
            "assigned_to": t.assigned_to,
            "created_at": t.created_at.isoformat(),
            "started_at": t.started_at.isoformat() if t.started_at else None,
            "completed_at": t.completed_at.isoformat() if t.completed_at else None,
            "result": t.result,
            "error": t.error,
            "metadata": t.metadata,
        }
        for t in tasks
    ]


@app.get("/recipes")
async def get_recipes():
    """Return list of available recipes (built-in + user)."""
    from .recipes import list_recipes
    result = list_recipes()
    logging.info(f"GET /recipes returning {len(result)} recipes")
    return result


class ClassifyRecipeRequest(BaseModel):
    goal: str = ""
    project: str | None = None
    project_kind: str | None = None


@app.post("/recipes/classify")
async def classify_recipe(body: ClassifyRecipeRequest):
    """Classify a raw goal into the best-fit recipe for the project's kind."""
    from .config import resolve_project_kind
    from .recipes import classify_goal_recipe

    kind = body.project_kind
    if not kind and body.project:
        proj = project_repo.get(body.project)
        kind = resolve_project_kind(
            body.project,
            config=proj.config if proj else None,
            project_path=proj.path if proj else None,
        )
    return classify_goal_recipe(body.goal, project_kind=kind or "code")


@app.post("/recipes")
async def create_recipe(request: Request):
    """Create a user recipe."""
    from .db.models import RecipeModel
    from .db.repositories import get_recipe_repo

    body = await request.json()
    name = (body.get("name") or "").strip()
    prompt_template = (body.get("prompt_template") or "").strip()
    if not name or not prompt_template:
        raise HTTPException(status_code=400, detail="name and prompt_template are required")

    recipe = RecipeModel(
        name=name,
        description=body.get("description", ""),
        prompt_template=prompt_template,
        model=body.get("model"),
        inputs=body.get("inputs"),
        tags=body.get("tags"),
    )
    created = get_recipe_repo().create(recipe)
    return {"id": created.id, "name": created.name}


@app.patch("/recipes/{recipe_id}")
async def update_recipe(recipe_id: str, request: Request):
    """Update a recipe. For built-ins, creates a DB override."""
    from .recipes import BUILTIN_RECIPES
    from .db.models import RecipeModel
    from .db.repositories import get_recipe_repo

    repo = get_recipe_repo()
    existing = repo.get(recipe_id)
    body = await request.json()

    if existing:
        # Update existing DB record
        if "name" in body:
            existing.name = body["name"]
        if "description" in body:
            existing.description = body["description"]
        if "prompt_template" in body:
            existing.prompt_template = body["prompt_template"]
        if "model" in body:
            existing.model = body["model"]
        if "inputs" in body:
            existing.inputs = body["inputs"]
        if "tags" in body:
            existing.tags = body["tags"]
        updated = repo.update(existing)
        return {"id": updated.id, "name": updated.name}

    # No DB record — must be a built-in, create a DB override
    builtin = BUILTIN_RECIPES.get(recipe_id)
    if not builtin:
        raise HTTPException(status_code=404, detail="Recipe not found")

    override = RecipeModel(
        id=recipe_id,
        name=body.get("name", builtin.name),
        description=body.get("description", builtin.description),
        prompt_template=body.get("prompt_template", builtin.prompt_template),
        model=body.get("model", builtin.model),
        inputs=body.get("inputs", builtin.inputs),
        tags=body.get("tags", list(builtin.tags)),
    )
    created = repo.create(override)
    return {"id": created.id, "name": created.name}


@app.delete("/recipes/{recipe_id}")
async def delete_recipe(recipe_id: str):
    """Delete a recipe. For built-in overrides, restores the default."""
    from .recipes import BUILTIN_RECIPES
    from .db.repositories import get_recipe_repo

    repo = get_recipe_repo()
    deleted = repo.delete(recipe_id)

    if not deleted and recipe_id not in BUILTIN_RECIPES:
        raise HTTPException(status_code=404, detail="Recipe not found")

    if recipe_id in BUILTIN_RECIPES:
        return {"ok": True, "restored": True}
    return {"ok": True}


@app.post("/tasks")
async def create_task(req: TaskRequest, request: Request):
    """Create a new task."""
    from .db.models import TaskPriority as DBTaskPriority, TaskStatus as DBTaskStatus

    try:
        priority = DBTaskPriority(req.priority)
    except ValueError:
        raise HTTPException(status_code=400, detail=f"Invalid priority: {req.priority}")

    # Handle recipe: use user-provided description if present, else render from template
    description = req.description
    metadata = None
    model = req.model  # explicit model from request takes priority
    if req.recipe_id:
        from .recipes import render_recipe, BUILTIN_RECIPES
        from .db.repositories import get_recipe_repo

        # Resolve recipe name and model for display
        recipe_name = req.recipe_id
        builtin = BUILTIN_RECIPES.get(req.recipe_id)
        if builtin:
            recipe_name = builtin.name
            if not model:
                model = builtin.model
        else:
            try:
                db_recipe = get_recipe_repo().get(req.recipe_id)
                if db_recipe:
                    recipe_name = db_recipe.name
                    if not model:
                        model = db_recipe.model
            except Exception:
                pass

        if not description.strip():
            # No user-provided description — render from template
            rendered = render_recipe(req.recipe_id, req.project or "default")
            if rendered is None:
                raise HTTPException(status_code=400, detail=f"Unknown recipe: {req.recipe_id}")
            description = rendered

        metadata = {"recipe_id": req.recipe_id, "recipe_name": recipe_name}

    # Store model in metadata so the worker can read it
    if model:
        metadata = metadata or {}
        metadata["model"] = model

    # Store provider in metadata so the worker can dispatch correctly
    if req.provider:
        metadata = metadata or {}
        metadata["provider"] = req.provider

    if not description.strip():
        raise HTTPException(status_code=400, detail="Task description is required")

    # Use SQLite repository — resolve project name to UUID
    proj_id = resolve_project_id(req.project or "default") or ""
    task = task_repo.create(
        project_id=proj_id,
        description=description,
        priority=priority,
        parent_task_id=req.parent_task_id,
        metadata=metadata,
    )
    
    # If requires review, update status
    if req.requires_review:
        task = task_repo.request_review(task.id, req.review_prompt or req.description) or task
    
    # Log event to SQLite
    event_repo.log(
        "task.created",
        project=req.project,
        task_id=task.id,
        message=f"Task created{' (requires review)' if req.requires_review else ''}: {req.description[:50]}",
    )
    
    event_bus.emit(
        EventType.TASK_CREATED,
        project=req.project,
        task_id=task.id,
        description=req.description,
    )

    # Broadcast state so connected dashboards see the new task immediately
    await get_state_machine()._broadcast_state()

    token_info = getattr(request.state, "token_info", None)
    audit(
        AuditAction.TASK_CREATED,
        actor_type="user" if token_info else "system",
        actor_id=token_info.id if token_info else None,
        resource_type="task",
        resource_id=task.id,
        channel="api",
        metadata={"project": req.project, "priority": req.priority},
    )
    
    return {
        "success": True,
        "task": {
            "id": task.id,
            "project": task.project,
            "description": task.description,
            "priority": task.priority.value,
            "status": task.status.value,
        },
    }


@app.get("/tasks/pending-review")
async def get_pending_review():
    """Get all tasks awaiting human review."""
    from .db.models import TaskStatus as DBTaskStatus
    
    tasks = task_repo.list(status=DBTaskStatus.AWAITING_REVIEW, limit=50)
    
    return [
        {
            "id": t.id,
            "project": t.project,
            "description": t.description,
            "priority": t.priority.value,
            "review_prompt": getattr(t, 'review_prompt', None),
            "created_at": t.created_at.isoformat(),
        }
        for t in tasks
    ]


@app.get("/tasks/{task_id}")
async def get_task(task_id: str):
    """Get a task by ID."""
    task = task_repo.get(task_id)
    if not task:
        raise HTTPException(status_code=404, detail=f"Task not found: {task_id}")
    
    return {
        "id": task.id,
        "project": task.project,
        "description": task.description,
        "priority": task.priority.value,
        "status": task.status.value,
        "assigned_to": task.assigned_to,
        "created_at": task.created_at.isoformat(),
        "started_at": task.started_at.isoformat() if task.started_at else None,
        "completed_at": task.completed_at.isoformat() if task.completed_at else None,
        "result": task.result,
        "error": task.error,
        "retry_count": task.retry_count,
    }


class TaskUpdate(BaseModel):
    status: str | None = None
    description: str | None = None
    priority: str | None = None


@app.patch("/tasks/{task_id}")
async def update_task(task_id: str, update: TaskUpdate, request: Request):
    """Update a task's fields."""
    task = task_repo.get(task_id)
    if not task:
        raise HTTPException(status_code=404, detail=f"Task not found: {task_id}")
    
    if update.status == "cancelled":
        task = task_repo.cancel(task_id)
        if task:
            event_repo.log("task.cancelled", project=task.project, task_id=task.id)
            await get_state_machine()._broadcast_state()
            return {"success": True, "task": {"id": task.id, "status": task.status.value}}
        raise HTTPException(status_code=400, detail="Cannot cancel task")
    
    raise HTTPException(status_code=400, detail="Unsupported update operation")


@app.post("/tasks/{task_id}/cancel")
async def cancel_task(task_id: str, request: Request):
    """Cancel a task."""
    task = task_repo.cancel(task_id)
    if not task:
        raise HTTPException(status_code=404, detail=f"Task not found or cannot be cancelled: {task_id}")
    
    event_repo.log(
        "task.cancelled",
        project=task.project,
        task_id=task.id,
        message="Task cancelled",
    )
    
    token_info = getattr(request.state, "token_info", None)
    audit(
        AuditAction.TASK_CANCELLED,
        actor_type="user" if token_info else "system",
        actor_id=token_info.id if token_info else None,
        resource_type="task",
        resource_id=task_id,
        channel="api",
    )
    
    return {"success": True, "task_id": task_id}


class TaskRetryRequest(BaseModel):
    description: str | None = None  # Optional new description
    priority: str | None = None  # Optional new priority
    model: str | None = None  # Optional model override
    provider: str | None = None  # Optional provider override ("cursor", "web")


class ChainedTaskRequest(BaseModel):
    project: str
    description: str
    priority: str = "normal"
    depends_on: list[str] | None = None  # Task IDs to wait for
    use_output_from: str | None = None  # Task ID whose output to inject as {{output}}


@app.post("/tasks/chain")
async def create_chained_task(req: ChainedTaskRequest, request: Request):
    """Create a task that depends on other tasks.
    
    The description can include {{output}} which will be replaced with
    the output from the use_output_from task when it runs.
    """
    from .db.models import TaskPriority as DBTaskPriority
    
    try:
        priority = DBTaskPriority(req.priority)
    except ValueError:
        raise HTTPException(status_code=400, detail=f"Invalid priority: {req.priority}")
    
    # Build dependencies list
    depends_on = req.depends_on or []
    if req.use_output_from and req.use_output_from not in depends_on:
        depends_on.append(req.use_output_from)
    
    # If using output from another task, check if it's complete and substitute
    description = req.description
    if req.use_output_from:
        source_task = task_repo.get(req.use_output_from)
        if source_task and source_task.status.value == "completed" and source_task.output:
            # Substitute output into description
            description = description.replace("{{output}}", source_task.output)
    
    chain_proj_id = resolve_project_id(req.project) or ""
    task = task_repo.create(
        project_id=chain_proj_id,
        description=description,
        priority=priority,
        depends_on=depends_on if depends_on else None,
        metadata={"use_output_from": req.use_output_from} if req.use_output_from else None,
    )
    
    event_bus.emit(
        EventType.TASK_CREATED,
        project=req.project,
        task_id=task.id,
    )
    
    return {
        "success": True,
        "task": {
            "id": task.id,
            "project": task.project,
            "description": task.description,
            "priority": task.priority.value,
            "status": task.status.value,
            "depends_on": task.depends_on,
        },
    }


@app.get("/tasks/{task_id}/output")
async def get_task_output(task_id: str):
    """Get the captured output from a completed task."""
    task = task_repo.get(task_id)
    if not task:
        raise HTTPException(status_code=404, detail=f"Task not found: {task_id}")
    
    return {
        "task_id": task_id,
        "status": task.status.value,
        "output": task.output,
        "output_artifacts": task.output_artifacts,
    }


class ReviewDecision(BaseModel):
    approved: bool
    comment: str | None = None
    modified_description: str | None = None  # Allow reviewer to edit task


@app.post("/tasks/{task_id}/review")
async def review_task(task_id: str, decision: ReviewDecision, request: Request):
    """Approve or reject a task awaiting review."""
    from .db.models import TaskStatus as DBTaskStatus
    
    task = task_repo.get(task_id)
    if not task:
        raise HTTPException(status_code=404, detail=f"Task not found: {task_id}")
    
    if task.status != DBTaskStatus.AWAITING_REVIEW:
        raise HTTPException(status_code=400, detail=f"Task is not awaiting review: {task.status}")
    
    token_info = getattr(request.state, "token_info", None)
    reviewer_id = token_info.id if token_info else "anonymous"
    
    if decision.approved:
        # Mark as pending so orchestrator picks it up
        task_repo.approve(task_id, reviewer_id, decision.modified_description)
        
        event_repo.log(
            "task.approved",
            project=task.project,
            task_id=task_id,
            message=f"Approved by {reviewer_id}",
        )
        
        return {"success": True, "action": "approved", "task_id": task_id}
    else:
        # Rejected - cancel the task
        task_repo.cancel(task_id)
        
        event_repo.log(
            "task.rejected",
            project=task.project,
            task_id=task_id,
            message=f"Rejected by {reviewer_id}: {decision.comment or 'no reason'}",
        )
        
        return {"success": True, "action": "rejected", "task_id": task_id}


@app.post("/tasks/{task_id}/retry")
async def retry_task(task_id: str, request: Request, body: TaskRetryRequest | None = None):
    """Retry a failed task (creates a new task with same or updated params)."""
    from .db.models import TaskPriority as DBTaskPriority
    
    original = task_repo.get(task_id)
    if not original:
        raise HTTPException(status_code=404, detail=f"Task not found: {task_id}")
    
    # Use provided values or fall back to original
    description = body.description if body and body.description else original.description
    priority = original.priority
    if body and body.priority:
        try:
            priority = DBTaskPriority(body.priority)
        except ValueError:
            raise HTTPException(status_code=400, detail=f"Invalid priority: {body.priority}")
    
    # Create new task — use the original task's project_id
    retry_proj_id = original.project_id or resolve_project_id(original.project) or ""
    # Build metadata: carry over model/provider from original, allow overrides
    orig_meta = original.metadata or {}
    retry_meta: dict = {"retried_from": task_id}
    # Carry over original model/provider, then apply overrides
    if orig_meta.get("model"):
        retry_meta["model"] = orig_meta["model"]
    if orig_meta.get("provider"):
        retry_meta["provider"] = orig_meta["provider"]
    if body and body.model is not None:
        retry_meta["model"] = body.model if body.model else retry_meta.pop("model", None)
    if body and body.provider is not None:
        retry_meta["provider"] = body.provider if body.provider else retry_meta.pop("provider", None)

    new_task = task_repo.create(
        project_id=retry_proj_id,
        description=description,
        priority=priority,
        metadata=retry_meta,
    )
    
    event_repo.log(
        "task.retried",
        project=original.project,
        task_id=new_task.id,
        message=f"Retried from {task_id}",
    )
    
    event_bus.emit(
        EventType.TASK_CREATED,
        project=original.project,
        task_id=new_task.id,
        description=description,
    )
    
    return {
        "success": True,
        "original_task_id": task_id,
        "new_task": {
            "id": new_task.id,
            "project": new_task.project,
            "description": new_task.description,
            "priority": new_task.priority.value,
            "status": new_task.status.value,
        },
    }


@app.post("/tasks/{task_id}/run")
async def run_task_now(task_id: str, request: Request):
    """Queue a task for execution by the worker.
    
    The task is marked as pending with high priority so the worker picks it up next.
    The actual agent spawning is handled by the worker process.
    """
    task = task_repo.get(task_id)
    if not task:
        raise HTTPException(status_code=404, detail=f"Task not found: {task_id}")
    
    from .db.models import TaskStatus as DBTaskStatus, TaskPriority as DBTaskPriority
    
    if task.status not in (DBTaskStatus.PENDING, DBTaskStatus.BLOCKED):
        raise HTTPException(status_code=400, detail=f"Task is not pending: {task.status}")

    task_repo.requeue(task_id)
    
    event_repo.log(
        "task.queued",
        project=task.project,
        task_id=task_id,
        message=f"Task queued for execution: {task.description[:50]}",
    )
    
    await get_state_machine()._broadcast_state()
    
    return {
        "success": True,
        "task_id": task_id,
        "message": "Task queued for worker execution",
        "status": "pending",
    }


@app.get("/tasks/stats")
async def task_stats():
    """Get queue statistics."""
    return task_repo.stats()


@app.delete("/tasks/{task_id}")
async def delete_task(task_id: str, request: Request):
    """Delete a completed/failed/cancelled task."""
    task = task_repo.get(task_id)
    if not task:
        raise HTTPException(status_code=404, detail=f"Task not found: {task_id}")
    try:
        deleted = task_repo.delete(task_id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if not deleted:
        raise HTTPException(status_code=400, detail="Failed to delete task")

    event_repo.log("task.deleted", project=task.project, task_id=task.id,
                   message=f"Task deleted: {task.description[:50]}")
    machine = get_state_machine()
    await machine._broadcast_state()
    return {"success": True, "task_id": task_id}


class TaskCleanupRequest(BaseModel):
    status: str | None = None  # "failed", "completed", "cancelled"
    project: str | None = None
    older_than_hours: int | None = None


@app.post("/tasks/cleanup")
async def cleanup_tasks(req: TaskCleanupRequest, request: Request):
    """Bulk-delete finished tasks matching filters."""
    project_id = None
    if req.project:
        project_id = resolve_project_id(req.project)
    count = task_repo.delete_batch(
        status=req.status,
        project_id=project_id,
        older_than_hours=req.older_than_hours,
    )
    if count > 0:
        event_repo.log("tasks.cleanup", message=f"Cleaned up {count} tasks")
        machine = get_state_machine()
        await machine._broadcast_state()
    return {"deleted": count}


# =============================================================================
# Worker Status
# =============================================================================

@app.get("/workers")
async def list_workers():
    """List all registered workers."""
    from .db.connection import get_db
    
    db = get_db("logs")
    rows = db.execute("""
        SELECT id, hostname, pid, status, last_heartbeat, max_concurrent, current_load, started_at
        FROM workers
        ORDER BY last_heartbeat DESC
    """).fetchall()
    
    workers = []
    for row in rows:
        workers.append({
            "id": row[0],
            "hostname": row[1],
            "pid": row[2],
            "status": row[3],
            "last_heartbeat": row[4],
            "max_concurrent": row[5],
            "current_load": row[6],
            "started_at": row[7],
        })
    
    return {"workers": workers}


@app.get("/workers/status")
async def worker_status():
    """Get worker system status."""
    from .db.connection import get_db
    from datetime import datetime, timedelta
    
    logs_db = get_db("logs")
    tasks_db = get_db("tasks")
    
    # Count workers by status
    cutoff = (datetime.now() - timedelta(seconds=60)).isoformat()
    
    active = logs_db.execute("""
        SELECT COUNT(*) FROM workers WHERE status = 'running' AND last_heartbeat >= ?
    """, (cutoff,)).fetchone()[0]
    
    total = logs_db.execute("SELECT COUNT(*) FROM workers").fetchone()[0]
    
    # Task queue stats
    pending = tasks_db.execute("SELECT COUNT(*) FROM tasks WHERE status = 'pending'").fetchone()[0]
    in_progress = tasks_db.execute("SELECT COUNT(*) FROM tasks WHERE status = 'in_progress'").fetchone()[0]
    claimed = tasks_db.execute("SELECT COUNT(*) FROM tasks WHERE claimed_by IS NOT NULL AND status = 'in_progress'").fetchone()[0]
    
    return {
        "workers": {
            "active": active,
            "total": total,
        },
        "tasks": {
            "pending": pending,
            "in_progress": in_progress,
            "claimed": claimed,
        },
        "healthy": active > 0 or pending == 0,
    }


# =============================================================================
# Process Management (Dev Servers, etc.)
# =============================================================================

class ProcessRegisterRequest(BaseModel):
    project: str
    name: str
    command: str
    cwd: str
    port: int | None = None
    kind: str = "service"


@app.get("/actions")
async def list_processes(project: str | None = None):
    """List all managed processes."""
    processes = process_manager.list(project=project)
    return [
        {
            "id": p.id,
            "project": p.project,
            "name": p.name,
            "type": p.process_type.value,
            "command": p.command,
            "status": p.status.value,
            "pid": p.pid,
            "port": p.port,
            "started_at": p.started_at.isoformat() if p.started_at else None,
            "error": p.error,
        }
        for p in processes
    ]


@app.post("/actions/register")
async def register_process(req: ProcessRegisterRequest):
    """Register a new process configuration."""
    from .db.models import ActionKind
    kind = ActionKind.COMMAND if req.kind == "command" else ActionKind.SERVICE
    state = process_manager.register(
        project=req.project,
        name=req.name,
        command=req.command,
        cwd=req.cwd,
        port=req.port,
        kind=kind,
    )
    machine = get_state_machine()
    await machine._broadcast_state()
    return {"success": True, "process": {"id": state.id, "status": state.status.value}}


class SuggestActionRequest(BaseModel):
    project: str
    description: str


@app.post("/actions/suggest")
async def suggest_action(req: SuggestActionRequest):
    """Ask LLM to suggest an action based on a natural language description."""
    from .process_discovery import read_project_files
    from ..llm import llm_generate

    project_repo = get_project_repo()
    project = project_repo.get(req.project)
    if not project:
        raise HTTPException(status_code=404, detail=f"Project '{req.project}' not found")

    # Read project files for context
    files = read_project_files(project.path)
    files_text = ""
    for filename, content in files.items():
        files_text += f"\n--- {filename} ---\n{content}\n"

    # Get existing actions for dedup awareness
    existing = process_manager.list(project=req.project)
    existing_text = ", ".join(f"{p.name} ({p.command})" for p in existing) if existing else "none"

    prompt = f"""A user wants to add an action to their project. Based on the project files, suggest the right command.

User request: "{req.description}"

Project: {req.project}
Project path: {project.path}
Existing actions: {existing_text}

Project files:
{files_text}

Return ONLY valid JSON (no markdown, no explanation):
{{
  "name": "short-name (e.g. lint, test, build, migrate)",
  "command": "the shell command to run (e.g. npm run lint, pytest, make lint)",
  "kind": "service or command (use service only for long-running servers with ports, command for everything else)",
  "port": null,
  "cwd": "subdirectory to run from, or null for project root. IMPORTANT: if the command relates to a package.json in a subdirectory like frontend/, set cwd to that subdirectory"
}}

Rules:
- kind should be "command" for build, test, lint, migrate, format, typecheck, etc.
- kind should be "service" only for long-running dev servers, APIs, workers
- port should only be set for services that listen on a port
- Use the actual commands from package.json scripts, Makefile targets, pyproject.toml scripts, etc.
- If unsure about cwd, use null (project root)
"""

    result = llm_generate(prompt, format_json=True)
    if not result or not isinstance(result, dict):
        raise HTTPException(status_code=500, detail="LLM failed to suggest an action")

    # Ensure required fields
    return {
        "name": result.get("name", "action"),
        "command": result.get("command", ""),
        "kind": result.get("kind", "command"),
        "port": result.get("port"),
        "cwd": result.get("cwd"),
    }


@app.post("/actions/{process_id}/start")
async def start_process(process_id: str, force: bool = False):
    """Start a registered process.

    Args:
        process_id: ID of the process to start
        force: If True, kill any process using the port before starting
    """
    try:
        state = process_manager.start(process_id, force=force)
        event_repo.log(
            "process.started",
            project=state.project,
            message=f"Started {state.name}: {state.command}",
        )
        machine = get_state_machine()
        await machine._broadcast_state()
        return {
            "success": True,
            "process": {
                "id": state.id,
                "status": state.status.value,
                "pid": state.pid,
                "port": state.port,
            },
        }
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.post("/actions/{process_id}/stop")
async def stop_process(process_id: str, force: bool = False):
    """Stop a running process."""
    try:
        state = process_manager.stop(process_id, force=force)
        event_repo.log(
            "process.stopped",
            project=state.project,
            message=f"Stopped {state.name}",
        )
        machine = get_state_machine()
        await machine._broadcast_state()
        return {"success": True, "process": {"id": state.id, "status": state.status.value}}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.post("/actions/{process_id}/restart")
async def restart_process(process_id: str):
    """Restart a process."""
    try:
        state = process_manager.restart(process_id)
        event_repo.log(
            "process.restarted",
            project=state.project,
            message=f"Restarted {state.name}",
        )
        machine = get_state_machine()
        await machine._broadcast_state()
        return {
            "success": True,
            "process": {
                "id": state.id,
                "status": state.status.value,
                "pid": state.pid,
            },
        }
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.get("/ports/{port}/info")
async def get_port_info(port: int):
    """Get information about process running on a port."""
    info = process_manager.get_port_process_info(port)
    if not info:
        return {"port": port, "in_use": False}
    return {"port": port, "in_use": True, **info}


@app.post("/ports/{port}/kill")
async def kill_port(port: int, force: bool = False):
    """Kill any process using the specified port.
    
    Args:
        port: Port number to free up
        force: If True, use SIGKILL instead of SIGTERM
    """
    result = process_manager.kill_port(port, force=force)
    event_repo.log(
        "port.killed",
        message=f"Killed processes on port {port}: {result['killed_pids']}",
    )
    return result


@app.post("/actions/{process_id}/attach")
async def attach_to_process(process_id: str, port: int | None = None):
    """Attach to an existing process.

    If port is provided, finds the process listening on that port (original behavior).
    If port is omitted, searches for a running process matching the action's
    command and cwd (for services without a port like 'uv run main.py').
    """
    if port is not None:
        state, verified = process_manager.attach_to_port(process_id, port)
        if not state or not verified:
            detail = (
                getattr(process_manager, "_last_attach_error", None)
                or f"No running process found on port {port} — nothing to attach to"
            )
            raise HTTPException(status_code=400, detail=detail)
        target_label = f"PID {state.pid}" if state.pid else "Docker/external listener"
        event_repo.log(
            "process.attached",
            message=f"Attached {state.id} to {target_label} on port {port}",
        )
    else:
        state, verified = process_manager.attach_to_command(process_id)
        if not state or not verified:
            detail = (
                getattr(process_manager, "_last_attach_error", None)
                or "No running process found matching this action's command — nothing to attach to"
            )
            raise HTTPException(status_code=400, detail=detail)
        event_repo.log(
            "process.attached",
            message=f"Attached {process_id} to PID {state.pid} by command match",
        )

    await get_state_machine()._broadcast_state()
    return {
        "id": state.id,
        "pid": state.pid,
        "port": state.port,
        "status": state.status.value,
    }


@app.post("/system/kill/{pid}")
async def kill_pid(pid: int, force: bool = False):
    """Kill a process by PID."""
    import signal
    
    sig = signal.SIGKILL if force else signal.SIGTERM
    try:
        os.kill(pid, sig)
        event_repo.log(
            "system.kill",
            message=f"Killed PID {pid} with signal {sig.name}",
        )
        return {"success": True, "pid": pid, "signal": sig.name}
    except ProcessLookupError:
        raise HTTPException(status_code=404, detail=f"Process not found: {pid}")
    except PermissionError:
        raise HTTPException(status_code=403, detail=f"Permission denied to kill PID: {pid}")


@app.get("/actions/{process_id}/logs")
async def get_process_logs(process_id: str, lines: int = 100):
    """Get logs for a process."""
    state = process_manager.get(process_id)
    if not state:
        raise HTTPException(status_code=404, detail=f"Process not found: {process_id}")
    
    logs = process_manager.get_logs(process_id, lines=lines)
    return {"process_id": process_id, "logs": logs}


@app.post("/actions/{process_id}/create-fix-task")
async def create_fix_task_from_process(process_id: str):
    """Create a task to fix a failed process error."""
    from .db.models import TaskPriority as DBTaskPriority
    
    state = process_manager.get(process_id)
    if not state:
        raise HTTPException(status_code=404, detail=f"Process not found: {process_id}")
    
    if state.status.value != "failed":
        raise HTTPException(status_code=400, detail="Process is not in failed state")
    
    # Get error details
    error_msg = state.error or "Unknown error"
    logs = process_manager.get_logs(process_id, lines=50)
    
    # Create task description
    description = f"""Fix the {state.name} process error for {state.project}.

Command that failed: {state.command}

Error:
{error_msg}

Recent logs:
{logs[-2000:] if len(logs) > 2000 else logs}
"""
    
    fix_proj_id = resolve_project_id(state.project) or ""
    task = task_repo.create(
        project_id=fix_proj_id,
        description=description,
        priority=DBTaskPriority.HIGH,
        metadata={"source": "process_error", "process_id": process_id},
    )
    
    event_repo.log(
        "task.created_from_error",
        project=state.project,
        task_id=task.id,
        message=f"Created fix task from failed process: {state.name}",
    )
    
    return {
        "success": True,
        "task": {
            "id": task.id,
            "project": task.project,
            "description": task.description[:100] + "...",
            "priority": task.priority.value,
        },
    }


@app.post("/projects/{project}/detect-actions")
async def detect_project_processes(
    project: str,
    use_llm: bool = True,
    force_rediscover: bool = False,
    ignore_config: bool = False,
):
    """Auto-detect and register dev processes/actions for a project.

    Priority:
      1. Centralized ``~/.rdc/projects/<name>.yaml`` or repo-local ``rdc.yaml``
         (validated against on-disk ``cwd`` directories; scaffold defaults marked
         ``generated_by: scaffold`` are bypassed when ``force_rediscover=True``
         so live discovery can refresh them, unless live discovery finds nothing).
      2. DB cache (unless ``force_rediscover=True``).
      3. Live LLM + heuristic discovery.

    Set ``ignore_config=True`` to bypass YAML config files completely.
    """
    from .process_discovery import (
        discover_processes,
        DiscoveredProcess,
        load_adt_config as load_project_rdc_config,
    )
    from .ports import get_port_manager
    from .db.repositories import get_process_config_repo, get_project_repo
    from .db.models import ActionKind as AK

    # Look up project in DB
    db_proj = get_project_repo().get(project)
    if not db_proj:
        raise HTTPException(status_code=404, detail=f"Project not found: {project}")
    project_path = db_proj.path
    port_manager = get_port_manager()
    process_config_repo = get_process_config_repo()

    # Resolve project name to UUID for DB operations
    proj_uuid = resolve_project_id(project) or _ensure_project_in_db(project)

    # Snapshot existing configs so stale entries & port assignments can be cleaned up
    previous_configs = process_config_repo.list(proj_uuid)

    # If forcing rediscovery, clear old cached configs and in-memory entries for this project
    if force_rediscover:
        process_config_repo.delete_by_project(proj_uuid)
        for proc in list(process_manager.list(project=project)):
            process_manager.remove(proc.id)

    # Priority 1: Check centralized ~/.rdc/projects/<name>.yaml or repo-local rdc.yaml
    discovered: list[DiscoveredProcess] = []
    method = "rdc.yaml"
    if not ignore_config:
        discovered = (
            load_project_rdc_config(
                project_path,
                project_name=project,
                skip_scaffold_defaults=force_rediscover,
            )
            or []
        )

    if not discovered:
        # Priority 2: Check DB cache (unless forcing rediscovery)
        if not force_rediscover:
            configs = process_config_repo.list(proj_uuid)
            if configs:
                discovered = [
                    DiscoveredProcess(
                        name=cfg.name,
                        command=cfg.command,
                        description=cfg.description or "",
                        default_port=cfg.port,
                        cwd=cfg.cwd,
                        kind=cfg.kind.value if hasattr(cfg.kind, "value") else (cfg.kind or "service"),
                    )
                    for cfg in configs
                ]
                method = "cache"

        # Priority 3: Live LLM / heuristic discovery (bypass config since we already checked it)
        if not discovered:
            discovered = discover_processes(
                project,
                project_path,
                use_llm=use_llm,
                ignore_config=True,
            )
            method = "llm" if use_llm else "heuristics"

            # If forced rediscovery bypassed a scaffold YAML and live discovery found nothing,
            # fall back to the validated scaffold config rather than leaving 0 actions.
            if not discovered and force_rediscover and not ignore_config:
                discovered = (
                    load_project_rdc_config(
                        project_path,
                        project_name=project,
                        skip_scaffold_defaults=False,
                    )
                    or []
                )
                if discovered:
                    method = "rdc.yaml"

    # Remove stale DB configs, in-memory entries, and port assignments no longer present
    new_ids = {f"{project}-{proc.name}".lower().replace(" ", "-") for proc in discovered}
    new_names = {proc.name for proc in discovered}
    for cfg in previous_configs:
        if cfg.id.lower() not in new_ids and cfg.name not in new_names:
            process_config_repo.delete(cfg.id)
            process_manager.remove(cfg.id)
            port_manager.release_port(project, cfg.name)

    registered = []
    for proc in discovered:
        # Determine the working directory
        if proc.cwd:
            cwd = str(Path(proc.cwd) if Path(proc.cwd).is_absolute() else (Path(project_path) / proc.cwd))
        else:
            cwd = project_path

        proc_kind = AK.COMMAND if proc.kind == "command" else AK.SERVICE

        # Assign port if this is a service with a default port
        port = None
        if proc.default_port and proc_kind == AK.SERVICE:
            port = port_manager.assign_port(project, proc.name, preferred=proc.default_port)
            # Adjust command with assigned port
            cmd = process_manager._adjust_command_port(proc.command, port)
        else:
            cmd = proc.command

        # Register the process/action (single canonical upsert with kind + description)
        state = process_manager.register(
            project=project,
            name=proc.name,
            command=cmd,
            cwd=cwd,
            port=port,
            kind=proc_kind,
            description=proc.description,
            discovered_by=method,
            force_update=True,
        )
        registered.append({
            "id": state.id,
            "name": proc.name,
            "kind": proc_kind.value,
            "command": cmd,
            "port": port,
            "description": proc.description,
        })

    return {
        "success": True,
        "detected": registered,
        "method": method,
    }


@app.post("/projects/{project}/detect-stack")
async def detect_project_stack(project: str):
    """Auto-detect project stack, test framework, and directories.

    Returns detected info without saving — the UI lets the user review first.
    """
    from .process_discovery import detect_stack

    from .db.repositories import get_project_repo
    db_proj = get_project_repo().get(project)
    if not db_proj:
        raise HTTPException(status_code=404, detail=f"Project not found: {project}")

    result = detect_stack(db_proj.path)
    return result


# =============================================================================
# Browser Sessions (Browserless + CDP)
# =============================================================================

@app.websocket("/browser/cdp-proxy")
async def browser_cdp_proxy(ws: WebSocket):
    """Proxy WebSocket between the screencast viewer and the browserless CDP endpoint."""
    import websockets as ws_lib
    from .browser import get_browser_manager

    if not await authenticate_websocket(ws, Permission.BROWSER_CONTROL):
        return

    target = ws.query_params.get("target", "")
    if not target:
        await ws.close(code=1008, reason="Missing target parameter")
        return

    # Extract target_id from ws URL (e.g. "localhost:9500/devtools/page/ABC123")
    target_id = target.rsplit("/", 1)[-1] if "/devtools/page/" in target else ""

    cdp_url = f"ws://{target}"
    await ws.accept()

    try:
        bm = get_browser_manager()

        # Try connecting to the target; if stale, discover a fresh page target
        try:
            cdp_ws_ctx = ws_lib.connect(
                cdp_url, max_size=50 * 1024 * 1024,
                ping_interval=20, ping_timeout=10,
            )
            cdp_ws = await cdp_ws_ctx.__aenter__()
        except Exception:
            # Target is stale — extract port and discover current page targets
            port_match = target.split("/")[0]  # e.g. "localhost:9500"
            browser_url = f"ws://{port_match}"
            try:
                async with ws_lib.connect(
                    browser_url, max_size=5 * 1024 * 1024,
                    open_timeout=5, close_timeout=2,
                ) as browser_ws:
                    await browser_ws.send(json.dumps({"id": 1, "method": "Target.getTargets", "params": {}}))
                    resp = json.loads(await asyncio.wait_for(browser_ws.recv(), timeout=5))
                    targets = resp.get("result", {}).get("targetInfos", [])
                    page_targets = [t for t in targets if t.get("type") == "page"]
                    if not page_targets:
                        await ws.close(code=1000, reason="Browser session ended")
                        return
                    new_target_id = page_targets[0]["targetId"]
                    new_cdp_url = f"ws://{port_match}/devtools/page/{new_target_id}"
                    cdp_ws_ctx = ws_lib.connect(
                        new_cdp_url, max_size=50 * 1024 * 1024,
                        ping_interval=20, ping_timeout=10,
                    )
                    cdp_ws = await cdp_ws_ctx.__aenter__()
                    logger.info(f"CDP proxy recovered to target {new_target_id}")
            except Exception as e:
                logger.error(f"CDP proxy target recovery failed: {e}")
                await ws.close(code=1000, reason="Browser session ended")
                return

        try:
            async def forward_to_cdp():
                try:
                    while True:
                        data = await ws.receive_text()
                        if target_id:
                            try:
                                msg = json.loads(data)
                                method = msg.get("method", "")
                                if method == "Emulation.setDeviceMetricsOverride":
                                    await bm.set_device_override(target_id, msg.get("params", {}))
                                elif method == "Emulation.setUserAgentOverride":
                                    ua = msg.get("params", {}).get("userAgent", "")
                                    await bm.set_ua_override(target_id, ua)
                                elif method == "Emulation.clearDeviceMetricsOverride":
                                    await bm.clear_device_override(target_id)
                            except (json.JSONDecodeError, Exception):
                                pass
                        await cdp_ws.send(data)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    pass

            async def forward_from_cdp():
                try:
                    async for msg in cdp_ws:
                        await ws.send_text(msg if isinstance(msg, str) else msg.decode())
                except asyncio.CancelledError:
                    raise
                except Exception:
                    pass

            await asyncio.gather(forward_to_cdp(), forward_from_cdp())
        finally:
            try:
                await cdp_ws.close()
            except Exception:
                pass
    except asyncio.CancelledError:
        raise
    except Exception as e:
        logger.error(f"CDP proxy error: {e}")
    finally:
        try:
            await ws.close()
        except Exception:
            pass


@app.get("/browser/resolve-target")
async def resolve_browser_target(port: int):
    """Resolve the current DevTools page target for a given container port.

    The viewer calls this before each reconnect attempt to get a fresh target URL
    (the target_id may change after browser recovery).
    """
    import websockets as ws_lib

    try:
        async with ws_lib.connect(
            f"ws://localhost:{port}", max_size=5 * 1024 * 1024,
            open_timeout=5, close_timeout=2,
        ) as browser_ws:
            await browser_ws.send(json.dumps({"id": 1, "method": "Target.getTargets", "params": {}}))
            resp = json.loads(await asyncio.wait_for(browser_ws.recv(), timeout=5))
            targets = resp.get("result", {}).get("targetInfos", [])
            page_targets = [t for t in targets if t.get("type") == "page"]
            if page_targets:
                tid = page_targets[0]["targetId"]
                return {"target": f"localhost:{port}/devtools/page/{tid}"}
            return {"target": None}
    except Exception as e:
        logger.warning(f"resolve-target failed for port {port}: {e}")
        return {"target": None}


@app.get("/browser/viewer")
async def browser_viewer(ws: str = ""):
    """Serve a standalone CDP screencast viewer page.

    The viewer connects to /browser/cdp-proxy?target=... and uses
    Page.startScreencast to render the remote browser on a canvas.
    Mouse/keyboard events are forwarded back through CDP.
    """
    return HTMLResponse(_BROWSER_VIEWER_HTML)


_BROWSER_VIEWER_HTML = """\
<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, maximum-scale=1, user-scalable=no">
<title>Browser Viewer</title>
<style>
  * { margin: 0; padding: 0; box-sizing: border-box; }
  html, body { width: 100%; height: 100%; overflow: hidden; background: #111; }
  canvas {
    display: block; width: 100%; height: 100%;
    object-fit: contain; cursor: default;
    touch-action: none;
  }
  #status {
    position: fixed; top: 50%; left: 50%; transform: translate(-50%, -50%);
    color: #888; font-family: system-ui, sans-serif; font-size: 14px;
    text-align: center; z-index: 10; pointer-events: none;
  }
  #status.hidden { display: none; }
  #stall-overlay {
    position: fixed; inset: 0; background: rgba(0,0,0,0.35);
    display: none; align-items: center; justify-content: center; z-index: 5;
    pointer-events: none;
  }
  #stall-overlay.visible { display: flex; }
  #stall-overlay .pill {
    background: rgba(0,0,0,0.7); color: #ccc; padding: 6px 16px;
    border-radius: 20px; font-family: system-ui, sans-serif; font-size: 13px;
  }
  @keyframes pulse-dot { 0%,80% { opacity: 0.3; } 40% { opacity: 1; } }
  #stall-overlay .dots span {
    animation: pulse-dot 1.4s infinite; margin-left: 2px;
  }
  #stall-overlay .dots span:nth-child(2) { animation-delay: 0.2s; }
  #stall-overlay .dots span:nth-child(3) { animation-delay: 0.4s; }
  /* Transparent typing overlay — invisible but focusable */
  #type-overlay {
    position: fixed; z-index: 15; opacity: 0;
    width: 1px; height: 1px; padding: 0; border: none;
    font-size: 16px; /* prevents iOS zoom on focus */
    caret-color: transparent;
    background: transparent; color: transparent;
    pointer-events: none;
  }
  #type-overlay.active { pointer-events: auto; width: 200px; height: 40px; }
</style>
</head>
<body>
<div id="status">Connecting...</div>
<div id="stall-overlay"><div class="pill">Updating<span class="dots"><span>.</span><span>.</span><span>.</span></span></div></div>
<canvas id="screen"></canvas>
<textarea id="type-overlay" autocomplete="off" autocorrect="off" autocapitalize="off" spellcheck="false"></textarea>
<script>
(function() {
  var canvas = document.getElementById('screen');
  var ctx = canvas.getContext('2d');
  var statusEl = document.getElementById('status');
  var stallOverlay = document.getElementById('stall-overlay');
  var typeOverlay = document.getElementById('type-overlay');

  var params = new URLSearchParams(location.search);
  var target = params.get('ws');
  var ticket = params.get('ticket');
  if (!target) { statusEl.textContent = 'Missing ws parameter'; return; }

  var proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
  var ws, cmdId = 1, screenW = 0, screenH = 0, scaleFactor = 1;
  var retryCount = 0, MAX_RETRIES = 5, currentTarget = target;
  var lastFrameTime = Date.now(), watchdogTimer = null, hasReceivedFrame = false;
  var lastInteractionTime = 0; // track user/agent activity
  var isTouchDevice = 'ontouchstart' in window || navigator.maxTouchPoints > 0;

  var portMatch = target.match(/localhost:(\\d+)/);
  var containerPort = portMatch ? parseInt(portMatch[1]) : 0;

  function buildWsUrl(t) {
    return proto + '//' + location.host + '/browser/cdp-proxy?target=' + encodeURIComponent(t)
      + (ticket ? '&ticket=' + encodeURIComponent(ticket) : '');
  }

  async function resolveTarget() {
    if (!containerPort) return null;
    try {
      var headers = {};
      try {
        var tok = localStorage.getItem('rdc_token');
        if (tok) headers['Authorization'] = 'Bearer ' + tok;
      } catch(e) {}
      var resp = await fetch('/browser/resolve-target?port=' + containerPort, { headers: headers });
      if (!resp.ok) return null;
      var data = await resp.json();
      return data.target || null;
    } catch(e) { return null; }
  }

  async function connectWithRetry() {
    if (retryCount >= MAX_RETRIES) {
      statusEl.textContent = 'Session ended.';
      statusEl.classList.remove('hidden');
      return;
    }
    if (retryCount > 0) {
      statusEl.textContent = 'Reconnecting (' + retryCount + '/' + MAX_RETRIES + ')...';
      var freshTarget = await resolveTarget();
      if (freshTarget) { currentTarget = freshTarget; }
      else if (retryCount >= 2) {
        statusEl.textContent = 'Session ended.';
        statusEl.classList.remove('hidden');
        return;
      }
    }
    connect();
  }

  function connect() {
    ws = new WebSocket(buildWsUrl(currentTarget));
    ws.onopen = function() {
      retryCount = 0;
      lastFrameTime = Date.now();
      statusEl.textContent = 'Starting screencast...';

      // On touch devices, set mobile viewport so Chrome renders responsive content
      // Use actual device pixel dimensions for crisp screencast
      var dpr = window.devicePixelRatio || 1;
      var vw = window.innerWidth || 390;
      var vh = window.innerHeight || 844;
      var pxW = Math.round(vw * dpr);
      var pxH = Math.round(vh * dpr);

      // Match rendering to the viewing device for responsive fidelity.
      // Use the device's full physical pixel resolution for sharp screencast.
      if (isTouchDevice) {
        send('Emulation.setDeviceMetricsOverride', {
          width: vw, height: vh, deviceScaleFactor: dpr, mobile: true
        });
        send('Emulation.setUserAgentOverride', {
          userAgent: 'Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1'
        });
      }

      // Request screencast at full physical pixel resolution
      send('Page.startScreencast', {
        format: 'jpeg', quality: 100, maxWidth: pxW, maxHeight: pxH,
        everyNthFrame: 1
      });

      // Watchdog: only restart screencast if frames stopped AFTER recent
      // user interaction (click, type, scroll). On a static page Chrome
      // naturally stops sending frames — that's fine, not a stall.
      if (watchdogTimer) clearInterval(watchdogTimer);
      watchdogTimer = setInterval(function() {
        var now = Date.now();
        var frameIdle = now - lastFrameTime;
        var sinceTap = now - lastInteractionTime;
        // Only intervene if: frames stopped for 3s AND there was a recent interaction (within 8s)
        if (ws && ws.readyState === 1 && frameIdle > 3000 && hasReceivedFrame && sinceTap < 8000) {
          stallOverlay.classList.add('visible');
          send('Page.startScreencast', {
            format: 'jpeg', quality: 100, maxWidth: pxW, maxHeight: pxH,
            everyNthFrame: 1
          });
        }
      }, 2000);
    };

    ws.onmessage = function(ev) {
      var msg;
      try { msg = JSON.parse(ev.data); } catch(e) { return; }
      if (msg.method === 'Page.screencastFrame') {
        var p = msg.params;
        lastFrameTime = Date.now();
        hasReceivedFrame = true;
        stallOverlay.classList.remove('visible');
        var img = new Image();
        img.onload = function() {
          if (canvas.width !== img.width || canvas.height !== img.height) {
            canvas.width = img.width;
            canvas.height = img.height;
          }
          ctx.drawImage(img, 0, 0);
          statusEl.classList.add('hidden');
          screenW = p.metadata.deviceWidth || img.width;
          screenH = p.metadata.deviceHeight || img.height;
          scaleFactor = p.metadata.deviceScaleFactor || 1;
        };
        img.src = 'data:image/jpeg;base64,' + p.data;
        send('Page.screencastFrameAck', { sessionId: p.sessionId });
      }
    };

    ws.onclose = function() {
      if (watchdogTimer) { clearInterval(watchdogTimer); watchdogTimer = null; }
      statusEl.classList.remove('hidden');
      retryCount++;
      setTimeout(connectWithRetry, 2000);
    };
    ws.onerror = function() {};
  }

  function send(method, params) {
    if (ws && ws.readyState === 1) {
      ws.send(JSON.stringify({ id: cmdId++, method: method, params: params || {} }));
    }
  }

  // ── Coordinate mapping ──
  function mapCoords(clientX, clientY) {
    // Map from viewer CSS coords to Chrome's CSS coords (not pixel buffer coords).
    // canvas.width = pixel buffer (e.g. 2560 for 1280@2x)
    // rect.width = CSS display size (e.g. 640px in sidebar)
    // screenW = Chrome's CSS viewport width (e.g. 1280)
    // We need: (click position in canvas) / (canvas CSS size) * (Chrome CSS viewport)
    var rect = canvas.getBoundingClientRect();
    var x = (clientX - rect.left) / rect.width * screenW;
    var y = (clientY - rect.top) / rect.height * screenH;
    return { x: Math.round(x), y: Math.round(y) };
  }

  function markInteraction() { lastInteractionTime = Date.now(); }

  // ── Desktop mouse events ──
  canvas.addEventListener('mousedown', function(e) {
    markInteraction();
    var c = mapCoords(e.clientX, e.clientY);
    send('Input.dispatchMouseEvent', { type: 'mousePressed', x: c.x, y: c.y, button: 'left', clickCount: 1 });
  });
  canvas.addEventListener('mouseup', function(e) {
    var c = mapCoords(e.clientX, e.clientY);
    send('Input.dispatchMouseEvent', { type: 'mouseReleased', x: c.x, y: c.y, button: 'left', clickCount: 1 });
  });
  canvas.addEventListener('mousemove', function(e) {
    var c = mapCoords(e.clientX, e.clientY);
    send('Input.dispatchMouseEvent', { type: 'mouseMoved', x: c.x, y: c.y });
  });

  // ── Touch events: tap = click, drag = scroll ──
  var touchStartPos = null, touchStartTime = 0, touchScrolling = false;
  var TAP_THRESHOLD = 10, TAP_TIME = 300;

  canvas.addEventListener('touchstart', function(e) {
    e.preventDefault();
    markInteraction();
    var t = e.touches[0];
    touchStartPos = { x: t.clientX, y: t.clientY };
    touchStartTime = Date.now();
    touchScrolling = false;
  }, { passive: false });

  canvas.addEventListener('touchmove', function(e) {
    e.preventDefault();
    if (!touchStartPos || e.touches.length < 1) return;
    var t = e.touches[0];
    var dx = t.clientX - touchStartPos.x;
    var dy = t.clientY - touchStartPos.y;
    if (!touchScrolling && Math.abs(dy) > TAP_THRESHOLD) {
      touchScrolling = true;
      // Dismiss keyboard when scrolling starts
      if (typeOverlay.classList.contains('active')) typeOverlay.blur();
    }
    if (touchScrolling) {
      var c = mapCoords(t.clientX, t.clientY);
      // Invert: dragging up = scroll down
      send('Input.dispatchMouseEvent', {
        type: 'mouseWheel', x: c.x, y: c.y, deltaX: 0, deltaY: -dy * 2
      });
      touchStartPos = { x: t.clientX, y: t.clientY };
    }
  }, { passive: false });

  canvas.addEventListener('touchend', function(e) {
    e.preventDefault();
    if (!touchStartPos) return;
    var elapsed = Date.now() - touchStartTime;
    if (!touchScrolling && elapsed < TAP_TIME) {
      // It was a tap — send click to the remote page
      var c = mapCoords(touchStartPos.x, touchStartPos.y);
      send('Input.dispatchMouseEvent', { type: 'mousePressed', x: c.x, y: c.y, button: 'left', clickCount: 1 });
      send('Input.dispatchMouseEvent', { type: 'mouseReleased', x: c.x, y: c.y, button: 'left', clickCount: 1 });
      // Toggle keyboard: if overlay is already focused, dismiss it.
      // Otherwise show it at tap location for typing.
      if (typeOverlay.classList.contains('active')) {
        typeOverlay.blur();
      } else {
        typeOverlay.style.left = touchStartPos.x + 'px';
        typeOverlay.style.top = touchStartPos.y + 'px';
        typeOverlay.classList.add('active');
        typeOverlay.value = '';
        typeOverlay.focus();
      }
    }
    touchStartPos = null;
  }, { passive: false });

  // ── Typing overlay: forward input to CDP ──
  var VK = {
    Backspace: 8, Tab: 9, Enter: 13, Escape: 27, Delete: 46,
    ArrowLeft: 37, ArrowUp: 38, ArrowRight: 39, ArrowDown: 40,
    Home: 36, End: 35, PageUp: 33, PageDown: 34,
  };

  typeOverlay.addEventListener('input', function(e) {
    markInteraction();
    var data = e.data;
    if (data) {
      // Use Input.insertText — the most reliable way to type any character
      // via CDP. Works for all chars including dots, symbols, emoji, etc.
      send('Input.insertText', { text: data });
    }
    typeOverlay.value = '';
  });

  typeOverlay.addEventListener('keydown', function(e) {
    var vk = VK[e.key];
    if (vk) {
      e.preventDefault();
      send('Input.dispatchKeyEvent', {
        type: 'keyDown', key: e.key, code: e.code,
        windowsVirtualKeyCode: vk, nativeVirtualKeyCode: vk
      });
      send('Input.dispatchKeyEvent', {
        type: 'keyUp', key: e.key, code: e.code,
        windowsVirtualKeyCode: vk, nativeVirtualKeyCode: vk
      });
    }
  });

  typeOverlay.addEventListener('blur', function() {
    typeOverlay.classList.remove('active');
  });

  // ── Desktop keyboard events (physical keyboard) ──
  document.addEventListener('keydown', function(e) {
    if (e.target === typeOverlay) return; // handled above
    e.preventDefault();
    markInteraction();
    var modifiers = (e.altKey ? 1 : 0) | (e.ctrlKey ? 2 : 0) | (e.metaKey ? 4 : 0) | (e.shiftKey ? 8 : 0);
    var p = { type: 'keyDown', key: e.key, code: e.code, modifiers: modifiers };
    if (e.key.length === 1) {
      p.type = 'rawKeyDown';
      p.windowsVirtualKeyCode = e.keyCode;
      p.nativeVirtualKeyCode = e.keyCode;
      send('Input.dispatchKeyEvent', p);
      send('Input.dispatchKeyEvent', { type: 'char', text: e.key, key: e.key, code: e.code, modifiers: modifiers });
    } else {
      var vk = VK[e.key] || e.keyCode || 0;
      if (vk) { p.windowsVirtualKeyCode = vk; p.nativeVirtualKeyCode = vk; }
      send('Input.dispatchKeyEvent', p);
    }
  });
  document.addEventListener('keyup', function(e) {
    if (e.target === typeOverlay) return;
    e.preventDefault();
    var vk = VK[e.key] || e.keyCode || 0;
    var p = {
      type: 'keyUp', key: e.key, code: e.code,
      modifiers: (e.altKey ? 1 : 0) | (e.ctrlKey ? 2 : 0) | (e.metaKey ? 4 : 0) | (e.shiftKey ? 8 : 0)
    };
    if (vk) { p.windowsVirtualKeyCode = vk; p.nativeVirtualKeyCode = vk; }
    send('Input.dispatchKeyEvent', p);
  });

  // Desktop scroll
  canvas.addEventListener('wheel', function(e) {
    e.preventDefault();
    markInteraction();
    var c = mapCoords(e.clientX, e.clientY);
    send('Input.dispatchMouseEvent', { type: 'mouseWheel', x: c.x, y: c.y, deltaX: e.deltaX, deltaY: e.deltaY });
  }, { passive: false });

  connectWithRetry();
})();
</script>
</body>
</html>
"""


def _authenticated_viewer_url(request: Request, viewer_url: str) -> str:
    token_info = getattr(request.state, "token_info", None)
    if not viewer_url or not token_info:
        return ""
    ticket = issue_websocket_ticket(token_info, "/browser/cdp-proxy")
    separator = "&" if "?" in viewer_url else "?"
    from urllib.parse import quote
    return f"{viewer_url}{separator}ticket={quote(ticket, safe='')}"


@app.post("/browser/start/{process_id}")
async def start_browser_session(process_id: str, request: Request, target_url: str | None = None):
    """Start a browser session for a process."""
    from .browser import get_browser_manager
    from .processes import get_process_manager

    bm = get_browser_manager()

    if not target_url:
        pm = get_process_manager()
        state = pm.get(process_id)
        if state and state.port:
            target_url = f"http://localhost:{state.port}"
        else:
            raise HTTPException(status_code=400, detail="No target_url and process has no port")

    session = await bm.create_session(process_id, target_url)

    if session.status.value == "failed":
        raise HTTPException(status_code=500, detail=session.error or "Failed to start browser")

    event_repo.log("browser.session_created", message=f"Browser session for {process_id}")

    # Check PinchTab attachment status
    from .pinchtab import check_health as _pt_health
    pinchtab_attached = _pt_health()

    return {
        "id": session.id,
        "process_id": session.process_id,
        "target_url": session.target_url,
        "container_port": session.container_port,
        "status": session.status.value,
        "viewer_url": _authenticated_viewer_url(request, bm.get_viewer_url(session.id)),
        "pinchtab_attached": pinchtab_attached,
    }


@app.get("/browser/sessions")
async def list_browser_sessions(request: Request):
    """List all browser sessions."""
    from .browser import get_browser_manager
    bm = get_browser_manager()
    await bm.ensure_connections()
    sessions = bm.list_sessions()
    return [
        {
            "id": s.id, "process_id": s.process_id,
            "project_id": s.project_id,
            "target_url": s.target_url,
            "container_port": s.container_port,
            "status": s.status.value,
            "viewer_url": _authenticated_viewer_url(request, bm.get_viewer_url(s.id)),
            "error": s.error,
        }
        for s in sessions
    ]


@app.get("/browser/sessions/{session_id}")
async def get_browser_session(session_id: str, request: Request):
    """Get a browser session."""
    from .browser import get_browser_manager
    bm = get_browser_manager()
    session = bm.get_session(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")
    return {
        "id": session.id, "process_id": session.process_id,
        "target_url": session.target_url,
        "container_port": session.container_port,
        "status": session.status.value,
        "viewer_url": _authenticated_viewer_url(request, bm.get_viewer_url(session.id)),
        "error": session.error,
    }


@app.post("/browser/sessions/{session_id}/stop")
async def stop_browser_session(session_id: str):
    """Stop a browser session."""
    from .browser import get_browser_manager
    bm = get_browser_manager()
    success = await bm.stop_session(session_id)
    if not success:
        raise HTTPException(status_code=404, detail="Session not found")
    event_repo.log("browser.session_stopped", message=f"Stopped browser session {session_id}")
    return {"success": True}


@app.post("/browser/start")
async def start_standalone_browser(request: Request, target_url: str, project: str | None = None):
    """Start a standalone browser session (not tied to a process)."""
    from .browser import get_browser_manager

    bm = get_browser_manager()
    project_id = resolve_project_id(project) if project else ""

    session = await bm.create_standalone_session(target_url, project_id=project_id)

    if session.status.value == "failed":
        raise HTTPException(status_code=500, detail=session.error or "Failed to start browser")

    event_repo.log("browser.session_created", message=f"Standalone browser session -> {target_url}")

    return {
        "id": session.id,
        "process_id": session.process_id,
        "target_url": session.target_url,
        "container_port": session.container_port,
        "status": session.status.value,
        "viewer_url": _authenticated_viewer_url(request, bm.get_viewer_url(session.id)),
    }


@app.post("/browser/sessions/{session_id}/navigate")
async def navigate_browser_session(session_id: str, url: str):
    """Navigate an existing browser session to a new URL."""
    from .browser import get_browser_manager

    bm = get_browser_manager()
    success = await bm.navigate_session(session_id, url)
    if not success:
        raise HTTPException(status_code=404, detail="Session not found or not running")

    event_repo.log("browser.navigated", message=f"Navigated {session_id} -> {url}")
    return {"success": True, "url": url}


@app.post("/browser/sessions/{session_id}/reload")
async def reload_browser_session(session_id: str):
    """Reload the current page in a browser session."""
    from .browser import get_browser_manager

    bm = get_browser_manager()
    success = await bm.reload_session(session_id)
    if not success:
        raise HTTPException(status_code=404, detail="Session not found or not running")
    return {"success": True}


@app.post("/browser/sessions/{session_id}/back")
async def go_back_browser_session(session_id: str):
    """Go back in browser history for a session."""
    from .browser import get_browser_manager

    bm = get_browser_manager()
    success = await bm.go_back_session(session_id)
    if not success:
        raise HTTPException(status_code=404, detail="Session not found or not running")
    return {"success": True}


@app.post("/browser/sessions/{session_id}/record/start")
async def start_recording(session_id: str):
    """Start rrweb recording for a browser session."""
    from .browser import get_browser_manager

    bm = get_browser_manager()
    session = bm.get_session(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")

    recording = await bm.start_recording(session_id, project_id=session.project_id or "")
    if not recording:
        raise HTTPException(status_code=500, detail="Failed to start recording")

    event_repo.log("recording.started", message=f"Recording started for {session_id}")
    return {
        "id": recording.id,
        "session_id": recording.session_id,
        "status": recording.status.value,
        "started_at": recording.started_at.isoformat(),
    }


@app.post("/browser/sessions/{session_id}/record/stop")
async def stop_recording(session_id: str):
    """Stop rrweb recording for a browser session."""
    from .browser import get_browser_manager

    bm = get_browser_manager()
    recording = await bm.stop_recording(session_id)
    if not recording:
        raise HTTPException(status_code=404, detail="No active recording found")

    event_repo.log("recording.stopped", message=f"Recording stopped: {recording.id}")
    return {
        "id": recording.id,
        "status": recording.status.value,
        "event_count": recording.event_count,
        "chunk_count": recording.chunk_count,
    }


@app.get("/recordings")
async def list_recordings(session_id: str | None = None):
    """List recordings."""
    from .recording import get_recording_manager

    rm = get_recording_manager()
    recordings = rm.list_recordings(session_id=session_id or "")
    return [
        {
            "id": r.id,
            "session_id": r.session_id,
            "project_id": r.project_id,
            "status": r.status.value,
            "started_at": r.started_at.isoformat(),
            "stopped_at": r.stopped_at.isoformat() if r.stopped_at else None,
            "event_count": r.event_count,
            "chunk_count": r.chunk_count,
        }
        for r in recordings
    ]


@app.get("/recordings/{recording_id}")
async def get_recording(recording_id: str):
    """Get recording metadata."""
    from .recording import get_recording_manager

    rm = get_recording_manager()
    recording = rm.get_recording(recording_id)
    if not recording:
        raise HTTPException(status_code=404, detail="Recording not found")
    return {
        "id": recording.id,
        "session_id": recording.session_id,
        "project_id": recording.project_id,
        "status": recording.status.value,
        "started_at": recording.started_at.isoformat(),
        "stopped_at": recording.stopped_at.isoformat() if recording.stopped_at else None,
        "event_count": recording.event_count,
        "chunk_count": recording.chunk_count,
    }


@app.get("/recordings/{recording_id}/events")
async def get_recording_events(recording_id: str, chunk: int = 0):
    """Get events for a recording chunk."""
    from .recording import get_recording_manager

    rm = get_recording_manager()
    recording = rm.get_recording(recording_id)
    if not recording:
        raise HTTPException(status_code=404, detail="Recording not found")

    events = rm.get_events(recording_id, chunk)
    return {
        "recording_id": recording_id,
        "chunk": chunk,
        "total_chunks": recording.chunk_count,
        "events": events,
    }


@app.delete("/recordings/{recording_id}")
async def delete_recording(recording_id: str):
    """Delete a recording and its chunk files."""
    from .recording import get_recording_manager
    import shutil

    rm = get_recording_manager()
    recording = rm.get_recording(recording_id)
    if not recording:
        raise HTTPException(status_code=404, detail="Recording not found")

    # Stop if still active
    if recording.status.value == "recording":
        rm.stop_recording(recording_id)

    # Delete chunk files
    rec_dir = rm.RECORDINGS_DIR / recording_id if hasattr(rm, 'RECORDINGS_DIR') else None
    from .config import get_rdc_home
    rec_dir = get_rdc_home() / "recordings" / recording_id
    if rec_dir.exists():
        shutil.rmtree(rec_dir)

    # Delete DB record
    from .db.connection import get_db
    db = get_db("rdc")
    db.execute("DELETE FROM recordings WHERE id = ?", (recording_id,))
    db.commit()

    return {"ok": True}


# =============================================================================
# Context Capture
# =============================================================================

@app.post("/context/capture")
async def capture_context(
    session_id: str | None = None,
    process_id: str | None = None,
    project: str | None = None,
    description: str = "",
):
    """Capture browser context (screenshot + accessibility tree)."""
    from .browser import get_browser_manager
    bm = get_browser_manager()

    if not session_id and process_id:
        s = bm.get_by_process(process_id)
        if s:
            session_id = s.id

    if not session_id:
        sessions = [s for s in bm.list_sessions() if s.status.value == "running"]
        if sessions:
            session_id = sessions[0].id

    if not session_id:
        raise HTTPException(status_code=404, detail="No active browser session. Start a Preview first.")

    if not project and process_id and "-" in process_id:
        project = process_id.rsplit("-", 1)[0]

    proj_id = resolve_project_id(project) if project else None
    snapshot = await bm.capture_context(
        session_id, project_id=proj_id, description=description,
    )
    if not snapshot:
        raise HTTPException(
            status_code=500,
            detail="Failed to capture context. The browser connection may have dropped — try again.",
        )

    return {
        "id": snapshot.id,
        "project": snapshot.project,
        "url": snapshot.url,
        "title": snapshot.title,
        "timestamp": snapshot.timestamp.isoformat(),
        "screenshot_path": snapshot.screenshot_path,
        "a11y_path": snapshot.a11y_path,
        "meta_path": snapshot.meta_path,
        "description": snapshot.description,
    }




@app.get("/context")
async def list_contexts(project: str | None = None, limit: int = 50):
    """List captured contexts."""
    from .browser import get_browser_manager
    bm = get_browser_manager()
    proj_id = ""
    if project:
        resolved = resolve_project_id(project)
        proj_id = resolved if resolved else ""
    contexts = bm.list_contexts(project_id=proj_id, limit=limit)
    return [
        {
            "id": c.id, "project": c.project, "url": c.url, "title": c.title,
            "timestamp": c.timestamp.isoformat(), "description": c.description,
            "screenshot_path": c.screenshot_path,
        }
        for c in contexts
    ]


@app.get("/context/{context_id}")
async def get_context(context_id: str):
    """Get context metadata and accessibility tree."""
    from .browser import get_browser_manager
    bm = get_browser_manager()
    ctx = bm.get_context(context_id)
    if not ctx:
        raise HTTPException(status_code=404, detail="Context not found")

    a11y = None
    if ctx.a11y_path and Path(ctx.a11y_path).exists():
        a11y = json.loads(Path(ctx.a11y_path).read_text())

    meta = None
    if ctx.meta_path and Path(ctx.meta_path).exists():
        meta = json.loads(Path(ctx.meta_path).read_text())

    return {
        "id": ctx.id, "project": ctx.project, "url": ctx.url, "title": ctx.title,
        "timestamp": ctx.timestamp.isoformat(), "description": ctx.description,
        "a11y": a11y, "meta": meta,
        "screenshot_path": ctx.screenshot_path,
    }


@app.get("/context/{context_id}/screenshot")
async def get_context_screenshot(context_id: str):
    """Get context screenshot image."""
    from fastapi.responses import FileResponse
    from .browser import get_browser_manager
    bm = get_browser_manager()
    ctx = bm.get_context(context_id)
    if not ctx or not ctx.screenshot_path:
        raise HTTPException(status_code=404, detail="Screenshot not found")
    filepath = Path(ctx.screenshot_path)
    if not filepath.exists():
        raise HTTPException(status_code=404, detail="Screenshot file missing")
    return FileResponse(filepath, media_type="image/png")


@app.delete("/context/{context_id}")
async def delete_context(context_id: str):
    """Delete a context snapshot."""
    from .browser import get_browser_manager
    bm = get_browser_manager()
    if not bm.delete_context(context_id):
        raise HTTPException(status_code=404, detail="Context not found")
    return {"success": True}


@app.post("/context/upload")
async def upload_context(
    file: UploadFile = File(...),
    project: str = Form("upload"),
    description: str = Form(""),
):
    """Upload a file (image or any other type) as a context snapshot."""
    from .browser import CONTEXTS_DIR, get_browser_manager
    from .db.models import ContextSnapshot
    from .db.repositories import resolve_project_id

    contents = await file.read(MAX_CONTEXT_UPLOAD_BYTES + 1)
    if len(contents) > MAX_CONTEXT_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="Context upload exceeds the 25 MB limit")

    bm = get_browser_manager()
    ctx_id = secrets.token_hex(4)
    ext = Path(file.filename or "upload.bin").suffix or ".bin"
    file_path = CONTEXTS_DIR / f"{ctx_id}{ext}"
    file_path.write_bytes(contents)

    project_id = resolve_project_id(project) or ""

    snapshot = ContextSnapshot(
        id=ctx_id, project=project, project_id=project_id,
        screenshot_path=str(file_path),
        description=description or file.filename or "Uploaded file",
    )
    bm._save_context(snapshot)

    return {
        "id": snapshot.id, "project": snapshot.project,
        "timestamp": snapshot.timestamp.isoformat(),
        "path": snapshot.screenshot_path,
        "description": snapshot.description,
    }


# =============================================================================
# Visual Streaming (VNC) — Legacy, being replaced by Browser Sessions
# =============================================================================

@app.get("/vnc/sessions")
async def list_vnc_sessions():
    """List all VNC sessions."""
    from .vnc import get_vnc_manager
    
    vnc_manager = get_vnc_manager()
    sessions = vnc_manager.list_sessions()
    
    return [
        {
            "id": s.id,
            "process_id": s.process_id,
            "target_url": s.target_url,
            "vnc_port": s.vnc_port,
            "web_port": s.web_port,
            "container_id": s.container_id,
            "status": s.status.value,
            "started_at": s.started_at.isoformat() if s.started_at else None,
            "error": s.error,
        }
        for s in sessions
    ]


@app.get("/vnc/sessions/{session_id}")
async def get_vnc_session(session_id: str):
    """Get a specific VNC session."""
    from .vnc import get_vnc_manager
    
    vnc_manager = get_vnc_manager()
    session = vnc_manager.get_session(session_id)
    
    if not session:
        raise HTTPException(status_code=404, detail=f"Session not found: {session_id}")
    
    return {
        "id": session.id,
        "process_id": session.process_id,
        "target_url": session.target_url,
        "vnc_port": session.vnc_port,
        "web_port": session.web_port,
        "viewer_url": f"http://localhost:{session.vnc_port}",
        "container_id": session.container_id,
        "status": session.status.value,
        "started_at": session.started_at.isoformat() if session.started_at else None,
        "error": session.error,
    }


@app.post("/vnc/sessions")
async def create_vnc_session(
    process_id: str,
    target_url: str | None = None,
    vnc_port: int | None = None,
):
    """Create a new VNC session for a process.
    
    Query params:
    - process_id: ID of the process to visualize
    - target_url: URL to open (optional, will auto-detect from process port)
    - vnc_port: Preferred VNC viewer port (optional)
    """
    from .vnc import get_vnc_manager
    
    vnc_manager = get_vnc_manager()
    
    # Auto-detect target URL from process if not provided
    if not target_url:
        state = process_manager.get(process_id)
        if not state:
            raise HTTPException(status_code=404, detail=f"Process not found: {process_id}")
        
        if not state.port:
            raise HTTPException(
                status_code=400,
                detail=f"Process {process_id} has no port configured. Provide target_url manually."
            )
        
        target_url = f"http://localhost:{state.port}"
    
    try:
        session = vnc_manager.create_session(
            process_id=process_id,
            target_url=target_url,
            preferred_vnc_port=vnc_port,
        )
        
        event_repo.log(
            "vnc.session_created",
            message=f"Created VNC session for {process_id}",
        )
        
        return {
            "success": True,
            "session": {
                "id": session.id,
                "process_id": session.process_id,
                "target_url": session.target_url,
                "vnc_port": session.vnc_port,
                "viewer_url": f"http://localhost:{session.vnc_port}",
                "status": session.status.value,
                "error": session.error,
            },
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/vnc/start/{process_id}")
async def start_vnc_for_process(process_id: str, target_url: str | None = None):
    """Convenience endpoint to start VNC session for a process."""
    from .vnc import get_vnc_manager
    
    vnc_manager = get_vnc_manager()
    
    if not target_url:
        state = process_manager.get(process_id)
        if not state:
            raise HTTPException(status_code=404, detail=f"Process not found: {process_id}")
        
        if not state.port:
            raise HTTPException(
                status_code=400,
                detail=f"Process {process_id} has no port configured."
            )
        
        target_url = f"http://localhost:{state.port}"
    
    try:
        session = vnc_manager.create_session(
            process_id=process_id,
            target_url=target_url,
        )
        
        event_repo.log("vnc.session_created", message=f"Created VNC session for {process_id}")
        
        return {
            "id": session.id,
            "process_id": session.process_id,
            "vnc_port": session.vnc_port,
            "viewer_url": f"http://localhost:{session.vnc_port}",
            "status": session.status.value,
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/vnc/sessions/{session_id}/stop")
async def stop_vnc_session(session_id: str):
    """Stop a VNC session."""
    from .vnc import get_vnc_manager
    
    vnc_manager = get_vnc_manager()
    success = vnc_manager.stop_session(session_id)
    
    if not success:
        raise HTTPException(status_code=404, detail=f"Session not found: {session_id}")
    
    event_repo.log(
        "vnc.session_stopped",
        message=f"Stopped VNC session {session_id}",
    )
    
    return {"success": True}


@app.post("/vnc/sessions/{session_id}/restart")
async def restart_vnc_session(session_id: str):
    """Restart a VNC session."""
    from .vnc import get_vnc_manager
    
    vnc_manager = get_vnc_manager()
    
    try:
        session = vnc_manager.restart_session(session_id)
        return {
            "success": True,
            "session": {
                "id": session.id,
                "status": session.status.value,
                "viewer_url": f"http://localhost:{session.vnc_port}",
            },
        }
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.delete("/vnc/sessions/{session_id}")
async def delete_vnc_session(session_id: str):
    """Delete a VNC session."""
    from .vnc import get_vnc_manager
    
    vnc_manager = get_vnc_manager()
    success = vnc_manager.delete_session(session_id)
    
    if not success:
        raise HTTPException(status_code=404, detail=f"Session not found: {session_id}")
    
    return {"success": True}


@app.get("/vnc/sessions/{session_id}/screenshot")
async def vnc_screenshot(session_id: str, full_page: bool = False):
    """Capture a screenshot from a VNC session.
    
    Args:
        session_id: VNC session ID.
        full_page: If true, capture the full scrollable page. Default is viewport only.
    """
    from .vnc import get_vnc_manager
    from fastapi.responses import Response
    
    vnc_mgr = get_vnc_manager()
    screenshot = vnc_mgr.capture_screenshot(session_id, full_page=full_page)
    
    if not screenshot:
        raise HTTPException(status_code=404, detail="Could not capture screenshot")
    
    return Response(content=screenshot, media_type="image/png")


# Voice Agent endpoints
_voice_manager = None

@app.post("/voice/start")
async def start_voice_server():
    """Start the LiveKit server and voice agent."""
    global _voice_manager
    
    try:
        from .voice_agent import VoiceAgentManager
        from .vnc import get_vnc_manager
        
        if _voice_manager is None:
            _voice_manager = VoiceAgentManager(vnc_manager=get_vnc_manager())
        
        success = await _voice_manager.start_livekit_server()
        if not success:
            raise HTTPException(status_code=500, detail="Failed to start LiveKit server")
        
        return {"success": True, "message": "LiveKit server started"}
    except ImportError as e:
        raise HTTPException(status_code=500, detail=f"LiveKit not installed: {e}")


@app.get("/voice/connection")
async def get_voice_connection(room: str = "rdc-voice"):
    """Get connection info for joining the voice room."""
    global _voice_manager
    
    try:
        from .voice_agent import VoiceAgentManager
        from .vnc import get_vnc_manager
        
        if _voice_manager is None:
            _voice_manager = VoiceAgentManager(vnc_manager=get_vnc_manager())
        
        return _voice_manager.get_connection_info(room)
    except ImportError as e:
        raise HTTPException(status_code=500, detail=f"LiveKit not installed: {e}")


@app.post("/voice/stop")
async def stop_voice_server():
    """Stop the LiveKit server."""
    global _voice_manager
    
    if _voice_manager:
        _voice_manager.stop_livekit_server()
    
    return {"success": True}


# Phone calling endpoints (Twilio)

@app.get("/voice/clients")
async def get_voice_clients():
    """List connected dashboard clients."""
    machine = get_state_machine()
    return {"clients": machine.get_connected_clients()}


@app.post("/voice/sessions")
async def create_voice_session(request: Request):
    """Create a provider-neutral voice session for browser/phone/live providers."""
    from .voice_runtime import get_voice_runtime

    data = await request.json() if request.headers.get("content-type", "").startswith("application/json") else {}
    session = get_voice_runtime().begin_session(
        transport=data.get("transport", "browser"),
        channel=data.get("channel", "desktop"),
        client_id=data.get("client_id"),
        project=data.get("project"),
        external_id=data.get("external_id"),
        state=data.get("state", "listening"),
    )
    return session.to_dict()


@app.post("/voice/sessions/{session_id}/event")
async def update_voice_session(session_id: str, request: Request):
    """Update voice session state from a channel implementation."""
    from .voice_runtime import get_voice_runtime

    data = await request.json()
    session = get_voice_runtime().update_session(
        session_id,
        state=data.get("state"),
        project=data.get("project"),
        transcript=data.get("transcript"),
        response=data.get("response"),
        error=data.get("error"),
        increment_turn=bool(data.get("increment_turn")),
    )
    if not session:
        raise HTTPException(status_code=404, detail="Voice session not found")
    return session.to_dict()


@app.post("/voice/sessions/{session_id}/end")
async def end_voice_session(session_id: str, request: Request):
    """End a voice session."""
    from .voice_runtime import get_voice_runtime

    data = await request.json() if request.headers.get("content-type", "").startswith("application/json") else {}
    session = get_voice_runtime().end_session(session_id, error=data.get("error"))
    if not session:
        raise HTTPException(status_code=404, detail="Voice session not found")
    return session.to_dict()


# ── Email Channel Endpoints ──────────────────────────────────────────────────

@app.get("/channels/email/config")
async def get_email_config():
    """Get email channel configuration (passwords masked)."""
    cfg = config.channels.email
    return {
        "enabled": cfg.enabled,
        "imap_host": cfg.imap_host,
        "imap_port": cfg.imap_port,
        "smtp_host": cfg.smtp_host,
        "smtp_port": cfg.smtp_port,
        "username": cfg.username or "",
        "from_address": cfg.from_address or "",
        "poll_interval": cfg.poll_interval,
        "allowed_senders": cfg.allowed_senders,
        "max_attachment_size_mb": cfg.max_attachment_size_mb,
        "default_project": cfg.default_project or "",
        "auto_close_hours": cfg.auto_close_hours,
        "has_password": bool(cfg.password),
    }


@app.post("/channels/email/config")
async def update_email_config(request: Request):
    """Update email channel configuration. Requires server restart to take effect."""
    data = await request.json()
    import yaml
    from pathlib import Path as _P

    config_path = _P("~/.rdc/config.yml").expanduser()
    existing = {}
    if config_path.exists():
        existing = yaml.safe_load(config_path.read_text()) or {}

    email_cfg = existing.setdefault("channels", {}).setdefault("email", {})
    # Update only provided fields
    for key in ["enabled", "imap_host", "imap_port", "smtp_host", "smtp_port",
                "username", "from_address", "poll_interval", "allowed_senders",
                "max_attachment_size_mb", "default_project", "auto_close_hours"]:
        if key in data:
            email_cfg[key] = data[key]

    # Store password in vault, not config
    if "password" in data and data["password"]:
        from .vault import set_secret
        set_secret("RDC_EMAIL_PASSWORD", data["password"])
    if "username" in data and data["username"]:
        from .vault import set_secret
        set_secret("RDC_EMAIL_USER", data["username"])

    config_path.write_text(yaml.dump(existing, sort_keys=False))
    return {"success": True, "message": "Email config saved. Restart server to apply."}


@app.get("/channels/email/status")
async def email_channel_status():
    """Get email channel status."""
    if not email_channel:
        return {"enabled": False, "running": False}
    return email_channel.get_status()


@app.get("/channels/email/threads")
async def email_list_threads(
    status: str | None = None,
    project_id: str | None = None,
    limit: int = 50,
    offset: int = 0,
):
    """List email threads with optional filters."""
    from .db.repositories import get_email_thread_repo
    repo = get_email_thread_repo()
    threads = repo.list_threads(status=status, project_id=project_id, limit=limit, offset=offset)
    return [t.model_dump(mode="json") for t in threads]


@app.get("/channels/email/threads/{thread_id}")
async def email_get_thread(thread_id: str):
    """Get a single email thread with all messages."""
    from .db.repositories import get_email_thread_repo
    repo = get_email_thread_repo()
    thread = repo.get_thread(thread_id)
    if not thread:
        raise HTTPException(status_code=404, detail="Thread not found")
    messages = repo.get_thread_messages(thread_id)
    return {
        **thread.model_dump(mode="json"),
        "messages": [m.model_dump(mode="json") for m in messages],
    }


@app.post("/channels/email/threads/{thread_id}/reply")
async def email_reply_thread(thread_id: str, request: Request):
    """Send a reply in an email thread."""
    if not email_channel:
        raise HTTPException(status_code=503, detail="Email channel not running")
    body = await request.json()
    message = body.get("message", "")
    if not message:
        raise HTTPException(status_code=400, detail="Message required")
    ok = await email_channel.send_reply(thread_id, message)
    if not ok:
        raise HTTPException(status_code=500, detail="Failed to send reply")
    return {"success": True}


@app.post("/channels/email/threads/{thread_id}/close")
async def email_close_thread(thread_id: str):
    """Close an email thread."""
    from .db.repositories import get_email_thread_repo
    from .db.models import EmailThreadStatus
    repo = get_email_thread_repo()
    ok = repo.update_thread_status(thread_id, EmailThreadStatus.CLOSED)
    if not ok:
        raise HTTPException(status_code=404, detail="Thread not found")
    return {"success": True}


@app.post("/channels/email/threads/{thread_id}/reopen")
async def email_reopen_thread(thread_id: str):
    """Reopen a closed email thread."""
    from .db.repositories import get_email_thread_repo
    from .db.models import EmailThreadStatus
    repo = get_email_thread_repo()
    ok = repo.update_thread_status(thread_id, EmailThreadStatus.ONGOING)
    if not ok:
        raise HTTPException(status_code=404, detail="Thread not found")
    return {"success": True}


@app.post("/channels/email/test")
async def email_send_test():
    """Send a test email to verify SMTP configuration."""
    if not email_channel:
        raise HTTPException(status_code=503, detail="Email channel not running")
    from_addr = email_channel.config.from_address or email_channel.config.username
    # Send to self
    from email.mime.text import MIMEText as _MIMEText
    import asyncio as _asyncio
    msg = _MIMEText("This is a test email from RDC Email Channel.", "plain")
    msg["From"] = from_addr
    msg["To"] = from_addr
    msg["Subject"] = "RDC Email Channel Test"
    try:
        await _asyncio.to_thread(email_channel._send_smtp, msg)
        return {"success": True, "sent_to": from_addr}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"SMTP test failed: {e}")


def _summarize_control_actions(actions: list[dict]) -> str:
    """Short human-readable toast describing control-plane actions routed to #system."""
    parts: list[str] = []
    for a in actions:
        name = a.get("action") or ""
        ok = a.get("success", True)
        if name == "create_project":
            proj = a.get("project") or "project"
            parts.append(f"Created project {proj}" if ok else f"Failed to create project {proj}")
        else:
            parts.append(name if ok else f"{name} failed")
    body = "; ".join(parts) if parts else "Control action completed"
    return f"{body} — see #system"


def _attach_route(metadata: dict, usage: dict | None) -> None:
    """Record the server-chosen provider and model on a chat message."""
    if not usage:
        return
    metadata["usage"] = usage
    if usage.get("model"):
        metadata["model"] = usage["model"]
    if usage.get("provider"):
        metadata["provider"] = usage["provider"]


@app.post("/orchestrator")
async def orchestrator_endpoint(
    request: Request,
    message: str | None = None,
    project: str | None = None,
    session_id: str | None = None,
    channel: str = "desktop",  # "desktop", "mobile", "voice"
):
    """Unified intent processing for all user input (voice, mobile, desktop)."""
    from .intent import (
        get_intent_engine, get_action_executor, build_orchestrator_context,
        load_nanobot_config, log_nanobot_interaction, extract_knowledge,
    )
    from .conversation import get_conversation_manager

    # Accept params from query string OR JSON body
    conversation_history: list[dict] | None = None
    client_id: str | None = None
    channel_id: str | None = None
    try:
        body = await request.json()
        if isinstance(body, dict):
            message = message or body.get("message")
            project = project or body.get("project")
            channel = body.get("channel", channel)
            client_id = body.get("client_id")
            channel_id = body.get("channel_id")
            conversation_history = body.get("conversation_history")
    except Exception:
        pass

    if not message:
        return {"response": "No message provided.", "actions": [], "usage": {}}

    # Check for async mode
    mode = "sync"
    try:
        body_check = await request.json() if hasattr(request, "json") else {}
        if isinstance(body_check, dict):
            mode = body_check.get("mode", "sync")
    except Exception:
        pass

    # Emit structured event for the user message
    from .channel_manager import emit
    emit("orchestrator.message_received", channel_id=channel_id, data={
        "message": message[:200], "project": project, "channel": channel,
    })

    async def _process_orchestrator(on_progress=None):
        """Core orchestrator logic — runs sync or as background task."""
        engine = get_intent_engine()
        executor = get_action_executor()

        # Build context from current state
        ctx = build_orchestrator_context(project, session_id, channel, client_id=client_id)
        # channel_id from the request is the single source of truth for the
        # active workstream — it reflects what the user is actually viewing.
        # Unconditionally override both id and name so the LLM can't be told
        # a different workstream than the one the user is looking at.
        if channel_id:
            ctx.active_workstream_id = channel_id
            ctx.active_workstream = None
            for ws in ctx.workstreams:
                if ws.get("id") == channel_id:
                    ctx.active_workstream = ws.get("name")
                    ws_projects = [p for p in (ws.get("project_names") or []) if p]
                    if ws_projects and (not ctx.project or ctx.project not in ws_projects):
                        ctx.project = ws_projects[0]
                    break

        # Process intent via LLM, passing conversation history for multi-turn context
        result = await engine.process(
            message,
            ctx,
            conversation_history=conversation_history,
            on_progress=on_progress,
        )

        # Execute actions (skip tools already executed in the LLM tool loop)
        from .intent import TOOLS_WITH_OUTPUT as _ALREADY_EXECUTED
        executed = []
        for action in result.actions:
            if action.name in _ALREADY_EXECUTED:
                executed.append(action.result or {
                    "action": action.name,
                    "success": True,
                    "type": "server",
                    **action.params,
                })
            else:
                outcome = await executor.execute(action.name, action.params, ctx)
                executed.append(outcome)

        # Save turns to server-side conversation thread
        try:
            conv_mgr = get_conversation_manager()
            thread_id = conv_mgr.get_or_create_thread(project)
            conv_mgr.append_turn(thread_id, "user", message, channel=channel, client_id=client_id)
            conv_mgr.append_turn(thread_id, "assistant", result.response, channel=channel, actions=executed)
        except Exception:
            logger.debug("Failed to save conversation turn", exc_info=True)

        # Layer 1: Log raw interaction (audit)
        try:
            log_nanobot_interaction(
                channel=channel,
                project=project,
                message=message,
                response=result.response,
                actions=executed,
                model=result.usage.get("model", "unknown"),
                prompt_tokens=result.usage.get("prompt_tokens", 0),
                completion_tokens=result.usage.get("completion_tokens", 0),
                duration_ms=result.usage.get("duration_ms", 0),
            )
        except Exception:
            pass

        # Layer 2: Extract knowledge async (fire-and-forget)
        cfg = load_nanobot_config()
        if project and cfg.get("llm_provider") != "ollama":
            asyncio.create_task(extract_knowledge(message, result.response, project, executed))

        resp = {
            "response": result.response,
            "executed": executed,
            "actions": [{"name": a.name, "params": a.params} for a in result.actions],
            "options": result.options or None,
            "usage": result.usage,
        }
        # Include A2UI components if present
        if result.ui_components:
            resp["ui_components"] = result.ui_components
        return resp

    # Async mode: return immediately, post result to channel when done
    if mode == "async" and channel_id:
        async def _background():
            from .state_machine import get_state_machine as _gsm
            ok = False

            async def _emit_progress(stage: str):
                try:
                    await _gsm()._broadcast_event("orchestrator_status", {
                        "channel_id": channel_id,
                        "client_id": client_id,
                        "status": "working",
                        "stage": stage,
                    })
                except Exception:
                    logger.debug("Failed to broadcast orchestrator_status", exc_info=True)

            try:
                await _emit_progress("Thinking…")
                result = await _process_orchestrator(on_progress=_emit_progress)
                from .intent import CLIENT_NAV_ACTIONS, CONTROL_INTENTS, SYSTEM_CHANNEL_ID
                from .channel_manager import get_channel_manager
                from .state_machine import get_state_machine

                executed = result.get("executed") or []
                nav_actions = [a for a in executed if a.get("action") in CLIENT_NAV_ACTIONS]
                other_actions = [a for a in executed if a.get("action") not in CLIENT_NAV_ACTIONS]
                control_actions = [a for a in other_actions if a.get("action") in CONTROL_INTENTS]
                non_control_actions = [a for a in other_actions if a.get("action") not in CONTROL_INTENTS]

                # Route client-side nav actions (plus newly opened live tabs) to the
                # originating client only. Broadcasting would cause every connected
                # client to switch, and embedding them in a channel message never
                # triggers dispatch.
                dispatch_actions = list(nav_actions) + [
                    a for a in other_actions
                    if a.get("action") == "open_terminal" and a.get("success", True) and a.get("terminal_id")
                ]
                if dispatch_actions and client_id:
                    try:
                        await get_state_machine().send_to_client(client_id, {
                            "type": "orchestrator_dispatch",
                            "data": {"actions": dispatch_actions, "client_id": client_id},
                        })
                    except Exception:
                        logger.debug("Failed to send orchestrator_dispatch", exc_info=True)

                response_text = result.get("response") or ""
                has_ui = bool(result.get("ui_components"))
                # Navigation-only exchanges (e.g. "switch to workstream X") with a
                # short confirmation don't need to land in chat history — the
                # visible UI change IS the confirmation. But only suppress when
                # every nav action actually succeeded; otherwise the user must
                # see the failure (e.g. "No workstream matching 'foo'") or they
                # get a ghost confirmation for something that never happened.
                nav_all_succeeded = all(a.get("success", True) for a in nav_actions)
                nav_only = bool(nav_actions) and not other_actions and not has_ui and nav_all_succeeded
                if nav_only and len(response_text) < 160:
                    return
                # If nav actions failed, replace the over-optimistic auto-confirm
                # response (_auto_confirm echoes the LLM's intent verbatim without
                # knowing the executor failed) with the executor's error.
                if nav_actions and not nav_all_succeeded:
                    errors = [a.get("error") for a in nav_actions if not a.get("success", True) and a.get("error")]
                    if errors:
                        response_text = " ".join(errors)

                # Control-plane intents (create_project, etc.) post to #system
                # regardless of origin so workstream history stays focused on
                # the work of that workstream. The originating client gets a
                # toast pointing them at #system. When a turn mixes control
                # and workstream-scope actions (e.g. "create project foo and
                # add a task to fix login"), split into two posts so the
                # workstream doesn't lose visibility of its own tasks.
                cm = get_channel_manager()
                sm = get_state_machine()

                async def _post_and_broadcast(target: str, content: str, metadata: dict | None):
                    if not (content or metadata):
                        return
                    msg = cm.post_message(
                        target,
                        role="orchestrator",
                        content=content,
                        metadata=metadata if metadata else None,
                    )
                    try:
                        await sm._broadcast_event("channel_message", {
                            "channel_id": target,
                            "message_id": msg.id,
                        })
                    except Exception:
                        logger.debug("Failed to broadcast channel_message", exc_info=True)

                reroute_control = bool(control_actions) and channel_id != SYSTEM_CHANNEL_ID

                if reroute_control:
                    # Toast points the origin client at #system.
                    if client_id:
                        summary = _summarize_control_actions(control_actions)
                        try:
                            await sm.send_to_client(client_id, {
                                "type": "toast",
                                "data": {"text": summary, "level": "info", "channel_id": SYSTEM_CHANNEL_ID},
                            })
                        except Exception:
                            logger.debug("Failed to send control-intent toast", exc_info=True)

                    # Control-plane post lands in #system with only the
                    # control actions attached.
                    system_metadata: dict = {"type": "action_results", "actions": control_actions}
                    _attach_route(system_metadata, result.get("usage"))
                    await _post_and_broadcast(
                        SYSTEM_CHANNEL_ID,
                        _summarize_control_actions(control_actions),
                        system_metadata,
                    )

                    # Workstream-scope remainder (tasks, agents, commands, UI)
                    # still posts to the origin channel.
                    origin_metadata: dict = {}
                    if has_ui:
                        origin_metadata["type"] = "a2ui"
                        origin_metadata["components"] = result["ui_components"]
                    elif non_control_actions:
                        origin_metadata["type"] = "action_results"
                        origin_metadata["actions"] = non_control_actions
                        origin_metadata["response"] = response_text
                    if non_control_actions or has_ui or response_text:
                        _attach_route(origin_metadata, result.get("usage"))
                        await _post_and_broadcast(channel_id, response_text, origin_metadata)
                else:
                    metadata: dict = {}
                    if has_ui:
                        metadata["type"] = "a2ui"
                        metadata["components"] = result["ui_components"]
                    elif other_actions:
                        metadata["type"] = "action_results"
                        metadata["actions"] = other_actions
                        metadata["response"] = response_text
                    _attach_route(metadata, result.get("usage"))
                    await _post_and_broadcast(channel_id, response_text, metadata)
                ok = True
            except Exception as exc:
                logger.exception("Background orchestrator task failed")
                try:
                    from .channel_manager import get_channel_manager
                    from .scrubber import SecretScrubber
                    cm = get_channel_manager()
                    raw_reason = SecretScrubber().scrub(str(exc)).strip().splitlines()[0][:140]
                    reason = f"{type(exc).__name__}: {raw_reason}" if raw_reason else type(exc).__name__
                    err_msg = cm.post_message(
                        channel_id,
                        role="system",
                        content=f"Orchestrator error ({reason}) — please try again.",
                    )
                    try:
                        await _gsm()._broadcast_event("channel_message", {
                            "channel_id": channel_id,
                            "message_id": err_msg.id,
                        })
                    except Exception:
                        logger.debug("Failed to broadcast error channel_message", exc_info=True)
                except Exception:
                    pass
            finally:
                # Terminal "this async send is done" signal to the origin client.
                # Unblocks UI pollers regardless of whether the reply landed in
                # the origin channel, was routed to #system, or suppressed.
                if client_id:
                    try:
                        await _gsm().send_to_client(client_id, {
                            "type": "orchestrator_complete",
                            "data": {"channel_id": channel_id, "client_id": client_id, "ok": ok},
                        })
                    except Exception:
                        logger.debug("Failed to send orchestrator_complete", exc_info=True)

        asyncio.create_task(_background())
        return {"response": "Working on it...", "async": True, "executed": [], "actions": [], "usage": {}}

    # Sync mode: wait for result
    return await _process_orchestrator()


@app.post("/conversation/clear")
async def clear_conversation(request: Request):
    """Clear conversation thread for a project."""
    from .conversation import get_conversation_manager
    project = None
    try:
        body = await request.json()
        if isinstance(body, dict):
            project = body.get("project")
    except Exception:
        pass
    conv_mgr = get_conversation_manager()
    cleared = conv_mgr.clear_thread(project)
    return {"cleared": cleared, "project": project}


@app.get("/config/nanobot")
async def get_nanobot_config():
    """Get Nanobot (orchestrator) configuration."""
    from .intent import load_nanobot_config, AVAILABLE_MODELS
    return {
        "config": load_nanobot_config(),
        "available_models": AVAILABLE_MODELS,
    }


@app.patch("/config/nanobot")
async def update_nanobot_config(request: Request):
    """Update Nanobot (orchestrator) configuration."""
    from .intent import load_nanobot_config, save_nanobot_config, _get_model_router
    body = await request.json()
    existing = load_nanobot_config()
    existing.update(body)
    saved = save_nanobot_config(existing)
    # Invalidate model router cache so new routing_mode / overrides take effect
    _get_model_router().invalidate()
    return {"success": True, "config": saved}


@app.get("/config/llm-providers")
async def get_llm_providers():
    """Built-in providers plus OpenAI-compatible endpoints the user added."""
    from .llm_providers import list_providers
    return {"providers": list_providers()}


@app.post("/config/llm-providers")
async def create_llm_provider(request: Request):
    from .llm_providers import add_provider
    body = await request.json()
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="Expected a JSON object")
    try:
        created = add_provider(
            str(body.get("label") or ""),
            str(body.get("base_url") or ""),
            str(body.get("secret_name") or ""),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"provider": created}


@app.delete("/config/llm-providers/{provider_id}")
async def remove_llm_provider(provider_id: str):
    from .llm_providers import delete_provider
    try:
        delete_provider(provider_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"success": True}


# ---------------------------------------------------------------------------
# PinchTab browser automation config + endpoints
# ---------------------------------------------------------------------------

@app.get("/config/pinchtab")
async def get_pinchtab_config():
    """Get PinchTab configuration and status."""
    from .pinchtab import load_pinchtab_config, check_health, get_pinchtab_client
    cfg = load_pinchtab_config()
    available = check_health(cfg.get("port", 9867)) if cfg.get("enabled", True) else False
    tabs = []
    if available:
        try:
            client = get_pinchtab_client()
            if client:
                tabs_data = await client.tabs()
                tabs = tabs_data.get("tabs", []) if isinstance(tabs_data, dict) else []
        except Exception:
            pass
    return {
        "config": cfg,
        "status": {"available": available, "tabs": tabs},
    }


@app.patch("/config/pinchtab")
async def update_pinchtab_config(request: Request):
    """Update PinchTab configuration."""
    from .pinchtab import load_pinchtab_config, save_pinchtab_config, invalidate_health_cache
    body = await request.json()
    existing = load_pinchtab_config()
    existing.update(body)
    saved = save_pinchtab_config(existing)
    invalidate_health_cache()
    return {"success": True, "config": saved}


@app.get("/pinchtab/status")
async def pinchtab_status():
    """Get PinchTab health and open tabs."""
    from .pinchtab import load_pinchtab_config, get_pinchtab_client
    cfg = load_pinchtab_config()
    if not cfg.get("enabled", True):
        return {"available": False, "reason": "disabled", "tabs": []}
    client = get_pinchtab_client()
    if not client:
        return {"available": False, "reason": "no client", "tabs": []}
    healthy = await client.health()
    tabs = []
    if healthy:
        try:
            tabs_data = await client.tabs()
            tabs = tabs_data.get("tabs", []) if isinstance(tabs_data, dict) else []
        except Exception:
            pass
    return {"available": healthy, "tabs": tabs}


@app.post("/pinchtab/navigate")
async def pinchtab_navigate(request: Request):
    """Navigate browser to URL."""
    from .pinchtab import get_pinchtab_client
    client = get_pinchtab_client()
    if not client:
        raise HTTPException(status_code=503, detail="PinchTab not available or disabled")
    if not await client.ensure_running():
        raise HTTPException(status_code=503, detail="PinchTab failed to start")
    body = await request.json()
    url = body.get("url", "")
    tab_id = body.get("tab_id")
    result = await client.navigate(url, tab_id=tab_id)
    return result


@app.get("/pinchtab/snapshot")
async def pinchtab_snapshot(tab_id: str | None = None):
    """Get interactive element tree."""
    from .pinchtab import get_pinchtab_client
    client = get_pinchtab_client()
    if not client:
        raise HTTPException(status_code=503, detail="PinchTab not available or disabled")
    return await client.snapshot(tab_id=tab_id)


@app.post("/pinchtab/action")
async def pinchtab_action(request: Request):
    """Execute browser action (click, fill, type)."""
    from .pinchtab import get_pinchtab_client
    client = get_pinchtab_client()
    if not client:
        raise HTTPException(status_code=503, detail="PinchTab not available or disabled")
    body = await request.json()
    action_type = body.get("type", body.get("kind", "click"))
    ref = body.get("ref", "e0")
    value = body.get("value")
    tab_id = body.get("tab_id")
    result = await client.action(action_type, ref, value=value, tab_id=tab_id)
    return result


@app.get("/pinchtab/text")
async def pinchtab_text(tab_id: str | None = None):
    """Extract readable page text."""
    from .pinchtab import get_pinchtab_client
    client = get_pinchtab_client()
    if not client:
        raise HTTPException(status_code=503, detail="PinchTab not available or disabled")
    return await client.text(tab_id=tab_id)


@app.get("/pinchtab/screenshot")
async def pinchtab_screenshot(tab_id: str | None = None):
    """Get screenshot as base64 PNG."""
    from .pinchtab import get_pinchtab_client
    client = get_pinchtab_client()
    if not client:
        raise HTTPException(status_code=503, detail="PinchTab not available or disabled")
    return await client.screenshot(tab_id=tab_id)


@app.post("/pinchtab/evaluate")
async def pinchtab_evaluate(request: Request):
    """Evaluate JavaScript expression in browser."""
    from .pinchtab import get_pinchtab_client
    client = get_pinchtab_client()
    if not client:
        raise HTTPException(status_code=503, detail="PinchTab not available or disabled")
    body = await request.json()
    expression = body.get("expression", "")
    tab_id = body.get("tab_id")
    return await client.evaluate(expression, tab_id=tab_id)


@app.post("/pinchtab/find")
async def pinchtab_find(request: Request):
    """Find elements on page by natural language description."""
    from .pinchtab import get_pinchtab_client
    client = get_pinchtab_client()
    if not client:
        raise HTTPException(status_code=503, detail="PinchTab not available or disabled")
    body = await request.json()
    description = body.get("description", "")
    tab_id = body.get("tab_id")
    return await client.find(description, tab_id=tab_id)


@app.post("/pinchtab/tabs/{tab_id}/close")
async def pinchtab_close_tab(tab_id: str):
    """Close a PinchTab browser tab."""
    from .pinchtab import get_pinchtab_client
    client = get_pinchtab_client()
    if not client:
        raise HTTPException(status_code=503, detail="PinchTab not available or disabled")
    return await client.close_tab(tab_id)


@app.get("/pinchtab/pdf")
async def pinchtab_pdf(tab_id: str | None = None):
    """Get page as PDF."""
    from .pinchtab import get_pinchtab_client
    from starlette.responses import Response
    client = get_pinchtab_client()
    if not client:
        raise HTTPException(status_code=503, detail="PinchTab not available or disabled")
    pdf_bytes = await client.pdf(tab_id=tab_id)
    return Response(content=pdf_bytes, media_type="application/pdf", headers={"Content-Disposition": "attachment; filename=page.pdf"})


def _build_action_result_spec(actions: list, results: list) -> dict | None:
    """Build a json-render spec from agent action results."""
    if not actions and not results:
        return None

    elements: dict = {
        "stack": {"type": "Stack", "props": {"direction": "vertical"}, "children": []},
    }
    children = elements["stack"]["children"]

    count = max(len(actions), len(results))
    for i in range(count):
        key = f"r{i}"
        action = actions[i] if i < len(actions) else {}
        result_text = results[i] if i < len(results) else ""
        action_name = action.get("name", "")
        is_error = "failed" in result_text.lower() or "error" in result_text.lower() if result_text else False

        elements[key] = {
            "type": "ActionResult",
            "props": {
                "action": action_name.replace("browser_", "").replace("_", " ") if action_name else (result_text.split(":")[0] if result_text else "action"),
                "status": "error" if is_error else "success",
                "detail": result_text or None,
            },
        }
        children.append(key)

    if not children:
        return None

    return {"root": "stack", "elements": elements}


_BROWSER_AGENT_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "browser_fill",
            "description": "Type text into an input element and optionally press Enter to submit.",
            "parameters": {
                "type": "object",
                "properties": {
                    "ref": {"type": "string", "description": "Element ref (e.g. 'e27')"},
                    "value": {"type": "string", "description": "Text to type"},
                    "submit": {"type": "boolean", "description": "Press Enter after (default: true)"},
                },
                "required": ["ref", "value"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "browser_click",
            "description": "Click an element by ref.",
            "parameters": {
                "type": "object",
                "properties": {
                    "ref": {"type": "string", "description": "Element ref (e.g. 'e27')"},
                },
                "required": ["ref"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "browser_navigate",
            "description": "Navigate the browser to a different URL. ONLY use when the user EXPLICITLY says 'go to', 'open', or 'navigate to' a specific URL. Do NOT use this to leave the current site.",
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "URL to navigate to"},
                },
                "required": ["url"],
            },
        },
    },
]

_BROWSER_AGENT_SYSTEM_PROMPT = (
    "You are a browser automation agent. You control a web browser that is viewing a "
    "specific web application. Your job is to interact with THE CURRENT SITE — filling "
    "inputs, clicking buttons/links, and navigating within the site.\n\n"
    "CRITICAL: Stay within the current site. The user's instructions are in the CONTEXT "
    "of the loaded website. For example, if the site is an SEO tool at localhost:3000 "
    "and the user says 'analyze cnn.com', they want you to type 'cnn.com' into the "
    "tool's input field — NOT navigate the browser away to cnn.com.\n\n"
    "DECISION LOGIC:\n"
    "1. ALWAYS prefer interacting with the current page's elements (fill, click).\n"
    "2. When the user mentions a URL/domain, look for an input field to type it into.\n"
    "3. ONLY use browser_navigate when the user EXPLICITLY says 'go to', 'open', or "
    "'navigate to' a URL. Never navigate away from the current site on your own.\n"
    "4. If there are no interactive elements on the page, tell the user the page appears "
    "empty and ask them to wait for it to load or refresh.\n\n"
    "Examples:\n"
    "- SEO tool loaded + 'analyze cnn.com' → find the URL/search input, fill 'cnn.com', click analyze\n"
    "- Dashboard loaded + 'show critical issues' → click the Critical filter/link\n"
    "- Any site + 'search for cats' → fill 'cats' into the search box and submit\n"
    "- User says 'go to https://example.com' → browser_navigate (explicit request)\n"
    "- Page has no elements + 'analyze cnn.com' → respond that the page seems empty, suggest refreshing\n\n"
    "Rules:\n"
    "- ALWAYS call tools to take action. Never just describe what you would do — DO it.\n"
    "- NEVER use browser_navigate unless the user explicitly asks to go to a different site.\n"
    "- Use browser_fill to type into inputs. Set submit=false when you plan to click a button after.\n"
    "- Use browser_click to click buttons and links.\n"
    "- Do NOT call browser_click on a submit button if you used browser_fill with submit=true.\n"
    "- For multi-field forms: browser_fill(submit=false) for each field, then browser_click on submit.\n"
    "- Refs are strings like 'e0', 'e1' from the element list.\n"
)


async def _browser_agent_llm(instruction: str, elements: str, page_info: str) -> dict:
    """Shared LLM call for browser agent — returns {response, actions, model}."""
    import asyncio
    import json as _json

    messages = [
        {"role": "system", "content": _BROWSER_AGENT_SYSTEM_PROMPT},
        {"role": "user", "content": f"{page_info}\n\nInteractive elements:\n{elements}\n\nInstruction: {instruction}"},
    ]

    try:
        from .intent import load_nanobot_config
        from .vault import get_secret
        import os

        cfg = load_nanobot_config()
        model = cfg.get("model_fast", "anthropic/claude-3.5-haiku")

        if cfg.get("llm_provider") == "ollama":
            from openai import OpenAI
            client = OpenAI(api_key="ollama", base_url="http://localhost:11434/v1")
            model = cfg.get("ollama_model", "qwen3.5")
        else:
            from openai import OpenAI
            api_key = (
                get_secret("OPENROUTER_API_KEY")
                or get_secret("OPENAI_API_KEY")
                or os.getenv("OPENROUTER_API_KEY")
                or os.getenv("OPENAI_API_KEY")
            )
            if not api_key:
                return {"response": "No API key configured", "actions": []}
            client = OpenAI(api_key=api_key, base_url="https://openrouter.ai/api/v1")

        def _call():
            return client.chat.completions.create(
                model=model,
                messages=messages,
                tools=_BROWSER_AGENT_TOOLS,
                max_tokens=400,
            )

        response = await asyncio.to_thread(_call)
        choice = response.choices[0]
        msg = choice.message

        actions = []
        if msg.tool_calls:
            for tc in msg.tool_calls:
                try:
                    params = _json.loads(tc.function.arguments) if tc.function.arguments else {}
                except (ValueError, TypeError):
                    params = {}
                actions.append({"name": tc.function.name, "params": params})

        return {
            "response": msg.content or "",
            "actions": actions,
            "model": model,
        }
    except Exception as e:
        logger.exception("Browser agent LLM error")
        return {"response": f"Error: {e}", "actions": []}


@app.post("/pinchtab/agent")
async def pinchtab_agent(request: Request):
    """Lightweight browser agent — translates user instruction to PinchTab actions.

    Bypasses the full orchestrator for speed. Takes page context + instruction,
    returns tool calls (browser_fill, browser_click, browser_navigate).
    """
    body = await request.json()
    instruction = body.get("instruction", "")
    elements = body.get("elements", "")
    page_info = body.get("page_info", "")

    if not instruction:
        return {"response": "No instruction provided.", "actions": []}

    return await _browser_agent_llm(instruction, elements, page_info)


@app.post("/browser/sessions/{session_id}/agent")
async def browser_session_agent(session_id: str, request: Request):
    """CDP-based browser agent — executes actions in the browser session.

    Self-contained: gets a11y tree via CDP, asks LLM for actions, executes them
    directly on the same browser the user sees in the iframe.
    """
    from .browser import get_browser_manager

    body = await request.json()
    instruction = body.get("instruction", "")
    if not instruction:
        return {"response": "No instruction provided.", "actions_taken": [], "results": []}

    bm = get_browser_manager()
    conn = await bm._ensure_connection(session_id)
    if not conn:
        return {"response": "Browser session not connected.", "actions_taken": [], "results": []}

    # 1. Get interactive elements + page info via CDP
    # NOTE: Do NOT call get_page_info() — it triggers capture_all() which
    # calls Page.stopScreencast and causes visible iframe flicker.
    # Instead, read URL/title directly via lightweight Runtime.evaluate.
    try:
        # Wait for page to be ready (document.readyState === 'complete')
        sid = conn._session_id
        for _ in range(10):
            rs = await conn._cdp("Runtime.evaluate", {
                "expression": "document.readyState",
            }, sid)
            if rs.get("result", {}).get("value") == "complete":
                break
            await asyncio.sleep(0.3)

        elements = await conn.get_interactive_elements()

        # If the a11y tree is empty (page still rendering), wait and retry once
        if not elements:
            await asyncio.sleep(1.0)
            elements = await conn.get_interactive_elements()

        url_r = await conn._cdp("Runtime.evaluate", {"expression": "document.location.href"}, sid)
        title_r = await conn._cdp("Runtime.evaluate", {"expression": "document.title"}, sid)
        page_info_dict = {
            "url": url_r.get("result", {}).get("value", ""),
            "title": title_r.get("result", {}).get("value", ""),
        }
    except Exception as e:
        return {"response": f"Failed to read page: {e}", "actions_taken": [], "results": []}

    url = page_info_dict.get("url", "")
    # Normalize Docker internal URLs back to localhost for display (legacy compat)
    if "host.docker.internal" in url:
        url = url.replace("host.docker.internal", "localhost")
    title = page_info_dict.get("title", "")
    page_info = f"Page: {title} ({url})" if title else f"Page: {url}"

    element_list = "\n".join(
        f"  {el['ref']} [{el['role']}] \"{el.get('name', '')}\""
        + (f" value=\"{el['value']}\"" if el.get("value") else "")
        for el in elements
    )

    # 2. Ask LLM for actions
    llm_result = await _browser_agent_llm(instruction, element_list, page_info)
    actions = llm_result.get("actions", [])
    response_text = llm_result.get("response", "")

    # 3. Execute actions via CDP (reliable, framework-aware)
    results: list[str] = []
    actions_taken: list[dict] = []

    async def _exec_action(action: dict, retry: bool = True) -> None:
        """Execute a single action, retrying once on stale refs."""
        name = action.get("name", "")
        params = action.get("params", {})
        if name == "browser_click":
            r = await conn.click_element(params.get("ref", ""))
            if r.get("error") and "Unknown ref" in r["error"] and retry:
                await asyncio.sleep(0.3)
                await conn.get_interactive_elements()
                return await _exec_action(action, retry=False)
            if r.get("error"):
                results.append(f"Failed click {params.get('ref')}: {r['error']}")
            else:
                results.append(f"Clicked {params.get('ref')}")
                actions_taken.append(action)
        elif name == "browser_fill":
            submit = params.get("submit", True)
            r = await conn.fill_element(params.get("ref", ""), params.get("value", ""), submit=submit)
            if r.get("error") and "Unknown ref" in r["error"] and retry:
                await asyncio.sleep(0.3)
                await conn.get_interactive_elements()
                return await _exec_action(action, retry=False)
            if r.get("error"):
                results.append(f"Failed fill {params.get('ref')}: {r['error']}")
            else:
                results.append(f"Typed \"{params.get('value')}\" into {params.get('ref')}")
                actions_taken.append(action)
        elif name == "browser_navigate":
            nav_url = params.get("url", "")
            if nav_url and not nav_url.startswith(("http://", "https://", "about:", "data:")):
                nav_url = "https://" + nav_url
            r = await conn.navigate(bm._rewrite_url(nav_url))
            if r.get("error"):
                results.append(f"Failed to navigate to {nav_url}: {r['error']}")
            else:
                results.append(f"Navigated to {nav_url}")
                actions_taken.append(action)

    for action in actions:
        try:
            await _exec_action(action)
            # Small delay between actions to let the page settle
            await asyncio.sleep(0.15)
        except Exception as e:
            results.append(f"Error executing {action.get('name', '')}: {e}")

    # NOTE: The viewer runs its own screencast on a separate page-level WebSocket.
    # Restarting screencast on the server's browser-level session does not affect
    # the viewer.  The viewer has a client-side watchdog (2s idle → stop/start
    # cycle) that handles recovery from stalled frame delivery.

    # Build json-render spec from action results
    spec = _build_action_result_spec(actions_taken, results)

    return {
        "response": response_text or ("; ".join(results) if results else "No actions taken."),
        "actions_taken": actions_taken,
        "results": results,
        "model": llm_result.get("model", ""),
        "spec": spec,
    }


@app.post("/browser/sessions/{session_id}/agent/loop")
async def browser_session_agent_loop(session_id: str, request: Request):
    """Multi-step observe->act browser agent loop.

    Repeatedly observes the page and asks the LLM for actions until
    the task is complete or max_steps is reached.

    Returns intermediate steps for transparency.
    """
    from .browser import get_browser_manager
    from .browser_use import get_or_create_session

    body = await request.json()
    instruction = body.get("instruction", "")
    max_steps = min(body.get("max_steps", 10), 20)

    if not instruction:
        return {"response": "No instruction provided.", "steps": [], "done": False}

    bm = get_browser_manager()
    conn = await bm._ensure_connection(session_id)
    if not conn:
        return {"response": "Browser session not connected.", "steps": [], "done": False}

    bus = await get_or_create_session(session_id, conn.container_port, live_conn=conn)

    steps: list[dict] = []
    all_results: list[str] = []
    all_actions: list[dict] = []

    for step_num in range(max_steps):
        # 1. Observe
        state = await bus.observe()
        if state.get("error"):
            steps.append({"step": step_num + 1, "type": "error", "detail": state["error"]})
            break

        url = state.get("url", "")
        title = state.get("title", "")
        elements = state.get("elements", [])

        page_info = f"Page: {title} ({url})" if title else f"Page: {url}"
        element_list = "\n".join(
            f"  {el['ref']} [{el['role']}] \"{el.get('name', '')}\""
            + (f" value=\"{el['value']}\"" if el.get("value") else "")
            for el in elements
        )

        # Include history of what we've done so far
        history_context = ""
        if all_results:
            history_context = "\n\nActions taken so far:\n" + "\n".join(f"- {r}" for r in all_results)

        # 2. Ask LLM for next action(s)
        llm_result = await _browser_agent_llm(
            instruction + history_context,
            element_list,
            page_info,
        )
        actions = llm_result.get("actions", [])
        response_text = llm_result.get("response", "")

        step_data = {
            "step": step_num + 1,
            "type": "act",
            "page": {"url": url, "title": title},
            "actions": actions,
            "response": response_text,
            "results": [],
        }

        # 3. Check if LLM says we're done (no actions returned)
        if not actions:
            step_data["type"] = "done"
            steps.append(step_data)
            return {
                "response": response_text or "Task completed.",
                "steps": steps,
                "actions_taken": all_actions,
                "results": all_results,
                "done": True,
                "model": llm_result.get("model", ""),
                "spec": _build_action_result_spec(all_actions, all_results),
            }

        # 4. Execute actions
        for action in actions:
            action_name = action.get("name", "")
            params = action.get("params", {})
            try:
                if action_name == "browser_click":
                    r = await bus.act("click", ref=params.get("ref", ""))
                elif action_name in ("browser_fill", "browser_type"):
                    r = await bus.act("type", ref=params.get("ref", ""), value=params.get("value", ""), submit=params.get("submit", True))
                elif action_name == "browser_navigate":
                    nav_url = params.get("url", "")
                    if nav_url and not nav_url.startswith(("http://", "https://", "about:", "data:")):
                        nav_url = "https://" + nav_url
                    r = await bus.act("navigate", url=bm._rewrite_url(nav_url))
                else:
                    r = {"error": f"Unknown action: {action_name}"}

                if r.get("error"):
                    result_text = f"Failed {action_name}: {r['error']}"
                else:
                    result_text = f"{action_name}: OK"
                    all_actions.append(action)
            except Exception as e:
                result_text = f"Error {action_name}: {e}"

            all_results.append(result_text)
            step_data["results"].append(result_text)

        steps.append(step_data)

        # Brief pause between steps
        await asyncio.sleep(0.3)

    # Max steps reached
    return {
        "response": f"Reached max steps ({max_steps}). " + ("; ".join(all_results[-3:]) if all_results else ""),
        "steps": steps,
        "actions_taken": all_actions,
        "results": all_results,
        "done": False,
        "spec": _build_action_result_spec(all_actions, all_results),
    }


@app.post("/chat/message")
async def chat_with_screen(
    message: str,
    session_id: str | None = None,
    include_screenshot: bool = False,
    project: str | None = None,
    task_id: str | None = None,
    mode: str = "dashboard",  # "dashboard" or "preview"
    execute_actions: bool = True,  # Whether to execute suggested actions
):
    """Context-aware chat with AI that can execute actions.
    
    Dashboard mode: Focus on RDC operations (tasks, agents, processes)
    Preview mode: Focus on UI/visual feedback with auto-screenshots
    """
    import base64
    import os
    import json
    from pathlib import Path
    
    try:
        from openai import OpenAI
    except ImportError:
        raise HTTPException(status_code=500, detail="OpenAI not installed")
    
    # Get API key from vault first, then environment
    from .vault import get_secret
    
    api_key = (
        get_secret("OPENROUTER_API_KEY") or 
        get_secret("OPENAI_API_KEY") or
        os.getenv("OPENROUTER_API_KEY") or 
        os.getenv("OPENAI_API_KEY")
    )
    if not api_key:
        raise HTTPException(status_code=500, detail="OPENROUTER_API_KEY or OPENAI_API_KEY not set. Use 'rdc config set-secret OPENROUTER_API_KEY <key>'")
    
    # Determine if using OpenRouter based on which key was found
    use_openrouter = bool(get_secret("OPENROUTER_API_KEY") or os.getenv("OPENROUTER_API_KEY"))
    
    if use_openrouter:
        client = OpenAI(
            api_key=api_key,
            base_url="https://openrouter.ai/api/v1"
        )
    else:
        client = OpenAI(api_key=api_key)
    
    # Build context based on mode
    context_parts = []
    rdc_state = {}
    
    # Gather RDC state for dashboard mode
    if mode == "dashboard":
        try:
            from .db.repositories import get_task_repo, get_project_repo
            
            # Get tasks summary
            task_repo = get_task_repo()
            all_tasks = task_repo.list()
            pending_tasks = [t for t in all_tasks if t.get("status") == "pending"]
            in_progress = [t for t in all_tasks if t.get("status") == "in_progress"]
            
            rdc_state["total_tasks"] = len(all_tasks)
            rdc_state["pending_tasks"] = len(pending_tasks)
            rdc_state["in_progress_tasks"] = len(in_progress)
            
            if pending_tasks:
                rdc_state["pending_task_titles"] = [t.get("title", "Untitled")[:50] for t in pending_tasks[:5]]
            if in_progress:
                rdc_state["in_progress_titles"] = [t.get("title", "Untitled")[:50] for t in in_progress[:3]]
            
            # Get projects
            project_repo = get_project_repo()
            projects = project_repo.list()
            rdc_state["projects"] = [p.get("name") for p in projects[:10]]
            
        except Exception as e:
            rdc_state["error"] = str(e)
    
    if project:
        context_parts.append(f"Selected project: {project}")
        try:
            from .db.repositories import get_project_repo
            project_repo = get_project_repo()
            proj = project_repo.get(project)
            if proj and proj.get("path"):
                context_parts.append(f"Project path: {proj['path']}")
        except Exception:
            pass
    
    if task_id:
        context_parts.append(f"Active task ID: {task_id}")
        try:
            from .db.repositories import get_task_repo
            task_repo = get_task_repo()
            task = task_repo.get(task_id)
            if task:
                context_parts.append(f"Task: {task.get('title', 'Unknown')}")
                context_parts.append(f"Task status: {task.get('status', 'Unknown')}")
                if task.get('description'):
                    context_parts.append(f"Task description: {task['description'][:300]}")
        except Exception:
            pass
    
    context_str = "\n".join(context_parts) if context_parts else ""
    
    # Build system prompt based on mode
    if mode == "preview":
        system_prompt = f"""You are an AI assistant viewing a live preview of a web application.

{context_str}

You can see screenshots of the application. Help the user with:
- Identifying UI/UX issues
- Spotting errors or broken layouts
- Suggesting improvements
- Debugging visible problems

If you need to see the current screen to answer, say "Let me take a look at the screen" and a screenshot will be captured.

Be concise and reference visual elements by position (top-left, center, etc.)."""
    else:
        # Dashboard mode - focus on RDC operations
        rdc_summary = json.dumps(rdc_state, indent=2) if rdc_state else "No data available"
        
        # Get available processes
        process_list = []
        try:
            from .processes import get_process_manager
            pm = get_process_manager()
            
            # Get all processes from all projects
            for pid, proc in pm._processes.items():
                # ProcessState is a Pydantic model, access as attributes
                status = proc.status.value if hasattr(proc.status, 'value') else str(proc.status)
                name = proc.name
                port = proc.port
                port_str = f" (port {port})" if port else ""
                process_list.append(f"- {pid}: {status}{port_str}")
        except Exception as e:
            process_list.append(f"Error loading processes: {str(e)}")
        
        process_info = "\n".join(process_list) if process_list else "No processes configured. Use Sync in Processes tab first."
        
        system_prompt = f"""You are an AI assistant for RDC (Remote Dev Ctrl) Command Center. You can execute actions directly.

Current RDC State:
{rdc_summary}

Available Processes:
{process_info}

{context_str}

You help the user manage their development workflow by EXECUTING actions, not just suggesting them.

When the user wants to do something, include an ACTION block in your response. The backend will execute these:

[ACTION:start_action:action_id]
[ACTION:stop_action:action_id]
[ACTION:create_task:title|description] or [ACTION:create_task:project:title|description]
[ACTION:start_preview:action_id]

For UI-only actions (switching views, navigation), use UI_ACTION which the frontend handles:

[UI_ACTION:show_tab:processes]
[UI_ACTION:show_tab:tasks]
[UI_ACTION:show_tab:workers]
[UI_ACTION:show_tab:system]
[UI_ACTION:select_project:project_name]
[UI_ACTION:open_task_modal]

Examples:
- "Start the frontend" -> [ACTION:start_action:web-app-frontend] I'm starting the frontend now.
- "Show me the actions" -> [UI_ACTION:show_tab:processes] Here are your actions.
- "Switch to demo-project project" -> [UI_ACTION:select_project:demo-project] Switched to demo-project.
- "Create a task to fix login" -> [ACTION:create_task:Fix login bug|Investigate and fix the login issue] Created a task for the login fix.
- "Add a task for demo-project to add dark mode" -> [ACTION:create_task:demo-project:Add dark mode|Implement dark mode toggle in settings] Created the task.
- "I want to add a new task" -> [UI_ACTION:open_task_modal] I've opened the task form for you.

IMPORTANT: Use the exact process IDs from the list above. Be concise. Execute first, then briefly confirm."""
    
    messages = [{"role": "system", "content": system_prompt}]
    
    # Build user message content
    content = []
    
    # Auto-capture screenshot in preview mode if message suggests visual context needed
    auto_capture = False
    if mode == "preview" and session_id:
        visual_keywords = ["see", "look", "show", "screen", "page", "button", "layout", "ui", "display", "error", "broken", "wrong", "issue"]
        if any(kw in message.lower() for kw in visual_keywords):
            auto_capture = True
    
    # Add screenshot if requested or auto-captured
    if (include_screenshot or auto_capture) and session_id:
        from .vnc import get_vnc_manager
        vnc_manager = get_vnc_manager()
        screenshot = vnc_manager.capture_screenshot(session_id)
        
        if screenshot:
            b64_image = base64.b64encode(screenshot).decode('utf-8')
            content.append({
                "type": "image_url",
                "image_url": {"url": f"data:image/png;base64,{b64_image}"}
            })
    
    content.append({"type": "text", "text": message})
    
    messages.append({"role": "user", "content": content})
    
    try:
        # Use a vision-capable model
        model = "anthropic/claude-3.5-sonnet" if use_openrouter else "gpt-4o-mini"
        
        response = client.chat.completions.create(
            model=model,
            messages=messages,
            max_tokens=500,
        )
        
        ai_response = response.choices[0].message.content
        
        # Parse and execute actions from the response
        actions_executed = []
        if execute_actions:
            import re
            action_pattern = r'\[ACTION:(\w+):([^\]]+)\]'
            actions = re.findall(action_pattern, ai_response)
            
            for action_type, action_params in actions:
                action_result = await _execute_chat_action(action_type, action_params)
                if action_result:
                    actions_executed.append(action_result)
            
            # Remove action tags from displayed response
            clean_response = re.sub(action_pattern, '', ai_response).strip()
        else:
            clean_response = ai_response
        
        return {
            "response": clean_response,
            "actions": actions_executed,
            "usage": {
                "prompt_tokens": response.usage.prompt_tokens,
                "completion_tokens": response.usage.completion_tokens,
            }
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/tts/speak")
async def text_to_speech(request: Request):
    """Convert text to speech using configured TTS provider with fallback."""
    from fastapi.responses import Response
    from .tts import get_tts_service
    
    data = await request.json()
    text = data.get("text", "")
    voice = data.get("voice")  # Optional, uses config default
    provider = data.get("provider")  # Optional, uses config default
    
    if not text:
        raise HTTPException(status_code=400, detail="No text provided")
    
    tts = get_tts_service()
    
    try:
        audio = await tts.speak(text, voice=voice, provider=provider)
        return Response(
            content=audio,
            media_type="audio/mpeg",
            headers={"Content-Disposition": "inline; filename=speech.mp3"}
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/tts/config")
async def get_tts_config():
    """Get current TTS configuration."""
    from .tts import get_tts_service, ELEVENLABS_VOICES, DEEPGRAM_VOICES
    
    tts = get_tts_service()
    config = tts.get_config()
    
    return {
        "config": {
            "provider": config.provider.value,
            "voice": config.voice,
            "fallback_provider": config.fallback_provider.value,
            "fallback_voice": config.fallback_voice,
            "elevenlabs_model": config.elevenlabs_model,
            "elevenlabs_stability": config.elevenlabs_stability,
            "elevenlabs_similarity": config.elevenlabs_similarity,
        },
        "available_voices": {
            "elevenlabs": list(ELEVENLABS_VOICES.keys()),
            "deepgram": list(DEEPGRAM_VOICES.keys()),
            "openai": ["alloy", "echo", "fable", "onyx", "nova", "shimmer"],
        }
    }


@app.post("/tts/config")
async def set_tts_config(request: Request):
    """Update TTS configuration."""
    from .tts import get_tts_service
    
    data = await request.json()
    tts = get_tts_service()
    
    config = tts.set_config(**data)
    
    return {
        "success": True,
        "config": {
            "provider": config.provider.value,
            "voice": config.voice,
            "fallback_provider": config.fallback_provider.value,
            "fallback_voice": config.fallback_voice,
        }
    }


def _resolve_stt_providers() -> list[tuple[str, dict[str, str]]]:
    """Return ordered list of configured STT backends: (provider_name, settings)."""
    cfg = Config.load()
    vcfg = cfg.channels.voice
    mode = (os.environ.get("RDC_STT_PROVIDER") or vcfg.stt_provider or "auto").strip().lower()
    local_url = os.environ.get("RDC_LOCAL_STT_URL") or vcfg.local_stt_url
    local_model = os.environ.get("RDC_LOCAL_STT_MODEL") or vcfg.local_stt_model or "whisper-large-v3-turbo"
    deepgram_key = get_secret("DEEPGRAM_API_KEY") or os.environ.get("DEEPGRAM_API_KEY")
    openai_key = get_secret("OPENAI_API_KEY") or os.environ.get("OPENAI_API_KEY")

    candidates: list[tuple[str, dict[str, str]]] = []
    if mode in ("auto", "local") and local_url:
        candidates.append(("local", {"url": local_url, "model": local_model}))
    if mode in ("auto", "deepgram") and deepgram_key:
        candidates.append(("deepgram", {"api_key": deepgram_key}))
    if mode in ("auto", "openai") and openai_key:
        candidates.append(("openai", {"api_key": openai_key}))
    return candidates


def _audio_ext_for_content_type(content_type: str) -> str:
    ct = content_type.lower().split(";")[0].strip()
    if "mp4" in ct or "m4a" in ct or "aac" in ct:
        return "m4a"
    if "ogg" in ct:
        return "ogg"
    if "wav" in ct:
        return "wav"
    if "mpeg" in ct or "mp3" in ct:
        return "mp3"
    return "webm"


@app.get("/stt/status")
async def stt_status():
    """Report available STT providers for Push-to-Talk."""
    providers = _resolve_stt_providers()
    return {
        "available": len(providers) > 0,
        "provider": providers[0][0] if providers else None,
        "providers": [name for name, _ in providers],
    }


@app.post("/stt/transcribe")
async def speech_to_text(request: Request):
    """Transcribe an audio clip via local Whisper, Deepgram, or OpenAI Whisper."""
    import httpx

    content_type = request.headers.get("content-type", "audio/webm")
    audio_data = await request.body()
    if not audio_data:
        raise HTTPException(status_code=400, detail="No audio data provided")
    if len(audio_data) > 25 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="Audio clip too large (max 25MB)")

    providers = _resolve_stt_providers()
    if not providers:
        raise HTTPException(
            status_code=503,
            detail="No STT provider configured. Set DEEPGRAM_API_KEY, OPENAI_API_KEY, or RDC_LOCAL_STT_URL.",
        )

    ext = _audio_ext_for_content_type(content_type)
    mime = content_type.split(";")[0].strip() or f"audio/{ext}"
    started = time.monotonic()
    last_error = "Transcription failed"

    async with httpx.AsyncClient(timeout=30.0) as client:
        for name, opts in providers:
            try:
                if name == "local":
                    resp = await client.post(
                        opts["url"],
                        data={"model": opts["model"], "language": "en"},
                        files={"file": (f"clip.{ext}", audio_data, mime)},
                    )
                    if resp.status_code == 200:
                        payload = resp.json()
                        transcript = (payload.get("text") or payload.get("transcript") or "").strip()
                        return {
                            "transcript": transcript,
                            "confidence": float(payload.get("confidence", 1.0)),
                            "provider": "local",
                            "ms": int((time.monotonic() - started) * 1000),
                        }
                    last_error = f"Local STT error ({resp.status_code}): {resp.text[:200]}"
                elif name == "deepgram":
                    resp = await client.post(
                        "https://api.deepgram.com/v1/listen",
                        params={
                            "model": "nova-2",
                            "smart_format": "true",
                            "punctuate": "true",
                            "language": "en",
                        },
                        headers={
                            "Authorization": f"Token {opts['api_key']}",
                            "Content-Type": mime,
                        },
                        content=audio_data,
                    )
                    if resp.status_code == 200:
                        result = resp.json()
                        try:
                            alt = result["results"]["channels"][0]["alternatives"][0]
                            transcript = (alt.get("transcript") or "").strip()
                            confidence = float(alt.get("confidence", 0.0))
                        except (KeyError, IndexError):
                            transcript = ""
                            confidence = 0.0
                        return {
                            "transcript": transcript,
                            "confidence": confidence,
                            "provider": "deepgram",
                            "ms": int((time.monotonic() - started) * 1000),
                        }
                    last_error = f"Deepgram error ({resp.status_code}): {resp.text[:200]}"
                elif name == "openai":
                    resp = await client.post(
                        "https://api.openai.com/v1/audio/transcriptions",
                        headers={"Authorization": f"Bearer {opts['api_key']}"},
                        data={"model": "gpt-4o-mini-transcribe", "language": "en"},
                        files={"file": (f"clip.{ext}", audio_data, mime)},
                    )
                    if resp.status_code == 200:
                        payload = resp.json()
                        transcript = (payload.get("text") or "").strip()
                        return {
                            "transcript": transcript,
                            "confidence": 1.0,
                            "provider": "openai",
                            "ms": int((time.monotonic() - started) * 1000),
                        }
                    last_error = f"OpenAI STT error ({resp.status_code}): {resp.text[:200]}"
            except Exception as exc:
                last_error = f"{name} STT error: {exc}"
                logger.warning("STT provider %s failed: %s", name, exc)

    raise HTTPException(status_code=502, detail=last_error)


@app.websocket("/stt/stream")
async def stt_stream(websocket: WebSocket):
    """Stream audio to Deepgram and return real-time transcripts."""
    import websockets

    if not await authenticate_websocket(websocket, Permission.SYSTEM_CONTROL):
        return
    
    await websocket.accept()
    
    api_key = get_secret("DEEPGRAM_API_KEY")
    if not api_key:
        await websocket.send_json({"error": "DEEPGRAM_API_KEY not configured"})
        await websocket.close()
        return
    
    deepgram_ws = None
    
    try:
        # Connect to Deepgram streaming API
        deepgram_url = (
            "wss://api.deepgram.com/v1/listen?"
            "model=nova-2&"
            "punctuate=true&"
            "smart_format=true&"
            "language=en&"
            "encoding=linear16&"
            "sample_rate=16000"
        )
        
        deepgram_ws = await websockets.connect(
            deepgram_url,
            additional_headers={"Authorization": f"Token {api_key}"},
        )
        
        logging.info("Connected to Deepgram streaming API")
        await websocket.send_json({"status": "connected"})
        
        async def receive_from_deepgram():
            """Receive transcripts from Deepgram and forward to client."""
            try:
                async for message in deepgram_ws:
                    data = json.loads(message)
                    
                    # Extract transcript from Deepgram response
                    if "channel" in data:
                        alt = data.get("channel", {}).get("alternatives", [{}])[0]
                        transcript = alt.get("transcript", "")
                        is_final = data.get("is_final", False)
                        confidence = alt.get("confidence", 0)
                        
                        if transcript:
                            await websocket.send_json({
                                "transcript": transcript,
                                "is_final": is_final,
                                "confidence": confidence,
                            })
            except websockets.exceptions.ConnectionClosed:
                logging.info("Deepgram connection closed")
            except Exception as e:
                logging.error(f"Deepgram receive error: {e}")
        
        async def receive_from_client():
            """Receive audio from client and forward to Deepgram."""
            try:
                while True:
                    data = await websocket.receive()
                    
                    if "bytes" in data:
                        # Forward audio bytes to Deepgram
                        await deepgram_ws.send(data["bytes"])
                    elif "text" in data:
                        msg = json.loads(data["text"])
                        if msg.get("type") == "stop":
                            # Send close message to Deepgram
                            await deepgram_ws.send(json.dumps({"type": "CloseStream"}))
                            break
            except WebSocketDisconnect:
                logging.info("Client disconnected from STT stream")
            except Exception as e:
                logging.error(f"Client receive error: {e}")
        
        # Run both tasks concurrently
        await asyncio.gather(
            receive_from_deepgram(),
            receive_from_client(),
        )
        
    except Exception as e:
        logging.error(f"STT stream error: {e}")
        try:
            await websocket.send_json({"error": str(e)})
        except Exception:
            pass
    finally:
        if deepgram_ws:
            await deepgram_ws.close()
        try:
            await websocket.close()
        except Exception:
            pass


@app.get("/admin/settings")
async def get_all_settings():
    """Get all admin settings."""
    from .tts import get_tts_service
    from .vault import list_secrets
    
    tts = get_tts_service()
    settings = tts.get_all_settings()
    
    # Get configured secrets (just names, not values)
    try:
        secrets = list_secrets()
    except Exception:
        secrets = []
    
    return {
        "settings": settings,
        "secrets": secrets,
    }


@app.post("/admin/settings")
async def set_admin_setting(request: Request):
    """Set an admin setting."""
    from .tts import get_tts_service
    
    data = await request.json()
    key = data.get("key")
    value = data.get("value")
    
    if not key:
        raise HTTPException(status_code=400, detail="key required")
    
    tts = get_tts_service()
    tts.set_setting(key, str(value))
    
    return {"success": True, "key": key}


async def _execute_chat_action(action_type: str, params: str) -> dict | None:
    """Execute an action from the chat AI."""
    try:
        if action_type == "start_action":
            from .processes import get_process_manager
            pm = get_process_manager()
            result = pm.start(params.strip())
            return {"action": "start_action", "process_id": params, "success": result.get("success", False)}

        elif action_type == "stop_action":
            from .processes import get_process_manager
            pm = get_process_manager()
            result = pm.stop(params.strip())
            return {"action": "stop_action", "process_id": params, "success": result.get("success", False)}
        
        elif action_type == "show_tab":
            # This is handled by the frontend
            return {"action": "show_tab", "tab": params.strip()}
        
        elif action_type == "create_task":
            # Format: title|description or project:title|description
            parts = params.split("|", 1)
            title_part = parts[0].strip()
            description = parts[1].strip() if len(parts) > 1 else ""
            
            # Check if project is specified (project:title format)
            if ":" in title_part:
                project, title = title_part.split(":", 1)
                project = project.strip()
                title = title.strip()
            else:
                project = None
                title = title_part
            
            from .db.repositories import get_task_repo, resolve_project_id as _resolve_pid
            task_repo = get_task_repo()
            _pid = _resolve_pid(project) if project else ""
            task_id = task_repo.create(
                project_id=_pid or "",
                description=description or title,
            )
            return {"action": "create_task", "task_id": task_id.id if hasattr(task_id, 'id') else task_id, "title": title, "project": project, "success": True}
        
        elif action_type == "start_preview":
            from .vnc import get_vnc_manager
            vnc = get_vnc_manager()
            session = vnc.create_session(params.strip(), f"http://localhost:4000")
            return {"action": "start_preview", "session_id": session.id, "success": session.status.value == "running"}
        
    except Exception as e:
        return {"action": action_type, "error": str(e), "success": False}
    
    return None


@app.api_route("/vnc/proxy/{session_id}/{path:path}", methods=["GET", "POST", "PUT", "DELETE", "OPTIONS", "HEAD"])
async def vnc_proxy(session_id: str, path: str, request: Request):
    """Reverse proxy to VNC session — retained for backward compat.

    For native VNC, prefer using /desktop/vnc-proxy WebSocket endpoint with noVNC.
    """
    from .vnc import get_vnc_manager

    vnc_manager = get_vnc_manager()
    session = vnc_manager.get_session(session_id)

    if not session:
        raise HTTPException(status_code=404, detail=f"Session not found: {session_id}")
    if session.status.value != "running":
        raise HTTPException(status_code=400, detail=f"Session not running: {session.status.value}")

    raise HTTPException(
        status_code=410,
        detail="Direct HTTP proxy removed. Use /desktop/vnc-proxy WebSocket endpoint with noVNC viewer.",
    )


@app.websocket("/vnc/ws/{session_id}")
async def vnc_websocket_proxy(websocket: WebSocket, session_id: str):
    """WebSocket proxy to native VNC server for noVNC client.

    Bridges WebSocket (from noVNC in the browser) to raw TCP (VNC server).
    noVNC requires the 'binary' subprotocol to be accepted.
    """
    from .vnc import get_vnc_manager
    import socket as _socket

    if not await authenticate_websocket(websocket, Permission.BROWSER_CONTROL):
        return

    vnc_manager = get_vnc_manager()
    session = vnc_manager.get_session(session_id)

    if not session or session.status.value != "running":
        await websocket.close(code=4004, reason="Session not found or not running")
        return

    # Accept with "binary" subprotocol if client requested it, plain accept otherwise
    requested = websocket.headers.get("sec-websocket-protocol", "")
    if "binary" in requested:
        await websocket.accept(subprotocol="binary")
    else:
        await websocket.accept()

    vnc_sock = None
    try:
        vnc_sock = _socket.create_connection(("localhost", session.vnc_port), timeout=5)
        vnc_sock.setblocking(False)
        loop = asyncio.get_running_loop()
        logger.info(f"VNC proxy: connected to localhost:{session.vnc_port} for session {session_id}")

        async def forward_vnc_to_ws():
            try:
                while True:
                    data = await loop.sock_recv(vnc_sock, 65536)
                    if not data:
                        logger.info("VNC proxy: VNC server closed connection")
                        break
                    await websocket.send_bytes(data)
            except asyncio.CancelledError:
                pass
            except Exception as e:
                logger.debug(f"VNC proxy vnc→ws ended: {e}")

        async def forward_ws_to_vnc():
            try:
                while True:
                    msg = await websocket.receive()
                    if msg.get("type") == "websocket.disconnect":
                        break
                    data = msg.get("bytes")
                    if data:
                        await loop.sock_sendall(vnc_sock, data)
                    # noVNC can also send text frames (rare) — forward as bytes
                    text = msg.get("text")
                    if text:
                        await loop.sock_sendall(vnc_sock, text.encode())
            except asyncio.CancelledError:
                pass
            except Exception as e:
                logger.debug(f"VNC proxy ws→vnc ended: {e}")

        await asyncio.gather(forward_vnc_to_ws(), forward_ws_to_vnc())

    except Exception as e:
        logger.error(f"VNC WebSocket proxy error: {e}")
    finally:
        if vnc_sock:
            try:
                vnc_sock.close()
            except Exception:
                pass
        try:
            await websocket.close()
        except Exception:
            pass


@app.get("/actions/{process_id}/vnc")
async def get_process_vnc(process_id: str):
    """Get VNC session for a specific process."""
    from .vnc import get_vnc_manager
    
    vnc_manager = get_vnc_manager()
    session = vnc_manager.get_by_process(process_id)
    
    if not session:
        return {"session": None}
    
    return {
        "session": {
            "id": session.id,
            "status": session.status.value,
            "vnc_port": session.vnc_port,
            "viewer_url": f"http://localhost:{session.vnc_port}",
            "error": session.error,
        }
    }


# =============================================================================
# Port Management
# =============================================================================

@app.get("/ports")
async def list_ports(project: str | None = None):
    """List port assignments unified with live project actions."""
    from .ports import get_port_manager, is_port_available
    from .processes import get_process_manager
    from .db.repositories import _resolve_project_names

    pm = get_port_manager()
    proc_mgr = process_manager or get_process_manager()
    rows_by_key: dict[tuple[str, str], dict] = {}

    # 1. Authoritative source: live registered actions that declare a port
    for proc in proc_mgr.list(project=project):
        if proc.port:
            key = (proc.project, proc.name)
            rows_by_key[key] = {
                "project": proc.project,
                "service": proc.name,
                "port": proc.port,
                "in_use": proc.status.value == "running" or not is_port_available(proc.port),
                "active": proc.status.value == "running",
                "process_id": proc.id,
            }

    # 2. Include any standalone port_assignments not yet backed by a registered action
    assignments = pm.list_assignments(project=project)
    project_ids = list({a["project_id"] for a in assignments if a.get("project_id")})
    name_map = _resolve_project_names(project_ids) if project_ids else {}
    for a in assignments:
        proj_name = name_map.get(a["project_id"], a["project_id"])
        key = (proj_name, a["service"])
        if key not in rows_by_key:
            rows_by_key[key] = {
                "project": proj_name,
                "service": a["service"],
                "port": a["port"],
                "in_use": a.get("in_use", False),
                "active": a.get("in_use", False),
                "process_id": None,
            }

    return sorted(rows_by_key.values(), key=lambda r: (r["project"], r["service"]))


class PortAssignRequest(BaseModel):
    project: str
    service: str
    port: int | None = None  # If None, auto-assign
    force_new: bool = False  # Force finding a new port (for conflict resolution)


@app.post("/ports/assign")
async def assign_port(req: PortAssignRequest):
    """Assign a port to a project service and sync its action."""
    from .ports import get_port_manager
    from .processes import get_process_manager

    pm = get_port_manager()
    proc_mgr = process_manager or get_process_manager()

    try:
        port = pm.assign_port(req.project, req.service, preferred=req.port, force_new=req.force_new)
        proc_mgr.update_port(req.project, req.service, port)
        try:
            get_state_machine()._broadcast_state_sync()
        except Exception:
            pass
        return {"success": True, "project": req.project, "service": req.service, "port": port}
    except RuntimeError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.post("/ports/set")
async def set_port(req: PortAssignRequest, force: bool = False):
    """Explicitly set a port for a service and immediately sync its action & UI state."""
    from .ports import get_port_manager
    from .processes import get_process_manager

    if not req.port:
        raise HTTPException(status_code=400, detail="Port is required")

    pm = get_port_manager()
    proc_mgr = process_manager or get_process_manager()

    if force:
        from .db.repositories import resolve_project_id
        project_id = resolve_project_id(req.project) or ""
        if project_id:
            pm._repo.upsert(project_id, req.service, req.port)
    else:
        success = pm.set_port(req.project, req.service, req.port)
        if not success:
            info = proc_mgr.get_port_process_info(req.port)
            if info:
                raise HTTPException(
                    status_code=400,
                    detail=f"Port {req.port} is in use by PID {info.get('pid')} ({info.get('command', 'unknown')}).",
                )
            raise HTTPException(status_code=400, detail=f"Port {req.port} is reserved or not available")

    updated_proc = proc_mgr.update_port(req.project, req.service, req.port)
    try:
        get_state_machine()._broadcast_state_sync()
    except Exception:
        pass

    return {
        "success": True,
        "project": req.project,
        "service": req.service,
        "port": req.port,
        "forced": force,
        "action_updated": updated_proc is not None,
        "needs_restart": bool(updated_proc and updated_proc.status.value == "running"),
    }


@app.delete("/ports/{project}/{service}")
async def release_port(project: str, service: str):
    """Release a port assignment and clear it on the matching action."""
    from .ports import get_port_manager
    from .processes import get_process_manager

    pm = get_port_manager()
    proc_mgr = process_manager or get_process_manager()
    pm.release_port(project, service)
    proc_mgr.update_port(project, service, None)
    try:
        get_state_machine()._broadcast_state_sync()
    except Exception:
        pass

    return {"success": True, "released": f"{project}:{service}"}


# =============================================================================
# Screenshots
# =============================================================================

import uuid

SCREENSHOTS_DIR = get_rdc_home() / "screenshots"
SCREENSHOTS_DIR.mkdir(parents=True, exist_ok=True)

# Simple in-memory storage (could be moved to DB later)
_screenshots: dict[str, dict] = {}

def _load_screenshots_from_disk():
    """Load existing screenshots from disk on startup."""
    import re
    for filepath in SCREENSHOTS_DIR.glob("*.png"):
        # Parse filename: project_id.png
        name = filepath.stem
        match = re.match(r"(.+)_([a-f0-9]+)$", name)
        if match:
            project = match.group(1)
            screenshot_id = match.group(2)
        else:
            project = "unknown"
            screenshot_id = name[:8]
        
        # Get file modification time as timestamp
        mtime = filepath.stat().st_mtime
        from datetime import datetime
        timestamp = datetime.fromtimestamp(mtime).isoformat()
        
        _screenshots[screenshot_id] = {
            "id": screenshot_id,
            "project": project,
            "filepath": str(filepath),
            "timestamp": timestamp,
        }

# Load on module import
_load_screenshots_from_disk()


@app.get("/screenshots")
async def list_screenshots(project: str | None = None):
    """List screenshots, optionally filtered by project."""
    screenshots = list(_screenshots.values())
    if project:
        screenshots = [s for s in screenshots if s.get("project") == project]
    # Sort by timestamp descending
    screenshots.sort(key=lambda s: s.get("timestamp", ""), reverse=True)
    return screenshots


@app.post("/screenshots")
async def capture_screenshot(
    project: Optional[str] = None,
    process_id: Optional[str] = None,
    full_page: bool = True,
):
    """Capture a screenshot from the active VNC session.
    
    Provide either project or process_id to find the VNC session.
    
    Args:
        project: Project name to find the VNC session for.
        process_id: Process ID to find the VNC session for.
        full_page: If true (default), capture the full scrollable page content
                   using headless Chrome. If false, capture only the visible viewport.
    """
    from .vnc import get_vnc_manager, VNCStatus
    
    if not project and not process_id:
        raise HTTPException(status_code=400, detail="Either project or process_id is required")
    
    vnc_mgr = get_vnc_manager()
    sessions = vnc_mgr.list_sessions()
    
    session = None

    # Match by process_id first (more specific)
    if process_id:
        for s in sessions:
            if s.status == VNCStatus.RUNNING:
                if s.process_id and (s.process_id == process_id or process_id in s.process_id):
                    session = s
                    break

    # Then try project match
    if not session and project:
        for s in sessions:
            if s.status == VNCStatus.RUNNING:
                if s.process_id and project in s.process_id:
                    session = s
                    break

    # Fallback: any running session
    if not session:
        for s in sessions:
            if s.status == VNCStatus.RUNNING:
                session = s
                break

    if not session:
        raise HTTPException(status_code=404, detail="No active VNC session. Start desktop sharing first.")

    # Derive project name if not provided
    if not project:
        project = (session.process_id or "unknown").split("-")[0]
    
    screenshot_id = str(uuid.uuid4())[:8]
    timestamp = datetime.now().isoformat()
    filename = f"{project}_{screenshot_id}.png"
    filepath = SCREENSHOTS_DIR / filename
    
    # Use VNC manager's capture method
    try:
        image_bytes = vnc_mgr.capture_screenshot(session.id, full_page=full_page)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Screenshot capture error: {e}")
    
    if not image_bytes:
        capture_type = "full page" if full_page else "viewport"
        raise HTTPException(
            status_code=500,
            detail=f"Failed to capture {capture_type} screenshot. Ensure screencapture (macOS) or scrot (Linux) is available."
        )
    
    filepath.write_bytes(image_bytes)
    
    capture_type = "full page" if full_page else "viewport"
    screenshot_data = {
        "id": screenshot_id,
        "project": project,
        "timestamp": timestamp,
        "filepath": str(filepath),
        "filename": filename,
        "session_id": session.id,
        "full_page": full_page,
        "description": f"Screenshot ({capture_type}) from {session.target_url or project}"
    }
    _screenshots[screenshot_id] = screenshot_data
    
    return screenshot_data


@app.get("/screenshots/{screenshot_id}/image")
async def get_screenshot_image(screenshot_id: str):
    """Get screenshot image file."""
    from fastapi.responses import FileResponse
    
    screenshot = _screenshots.get(screenshot_id)
    if not screenshot:
        raise HTTPException(status_code=404, detail="Screenshot not found")
    
    filepath = Path(screenshot["filepath"])
    if not filepath.exists():
        raise HTTPException(status_code=404, detail="Screenshot file not found")
    
    return FileResponse(filepath, media_type="image/png")


@app.delete("/screenshots/{screenshot_id}")
async def delete_screenshot(screenshot_id: str):
    """Delete a screenshot."""
    screenshot = _screenshots.get(screenshot_id)
    if not screenshot:
        raise HTTPException(status_code=404, detail="Screenshot not found")
    
    # Delete file
    filepath = Path(screenshot["filepath"])
    if filepath.exists():
        filepath.unlink()
    
    # Remove from storage
    del _screenshots[screenshot_id]
    
    return {"success": True}


@app.post("/screenshots/upload")
async def upload_screenshot(
    file: UploadFile = File(...),
    project: str = Form("upload"),
    description: str = Form(""),
):
    """Upload a screenshot or image file."""
    allowed = {"image/png", "image/jpeg", "image/gif", "image/webp"}
    if file.content_type not in allowed:
        raise HTTPException(status_code=400, detail=f"Unsupported file type: {file.content_type}")

    ext = Path(file.filename or "image.png").suffix or ".png"
    screenshot_id = str(uuid.uuid4())[:8]
    timestamp = datetime.now().isoformat()
    filename = f"{project}_{screenshot_id}{ext}"
    filepath = SCREENSHOTS_DIR / filename

    data = await file.read()
    filepath.write_bytes(data)

    screenshot_data = {
        "id": screenshot_id,
        "project": project,
        "timestamp": timestamp,
        "filepath": str(filepath),
        "filename": filename,
        "description": description or file.filename or "Uploaded image",
    }
    _screenshots[screenshot_id] = screenshot_data
    return screenshot_data


# =============================================================================
# Terminal Sessions (Interactive PTY)
# =============================================================================

@app.get("/terminals")
async def list_terminals():
    """List all terminal sessions."""
    from .terminal import get_terminal_manager
    
    tm = get_terminal_manager()
    return [
        {
            "id": s.id,
            "project": s.project,
            "command": s.command,
            "cwd": s.cwd,
            "status": s.status.value,
            "pid": s.pid,
            "cols": s.cols,
            "rows": s.rows,
            "created_at": s.created_at.isoformat(),
        }
        for s in tm.list()
    ]


@app.post("/terminals")
async def create_terminal(
    project: str,
    command: str | None = None,
    cwd: str | None = None,
    cols: int = 120,
    rows: int = 30,
    mode: str | None = None,
    channel_id: str | None = None,
):
    """Create a new terminal session for a project.

    If channel_id is provided, the terminal is auto-linked to that channel.
    """
    from .terminal import get_terminal_manager

    tm = get_terminal_manager()
    session = tm.create(
        project=project,
        command=command,
        cwd=cwd,
        cols=cols,
        rows=rows,
        mode=mode,
    )

    # Auto-link terminal to channel if provided
    if channel_id:
        try:
            from .channel_manager import get_channel_manager
            get_channel_manager().link_terminal(session.id, channel_id)
        except Exception:
            pass  # Don't fail terminal creation if channel linking fails

    event_repo.log(
        "terminal.created",
        project=project,
        message=f"Terminal started for {project}",
    )

    # Emit structured event
    from .channel_manager import emit
    emit("terminal.created", channel_id=channel_id, data={
        "terminal_id": session.id, "project": project, "command": command or "",
    })

    # Broadcast state so all clients see the new terminal
    machine = get_state_machine()
    await machine._broadcast_state()

    return {
        "id": session.id,
        "project": session.project,
        "command": session.command,
        "status": session.status.value,
        "pid": session.pid,
        "ws_url": f"/terminals/{session.id}/ws",
        "channel_id": channel_id,
    }


@app.get("/terminals/{session_id}")
async def get_terminal(session_id: str):
    """Get terminal session info."""
    from .terminal import get_terminal_manager
    
    tm = get_terminal_manager()
    session = tm.get(session_id)
    
    if not session:
        raise HTTPException(status_code=404, detail=f"Terminal not found: {session_id}")
    
    return {
        "id": session.id,
        "project": session.project,
        "command": session.command,
        "cwd": session.cwd,
        "status": session.status.value,
        "pid": session.pid,
        "cols": session.cols,
        "rows": session.rows,
    }


def _clean_terminal_log(text: str) -> str:
    """Turn a raw PTY buffer into a readable log by resolving \\r overwrites and TUI redraws."""
    from .terminal import _ANSI_ESCAPE

    stripped = _ANSI_ESCAPE.sub("", text).replace("\r\n", "\n")
    spinner_re = re.compile(r"^[\s\u2800-\u28ff⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏|/\\\-─━│┃┌┐└┘├┤┬┴┼╭╮╯╰]+$")
    lead_spinner_re = re.compile(r"^[\s\u2800-\u28ff⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏]+")

    out: list[str] = []
    for raw_line in stripped.split("\n"):
        # Carriage return overwrites the current line; keep the final frame.
        line = raw_line.rsplit("\r", 1)[-1].rstrip()
        if not line:
            if out and out[-1] != "":
                out.append("")
            continue
        if spinner_re.match(line):
            continue
        if out:
            prev = out[-1]
            if line == prev:
                continue
            # Collapse progressive typing/spinner frames like "Reading f" -> "Reading file..."
            prev_core = lead_spinner_re.sub("", prev)
            curr_core = lead_spinner_re.sub("", line)
            if prev_core and curr_core and (
                curr_core.startswith(prev_core) or prev_core.rstrip(".") == curr_core.rstrip(".")
            ):
                out[-1] = line
                continue
        out.append(line)
    return "\n".join(out).strip()


@app.get("/terminals/{session_id}/output")
async def get_terminal_output(session_id: str, max_bytes: int = 200_000):
    """Return ANSI-stripped, deduplicated terminal output for native scrollable log viewing."""
    from .terminal import get_terminal_manager

    tm = get_terminal_manager()
    session = tm.get(session_id)
    if not session:
        raise HTTPException(status_code=404, detail=f"Terminal not found: {session_id}")

    raw = tm.get_buffer(session_id)
    capped = raw[-max_bytes:] if max_bytes > 0 and len(raw) > max_bytes else raw
    text = capped.decode("utf-8", errors="replace")
    clean = _clean_terminal_log(text)
    return {
        "id": session.id,
        "status": session.status.value,
        "total_bytes": len(raw),
        "truncated": len(raw) > len(capped),
        "output": clean,
    }


@app.delete("/terminals/{session_id}/error")
async def remove_failed_terminal(session_id: str):
    """Remove a failed terminal only when there is no process or relay attached."""
    from .terminal import TerminalStatus, get_terminal_manager

    session = get_terminal_manager().get(session_id)
    if not session:
        raise HTTPException(404, "Terminal not found")
    if (
        session.status != TerminalStatus.ERROR or session.pid is not None
        or session.relay_name or session.fd is not None
    ):
        raise HTTPException(409, "Terminal is no longer an inactive failure")
    return await destroy_terminal(session_id)


@app.delete("/terminals/{session_id}")
async def destroy_terminal(session_id: str):
    """Destroy a terminal session."""
    from .terminal import get_terminal_manager

    tm = get_terminal_manager()
    session = tm.get(session_id)
    project_name = session.project if session else session_id.removeprefix("term-")
    success = tm.destroy(session_id)

    if not success:
        raise HTTPException(status_code=404, detail=f"Terminal not found: {session_id}")

    event_repo.log("terminal.destroyed", project=project_name, message=f"Terminal destroyed for {project_name}")

    # Broadcast state so all clients see the terminal is gone
    machine = get_state_machine()
    await machine._broadcast_state()

    return {"success": True}


@app.post("/terminals/{session_id}/resize")
async def resize_terminal(session_id: str, cols: int, rows: int):
    """Resize a terminal."""
    from .terminal import get_terminal_manager
    
    tm = get_terminal_manager()
    success = tm.resize(session_id, cols, rows)
    
    if not success:
        raise HTTPException(status_code=404, detail=f"Terminal not found: {session_id}")
    
    return {"success": True, "cols": cols, "rows": rows}


@app.post("/terminals/{session_id}/restart")
async def restart_terminal(session_id: str, mode: str | None = None):
    """Restart a dead or stuck terminal session."""
    from .terminal import get_terminal_manager

    tm = get_terminal_manager()
    session = tm.restart(session_id, mode=mode)

    if not session:
        raise HTTPException(status_code=404, detail=f"Terminal not found: {session_id}")

    event_repo.log("terminal.restarted", project=session.project, message=f"Terminal restarted for {session.project}")

    # Broadcast state so all clients see the restarted terminal
    machine = get_state_machine()
    await machine._broadcast_state()

    return {
        "id": session.id,
        "project": session.project,
        "command": session.command,
        "status": session.status.value,
        "pid": session.pid,
        "ws_url": f"/terminals/{session.id}/ws",
    }


@app.post("/terminals/{session_id}/input")
async def terminal_input(session_id: str, request: Request):
    """Write text to a terminal's PTY. Used by the dictation buffer to insert text."""
    from .terminal import get_terminal_manager

    data = await request.json()
    text = data.get("text", "")
    if not text:
        raise HTTPException(status_code=400, detail="No text provided")

    tm = get_terminal_manager()
    success = tm.write(session_id, text.encode("utf-8"))

    if not success:
        raise HTTPException(status_code=404, detail=f"Terminal not found: {session_id}")

    return {"success": True, "bytes_sent": len(text)}


@app.websocket("/terminals/{session_id}/ws")
async def terminal_websocket(websocket: WebSocket, session_id: str):
    """WebSocket for terminal I/O with seamless reconnect support.

    On connect: replays buffered output so client sees what happened while
    disconnected, then streams live output. No restart required — just reconnect.
    """
    from .terminal import get_terminal_manager, TerminalStatus

    if not await authenticate_websocket(websocket, Permission.TERMINALS_CONTROL):
        return

    tm = get_terminal_manager()
    session = tm.get(session_id)

    if not session:
        await websocket.close(code=4004, reason="Terminal not found")
        return

    # Only treat as stopped if we already saw EOF/EIO (never assume dead from is_alive)
    is_stopped = session.status != TerminalStatus.RUNNING

    await websocket.accept()

    import json as _json
    import secrets as _secrets

    # Each WebSocket connection gets a unique client_id for multi-client resize tracking
    client_id = _secrets.token_hex(8)

    # Collect early handshake messages (skip_replay + resize) with a short timeout.
    # The client may send up to 2 messages before it expects replay data.
    skip_replay = False
    client_cols, client_rows = 0, 0

    for _ in range(2):
        try:
            msg = await asyncio.wait_for(websocket.receive(), timeout=1.0)
            if msg.get("type") == "websocket.disconnect":
                tm.unregister_client(session_id, client_id)
                return
            if "text" in msg:
                try:
                    cmd = _json.loads(msg["text"])
                    if isinstance(cmd, dict):
                        if cmd.get("type") == "skip_replay":
                            skip_replay = True
                        elif cmd.get("type") == "resize":
                            client_cols = cmd.get("cols", 80)
                            client_rows = cmd.get("rows", 24)
                            # Register dims now, but defer the actual TIOCSWINSZ resize until
                            # after on_output is attached so the TUI's SIGWINCH repaint is
                            # delivered live to this client (e.g. switching mobile -> desktop).
                            tm.resize(
                                session_id,
                                client_cols,
                                client_rows,
                                client_id=client_id,
                                apply_resize=False,
                            )
                            break  # resize is always last in handshake
                except (ValueError, _json.JSONDecodeError):
                    pass
        except asyncio.TimeoutError:
            break

    live_repaint = not skip_replay and not is_stopped and client_cols > 0 and client_rows > 0

    # Replay: for live sessions, do not attach the output callback until after
    # we force a clean repaint. Attaching in the middle of an application's
    # existing render stream can start xterm on a continuation byte/control
    # sequence and leave the parser in a broken state.
    output_queue: asyncio.Queue[bytes] = asyncio.Queue()

    def on_output(data: bytes):
        try:
            output_queue.put_nowait(data)
        except asyncio.QueueFull:
            pass

    # Start/re-attach the reader (no-op if already running)
    tm.start_reader(session_id)

    if not skip_replay:
        snapshot_data = None
        if client_cols > 0 and client_rows > 0:
            snapshot_data = tm.get_best_snapshot(session_id, client_cols, client_rows)

        if snapshot_data:
            await websocket.send_text(snapshot_data)
        else:
            buffered = tm.get_buffer(session_id)
            if buffered:
                await websocket.send_bytes(buffered)

    tm.on_output(session_id, on_output)

    if live_repaint:
        # Apply deferred resize (if switching e.g. mobile -> desktop) or force a
        # SIGWINCH repaint now that on_output is attached to stream the redraw live.
        tm.redraw_for_client(session_id, client_id)
    elif not is_stopped and client_cols > 0 and client_rows > 0:
        # Even when skip_replay=True, still sync PTY dimensions to the connecting viewer.
        tm.resize(session_id, client_cols, client_rows, client_id=client_id)

    # If terminal is stopped, send a marker and close
    if is_stopped:
        tm.remove_callback(session_id, on_output)
        await websocket.close(code=4005, reason="Terminal not running")
        return

    try:
        # Sender task — coalesce bursty queued PTY chunks into single WS frames
        # so synchronized TUI updates (CSI ? 2026) arrive intact without tearing.
        async def send_output():
            import logging
            logger = logging.getLogger(__name__)
            while not _shutdown_event.is_set():
                try:
                    chunk = await asyncio.wait_for(output_queue.get(), timeout=0.1)
                    parts = [chunk]
                    total = len(chunk)
                    while total < 32768 and not output_queue.empty():
                        try:
                            nxt = output_queue.get_nowait()
                        except asyncio.QueueEmpty:
                            break
                        parts.append(nxt)
                        total += len(nxt)
                    data = parts[0] if len(parts) == 1 else b"".join(parts)
                    logger.debug(f"Sending {len(data)} bytes to terminal WS")
                    await websocket.send_bytes(data)
                except asyncio.TimeoutError:
                    continue
                except Exception as e:
                    logger.error(f"Send error: {e}")
                    break

        sender_task = asyncio.create_task(send_output())

        # Receiver loop
        try:
            while not _shutdown_event.is_set():
                message = await websocket.receive()

                if message["type"] == "websocket.disconnect":
                    break

                if "bytes" in message:
                    # Binary data - send directly to terminal.
                    # Resize PTY to this client's dimensions since they're actively typing.
                    tm.resize_for_active_client(session_id, client_id)
                    tm.write(session_id, message["bytes"])
                elif "text" in message:
                    # Text - could be JSON command or plain text
                    text = message["text"]
                    try:
                        import json
                        cmd = json.loads(text)
                        # Only handle if it's a dict with a type field
                        if isinstance(cmd, dict) and "type" in cmd:
                            if cmd["type"] == "resize":
                                tm.resize(session_id, cmd.get("cols", 80), cmd.get("rows", 24), client_id=client_id)
                            elif cmd["type"] == "input":
                                tm.resize_for_active_client(session_id, client_id)
                                tm.write(session_id, cmd.get("data", "").encode())
                            elif cmd["type"] == "snapshot":
                                # Client sends serialized screen state periodically.
                                # Store it so other clients (or reconnects at different
                                # dimensions) can use it instead of raw buffer replay.
                                tm.store_snapshot(
                                    session_id,
                                    cols=cmd.get("cols", 0),
                                    rows=cmd.get("rows", 0),
                                    data=cmd.get("data", ""),
                                )
                            elif cmd["type"] == "redraw":
                                tm.redraw_for_client(session_id, client_id)
                            elif cmd["type"] == "skip_replay":
                                pass  # Already handled above
                        else:
                            # Not a command, treat as plain text
                            tm.resize_for_active_client(session_id, client_id)
                            tm.write(session_id, text.encode())
                    except json.JSONDecodeError:
                        # Plain text input
                        tm.resize_for_active_client(session_id, client_id)
                        tm.write(session_id, text.encode())
        finally:
            sender_task.cancel()

    finally:
        # Remove this client's callback and dimensions — reader keeps buffering for next reconnect
        tm.remove_callback(session_id, on_output)
        tm.unregister_client(session_id, client_id)


# =============================================================================
# Agent Session History
# =============================================================================

@app.get("/projects/{project}/agent-sessions")
async def list_agent_sessions(project: str, limit: int = 20):
    """List captured agent session IDs for a project (most recent first)."""
    from .db.repositories import get_agent_session_repo, resolve_project_id

    project_id = resolve_project_id(project)
    if not project_id:
        raise HTTPException(status_code=404, detail=f"Project not found: {project}")

    repo = get_agent_session_repo()
    sessions = repo.list_by_project(project_id, limit=limit)
    return [
        {
            "id": s.id,
            "agent_session_id": s.agent_session_id,
            "created_at": s.created_at.isoformat(),
            "label": s.label,
        }
        for s in sessions
    ]


# =============================================================================
# WebSocket for Log Streaming
# =============================================================================

@app.websocket("/ws/logs")
async def logs_websocket(websocket: WebSocket):
    """WebSocket endpoint for real-time server log streaming."""
    import aiofiles

    if not await authenticate_websocket(websocket, Permission.LOGS_READ):
        return
    
    await websocket.accept()
    
    log_file = get_rdc_home() / "logs" / "server.log"

    noisy = ('/admin/logs', '/admin/status', 'telegram.org', '/ws/state', '/ws/logs')

    try:
        # Send last 100 lines first
        if log_file.exists():
            async with aiofiles.open(log_file, 'r') as f:
                content = await f.read()
                raw_lines = content.strip().split('\n')
                filtered = [l for l in raw_lines[-200:] if not any(n in l for n in noisy)]
                await websocket.send_json({
                    "type": "initial",
                    "lines": filtered[-100:],
                })
        else:
            await websocket.send_json({"type": "initial", "lines": []})

        # Now tail the file
        async with aiofiles.open(log_file, 'r') as f:
            # Seek to end
            await f.seek(0, 2)

            while not _shutdown_event.is_set():
                line = await f.readline()
                if line:
                    line = line.rstrip('\n')
                    if line and not any(n in line for n in noisy):
                        await websocket.send_json({
                            "type": "line",
                            "line": line,
                        })
                else:
                    await asyncio.sleep(0.1)
    except WebSocketDisconnect:
        pass
    except Exception as e:
        logging.error(f"Log streaming error: {e}")


@app.websocket("/ws/action-logs/{process_id}")
async def process_logs_websocket(websocket: WebSocket, process_id: str):
    """WebSocket endpoint for streaming action logs in real-time."""
    import aiofiles

    if not await authenticate_websocket(websocket, Permission.LOGS_READ):
        return

    await websocket.accept()
    
    state = process_manager.get(process_id)
    if not state:
        await websocket.send_json({"error": f"Process not found: {process_id}"})
        await websocket.close(code=4004)
        return
    
    log_file = state.log_path()
    
    try:
        # Send last 100 lines first
        if log_file.exists():
            async with aiofiles.open(log_file, 'r') as f:
                content = await f.read()
                lines = content.strip().split('\n')
                # Send initial batch
                await websocket.send_json({
                    "type": "initial",
                    "process_id": process_id,
                    "lines": lines[-100:],
                })
        else:
            await websocket.send_json({
                "type": "initial",
                "process_id": process_id,
                "lines": [],
            })
        
        # Now tail the file
        if log_file.exists():
            async with aiofiles.open(log_file, 'r') as f:
                # Seek to end
                await f.seek(0, 2)
                
                while not _shutdown_event.is_set():
                    line = await f.readline()
                    if line:
                        line = line.rstrip('\n')
                        if line:
                            await websocket.send_json({
                                "type": "line",
                                "process_id": process_id,
                                "line": line,
                            })
                    else:
                        # No new content, wait a bit
                        await asyncio.sleep(0.1)
        else:
            # Log file doesn't exist yet, wait for it
            while not log_file.exists() and not _shutdown_event.is_set():
                await asyncio.sleep(0.5)
            # File appeared, restart streaming
            await process_logs_websocket(websocket, process_id)
            
    except WebSocketDisconnect:
        pass
    except Exception as e:
        logging.error(f"Process log streaming error for {process_id}: {e}")
        try:
            await websocket.send_json({"type": "error", "error": str(e)})
        except Exception:
            pass


@app.websocket("/ws/task-logs/{task_id}")
async def task_logs_websocket(websocket: WebSocket, task_id: str):
    """WebSocket endpoint for streaming task agent logs in real-time.

    Handles both subprocess tasks (tail log file) and in-process tasks
    (gwd/web providers — subscribe to step events via stream manager).
    """
    import aiofiles

    if not await authenticate_websocket(websocket, Permission.TASKS_READ):
        return

    await websocket.accept()

    task = task_repo.get(task_id)
    if not task:
        await websocket.send_json({"error": f"Task not found: {task_id}"})
        await websocket.close(code=4004)
        return

    # Determine if this is an in-process provider (gwd/web) or subprocess
    task_metadata = {}
    if task.metadata:
        task_metadata = json.loads(task.metadata) if isinstance(task.metadata, str) else task.metadata
    task_provider = task_metadata.get("provider", "")

    # If no log path and task uses in-process provider, stream step events
    if not task.agent_log_path and task_provider in ("gwd", "web", ""):
        await _stream_task_steps(websocket, task_id)
        return

    log_path = task.agent_log_path
    if not log_path:
        # No log path yet — wait for it to appear (task may be queued)
        # Also check if an in-process provider picks it up (no log file)
        for _ in range(120):  # wait up to 60s
            await asyncio.sleep(0.5)
            task = task_repo.get(task_id)
            if not task:
                await websocket.close(code=4004)
                return
            if task.agent_log_path:
                log_path = task.agent_log_path
                break
            # Task started running without a log file → in-process provider
            if task.status.value in ("in_progress", "running") and not task.agent_log_path:
                await _stream_task_steps(websocket, task_id)
                return
        if not log_path:
            # Last resort: try step streaming
            await _stream_task_steps(websocket, task_id)
            return

    log_file = Path(log_path)

    try:
        # Wait for log file to appear on disk
        while not log_file.exists() and not _shutdown_event.is_set():
            await asyncio.sleep(0.5)
            # Check if task already finished without a log file
            task = task_repo.get(task_id)
            if task and task.status.value in ("completed", "failed", "cancelled"):
                await websocket.send_json({"type": "initial", "task_id": task_id, "lines": ["(task finished, no log file)"]})
                await websocket.send_json({"type": "completed", "task_id": task_id, "status": task.status.value})
                await websocket.close()
                return

        # Send initial batch (last 200 lines)
        if log_file.exists():
            async with aiofiles.open(log_file, "r") as f:
                content = await f.read()
                lines = content.strip().split("\n") if content.strip() else []
                await websocket.send_json({
                    "type": "initial",
                    "task_id": task_id,
                    "lines": lines[-200:],
                })
        else:
            await websocket.send_json({"type": "initial", "task_id": task_id, "lines": []})

        # Tail the file + poll task status
        status_check_counter = 0
        async with aiofiles.open(log_file, "r") as f:
            await f.seek(0, 2)

            while not _shutdown_event.is_set():
                line = await f.readline()
                if line:
                    line = line.rstrip("\n")
                    if line:
                        await websocket.send_json({
                            "type": "line",
                            "task_id": task_id,
                            "line": line,
                        })
                else:
                    await asyncio.sleep(0.1)
                    status_check_counter += 1
                    # Check task status every ~2s (20 * 0.1s)
                    if status_check_counter >= 20:
                        status_check_counter = 0
                        task = task_repo.get(task_id)
                        if task and task.status.value in ("completed", "failed", "cancelled"):
                            # Drain remaining lines
                            remaining = await f.read()
                            if remaining:
                                for rem_line in remaining.strip().split("\n"):
                                    if rem_line:
                                        await websocket.send_json({
                                            "type": "line",
                                            "task_id": task_id,
                                            "line": rem_line,
                                        })
                            await websocket.send_json({
                                "type": "completed",
                                "task_id": task_id,
                                "status": task.status.value,
                            })
                            return

    except WebSocketDisconnect:
        pass
    except Exception as e:
        logging.error(f"Task log streaming error for {task_id}: {e}")
        try:
            await websocket.send_json({"type": "error", "error": str(e)})
        except Exception:
            pass


async def _stream_task_steps(websocket: WebSocket, task_id: str):
    """Stream in-process agent steps as log lines over WebSocket.

    Subscribes to the stream manager's step events and formats
    AgentStep dicts as human-readable log lines, matching the
    {type: "line", line: ...} protocol the client expects.
    """
    from .streaming import get_stream_manager

    stream_manager = get_stream_manager()
    line_queue: asyncio.Queue[str] = asyncio.Queue()

    def _format_step(step: dict) -> list[str]:
        """Format an AgentStep dict into readable log lines."""
        lines = []
        step_type = step.get("type", "")
        content = step.get("content", "")

        if step_type == "text":
            lines.append(content)
        elif step_type == "tool_call":
            tool_name = step.get("tool_name", "?")
            tool_args = step.get("tool_args", {})
            # Show tool name + brief args
            brief_args = {}
            for k, v in tool_args.items():
                if isinstance(v, str) and len(v) > 80:
                    brief_args[k] = v[:77] + "..."
                else:
                    brief_args[k] = v
            lines.append(f"[tool] {tool_name} {brief_args}")
        elif step_type == "tool_result":
            tool_name = step.get("tool_name", "")
            result = step.get("result", "")
            is_error = step.get("is_error", False)
            prefix = "[error]" if is_error else "[result]"
            # Truncate long results
            if len(result) > 500:
                result = result[:250] + "\n  ... (truncated) ...\n  " + result[-250:]
            if tool_name:
                lines.append(f"{prefix} {tool_name}:")
            for rline in result.split("\n")[:20]:
                lines.append(f"  {rline}")
            if result.count("\n") > 20:
                lines.append(f"  ... ({result.count(chr(10))} lines total)")
        elif step_type == "status":
            lines.append(f"--- {content} ---")
        elif step_type == "error":
            lines.append(f"[ERROR] {content}")
        elif step_type == "thinking":
            lines.append(f"[thinking] {content[:200]}")

        return lines

    async def on_step(step_data: dict):
        for line in _format_step(step_data):
            await line_queue.put(line)

    await stream_manager.subscribe_task(task_id, on_step)

    try:
        await websocket.send_json({"type": "initial", "task_id": task_id, "lines": ["Watching task..."]})

        while not _shutdown_event.is_set():
            try:
                line = await asyncio.wait_for(line_queue.get(), timeout=2.0)
                await websocket.send_json({
                    "type": "line",
                    "task_id": task_id,
                    "line": line,
                })
            except asyncio.TimeoutError:
                # Check if task finished
                task = task_repo.get(task_id)
                if task and task.status.value in ("completed", "failed", "cancelled"):
                    # Drain remaining queued lines
                    while not line_queue.empty():
                        line = line_queue.get_nowait()
                        await websocket.send_json({
                            "type": "line",
                            "task_id": task_id,
                            "line": line,
                        })
                    await websocket.send_json({
                        "type": "completed",
                        "task_id": task_id,
                        "status": task.status.value,
                    })
                    return

    except WebSocketDisconnect:
        pass
    except Exception as e:
        logging.error(f"Task step streaming error for {task_id}: {e}")
        try:
            await websocket.send_json({"type": "error", "error": str(e)})
        except Exception:
            pass
    finally:
        await stream_manager.unsubscribe_task(task_id, on_step)


# =============================================================================
# WebSocket for Real-time Updates
# =============================================================================

@app.websocket("/ws/state")
async def state_websocket(websocket: WebSocket):
    """WebSocket endpoint for state machine sync.
    
    This is the primary channel for all UX clients (web, mobile, etc.) to:
    1. Receive state snapshots
    2. Send events to the state machine
    """
    state_token_info = await authenticate_websocket(websocket, Permission.STATUS_READ)
    if not state_token_info:
        return
    
    await websocket.accept()

    session_id = str(uuid.uuid4())[:8]
    machine = get_state_machine()
    registered_client_id = None  # Track for cleanup

    # Register session
    await machine.send(MachineEvent(
        type="session_connect",
        session_id=session_id,
        data={"user_agent": websocket.headers.get("user-agent", "")},
    ))

    # Subscribe to state changes
    async def on_state_change(snapshot):
        try:
            await websocket.send_json({
                "type": "state",
                "data": snapshot.model_dump(mode="json"),
            })
        except Exception:
            pass

    # Subscribe to event broadcasts (for debug/monitoring)
    async def on_event(event_msg):
        try:
            await websocket.send_json(event_msg)
        except Exception as e:
            print(f"[StateWS] Error sending event to {session_id}: {e}")

    unsubscribe = machine.subscribe(on_state_change)
    unsubscribe_events = machine.subscribe_events(on_event)

    try:
        # Send initial state
        snapshot = machine.get_snapshot()
        await websocket.send_json({
            "type": "state",
            "session_id": session_id,
            "data": snapshot.model_dump(mode="json"),
        })

        # Handle incoming events
        while not _shutdown_event.is_set():
            try:
                data = await asyncio.wait_for(websocket.receive_text(), timeout=5.0)
                message = json.loads(data)

                if message.get("type") == "ping":
                    await websocket.send_json({"type": "pong"})
                    continue

                # Extract client identity
                client_id = message.get("client_id", session_id)
                client_name = message.get("client_name", client_id)

                # Register client WebSocket on first message with client_id
                if client_id and not registered_client_id:
                    registered_client_id = client_id
                    machine.register_client_ws(client_id, websocket, session_id=session_id, client_name=client_name)

                # Lightweight registration message — don't forward to state machine
                if message.get("type") == "register":
                    await websocket.send_json({"type": "registered", "client_id": client_id})
                    continue

                if not auth_manager.has_permission(state_token_info, Permission.STATE_CONTROL):
                    await websocket.send_json({
                        "type": "error",
                        "data": {"message": "Permission denied: state.control"},
                    })
                    continue

                # Include client info in event data for tracking
                event_data = message.get("data", {})
                # Also capture top-level fields (sendEvent spreads data at top level)
                for k, v in message.items():
                    if k not in ("type", "data", "client_id", "client_name") and k not in event_data:
                        event_data[k] = v
                event_data["_client_id"] = client_id
                event_data["_client_name"] = client_name

                msg_type = message.get("type", "unknown")

                # Log client_action events to DuckDB event store
                if msg_type == "client_action":
                    from .event_store import log_event as log_duckdb_event
                    try:
                        log_duckdb_event(
                            event_type=event_data.get("action", "unknown"),
                            direction="received",
                            data={k: v for k, v in event_data.items() if not k.startswith("_")},
                            client_id=registered_client_id or client_id,
                            project=event_data.get("project"),
                            source="client",
                        )
                    except Exception:
                        pass

                # Forward event to state machine
                event = MachineEvent(
                    type=msg_type,
                    session_id=session_id,
                    data=event_data,
                )

                result = await machine.send(event)
                await websocket.send_json({
                    "type": "event_result",
                    "event": message.get("type"),
                    "result": result,
                    "client_id": client_id,
                })

            except asyncio.TimeoutError:
                # Send keepalive
                await websocket.send_json({"type": "ping"})
            except WebSocketDisconnect:
                break

    except Exception as e:
        print(f"State WebSocket error: {e}")
    finally:
        if registered_client_id:
            machine.unregister_client_ws(registered_client_id)
        unsubscribe()
        unsubscribe_events()
        try:
            await asyncio.wait_for(
                machine.send(MachineEvent(
                    type="session_disconnect",
                    session_id=session_id,
                )),
                timeout=3.0,
            )
        except (asyncio.TimeoutError, asyncio.CancelledError, Exception):
            pass


@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket):
    """WebSocket endpoint for real-time updates."""
    from .streaming import get_stream_manager

    ws_token_info = await authenticate_websocket(websocket, Permission.AGENTS_READ)
    if not ws_token_info:
        return
    
    await websocket.accept()
    connected_clients.add(websocket)
    
    # Track subscriptions for cleanup
    stream_subscriptions: list[tuple[str, callable]] = []
    
    async def on_agent_output(project: str, content: str):
        """Send agent output to this client."""
        try:
            await websocket.send_json({
                "type": "agent.output",
                "project": project,
                "content": content,
            })
        except Exception:
            pass
    
    try:
        # Send current state on connect
        await websocket.send_json({
            "type": "connected",
            "data": {
                "agents": len(agent_manager.list()) if agent_manager else 0,
                "tasks": task_repo.stats() if task_repo else {},
            },
        })
        
        stream_manager = get_stream_manager()
        
        # Keep connection alive and handle incoming messages
        while not _shutdown_event.is_set():
            try:
                data = await asyncio.wait_for(websocket.receive_text(), timeout=5.0)
                message = json.loads(data)

                # Handle client commands via WebSocket
                cmd = message.get("command")
                
                if cmd == "ping":
                    await websocket.send_json({"type": "pong"})
                
                elif cmd == "status":
                    await websocket.send_json({
                        "type": "status",
                        "data": await status(),
                    })
                
                elif cmd == "spawn":
                    if not auth_manager.has_permission(ws_token_info, Permission.AGENTS_SPAWN):
                        await websocket.send_json({
                            "type": "error",
                            "data": {"message": "Permission denied: agents.spawn"},
                        })
                        continue
                    project = message.get("project")
                    task = message.get("task")
                    if project:
                        try:
                            state = agent_manager.spawn(project, task=task)
                            await websocket.send_json({
                                "type": "agent.spawned",
                                "data": {"project": project, "pid": state.pid},
                            })
                        except Exception as e:
                            await websocket.send_json({
                                "type": "error",
                                "data": {"message": str(e)},
                            })
                
                elif cmd == "subscribe":
                    # Subscribe to agent output stream
                    project = message.get("project")
                    if project:
                        await stream_manager.subscribe(project, on_agent_output)
                        stream_subscriptions.append((project, on_agent_output))
                        await websocket.send_json({
                            "type": "subscribed",
                            "project": project,
                        })
                
                elif cmd == "unsubscribe":
                    # Unsubscribe from agent output stream
                    project = message.get("project")
                    if project:
                        await stream_manager.unsubscribe(project, on_agent_output)
                        stream_subscriptions = [(p, c) for p, c in stream_subscriptions if p != project]
                        await websocket.send_json({
                            "type": "unsubscribed",
                            "project": project,
                        })
                
            except asyncio.TimeoutError:
                # Send ping to keep connection alive
                await websocket.send_json({"type": "ping"})
                
    except WebSocketDisconnect:
        pass
    finally:
        # Cleanup subscriptions
        stream_manager = get_stream_manager()
        for project, callback in stream_subscriptions:
            await stream_manager.unsubscribe(project, callback)
        connected_clients.discard(websocket)


@app.websocket("/ws/agent/{task_id}")
async def agent_ws_endpoint(websocket: WebSocket, task_id: str):
    """WebSocket endpoint for streaming web-native agent steps.

    Server → Client: AgentStep dicts (type, content, tool_name, etc.)
    Client → Server: approval_response, cancel, ping
    """
    from .streaming import get_stream_manager

    if not await authenticate_websocket(websocket, Permission.TASKS_READ):
        return

    await websocket.accept()
    stream_manager = get_stream_manager()

    async def on_step(step_data: dict):
        try:
            await websocket.send_json(step_data)
        except Exception:
            pass

    await stream_manager.subscribe_task(task_id, on_step)

    try:
        while not _shutdown_event.is_set():
            try:
                data = await asyncio.wait_for(websocket.receive_text(), timeout=10.0)
                message = json.loads(data)
                msg_type = message.get("type")

                if msg_type == "ping":
                    await websocket.send_json({"type": "pong"})

                elif msg_type == "approval_response":
                    # Phase 2: relay approval to web provider
                    approval_id = message.get("approval_id", "")
                    decision = message.get("decision", "reject")
                    feedback = message.get("feedback", "")
                    # Find the provider instance for this task
                    try:
                        from .worker import _active_worker
                        if _active_worker and task_id in _active_worker._web_providers:
                            _active_worker._web_providers[task_id].resolve_approval(
                                approval_id, decision, feedback
                            )
                    except Exception:
                        pass

                elif msg_type == "cancel":
                    try:
                        from .worker import _active_worker
                        if _active_worker and task_id in _active_worker._web_providers:
                            await _active_worker._web_providers[task_id].cancel()
                    except Exception:
                        pass

            except asyncio.TimeoutError:
                await websocket.send_json({"type": "ping"})

    except WebSocketDisconnect:
        pass
    finally:
        await stream_manager.unsubscribe_task(task_id, on_step)


# =============================================================================
# Projects (from rdc registry)
# =============================================================================

def _ensure_project_in_db(name: str) -> str:
    """Get the UUID for a project by name. Returns '' if not found."""
    db_proj = project_repo.get(name)
    return db_proj.id if db_proj else ""


@app.get("/projects")
async def list_projects():
    """List registered projects."""
    from .config import resolve_project_kind
    from .db.repositories import ProjectRepository, get_collection_repo

    repo = ProjectRepository()
    db_projects = repo.list()

    # Build collection name lookup
    collection_repo = get_collection_repo()
    collections = {c.id: c.name for c in collection_repo.list(include_archived=True)}

    return [
        {
            "name": p.name,
            "path": p.path,
            "description": p.description,
            "tags": p.tags,
            "kind": resolve_project_kind(p.name, config=p.config, project_path=p.path),
            "config": p.config or {},
            "collection_id": p.collection_id or "general",
            "collection": collections.get(p.collection_id, "Unclassified"),
        }
        for p in db_projects
    ]


@app.get("/browse")
async def browse_directory(path: str = "~"):
    """List directories at the given path for a file browser."""
    from pathlib import Path as _Path

    target = _Path(path).expanduser().resolve()
    if not target.exists() or not target.is_dir():
        raise HTTPException(status_code=400, detail=f"Not a directory: {target}")

    entries = []
    try:
        children = sorted(target.iterdir())
    except PermissionError:
        raise HTTPException(status_code=403, detail=f"Permission denied: {target}")

    for child in children:
        if child.name.startswith("."):
            continue
        try:
            if not child.is_dir():
                continue
            # Hint whether this looks like a project (has .git or .ai)
            try:
                is_project = (child / ".git").exists() or (child / ".ai").exists()
            except OSError:
                is_project = False
            entries.append({"name": child.name, "path": str(child), "is_project": is_project})
        except OSError:
            continue

    parent = str(target.parent) if target != target.parent else None
    return {"current": str(target), "parent": parent, "dirs": entries}


class CreateProjectRequest(BaseModel):
    path: str
    name: str | None = None
    description: str | None = None
    tags: list[str] = []
    collection_id: str | None = None


@app.post("/projects")
async def create_project(req: CreateProjectRequest):
    """Register a new project."""
    from pathlib import Path as _Path
    from .db.models import Project
    from .db.repositories import ProjectRepository

    project_path = _Path(req.path).expanduser().resolve()
    if not project_path.exists():
        raise HTTPException(status_code=400, detail=f"Path does not exist: {project_path}")

    project_name = req.name
    description = req.description
    tag_list = req.tags

    # Auto-infer details and generate rdc.yaml if not provided.
    # Skip heavy LLM analysis for empty/bootstrap dirs when name+description exist.
    from ..llm import analyze_existing_project
    from ..scaffold import create_imported_project_rdc_yaml

    try:
        non_dot = [p for p in project_path.iterdir() if not p.name.startswith(".")]
    except OSError:
        non_dot = []
    is_nearly_empty = len(non_dot) <= 1  # empty or only rdc.yaml from scaffold

    inferred: dict = {}
    if (not description or not project_name) and not is_nearly_empty:
        inferred = analyze_existing_project(project_path)
        if not project_name:
            project_name = inferred.get("name", project_path.name)
        if not description:
            description = inferred.get("description", "")
        if not tag_list:
            tag_list = [inferred.get("type")] + inferred.get("features", [])
            tag_list = [t for t in tag_list if t]

    if not project_name:
        project_name = project_path.name
    if not description:
        description = f"Project {project_name}"

    # Generate centralized project config in ~/.rdc/projects/<name>.yaml (keeps repo clean)
    from .config import project_config_path
    central_cfg = project_config_path(project_name)
    has_local_cfg = (project_path / "rdc.yaml").exists() or (project_path / "rdc.yml").exists()
    if not central_cfg.exists() and not has_local_cfg:
        try:
            if not inferred and not is_nearly_empty:
                inferred = analyze_existing_project(project_path)
            create_imported_project_rdc_yaml(project_path, project_name, {
                **(inferred or {"type": "backend", "stack": {}, "features": []}),
                "description": description,
            }, centralized=True)
        except Exception:
            pass

    repo = ProjectRepository()
    if repo.get(project_name):
        raise HTTPException(status_code=409, detail=f"Project already exists: {project_name}")

    db_proj = repo.create(Project(
        name=project_name,
        path=str(project_path),
        description=description,
        tags=tag_list,
        collection_id=req.collection_id or "general",
    ))

    event_repo.log("project.created", project=project_name, message=f"Project registered: {project_name}")

    # Auto-create default channel for this project
    try:
        from .channel_manager import get_channel_manager
        get_channel_manager().ensure_project_channel(db_proj.id, project_name)
    except Exception:
        pass  # Don't fail project creation if channel creation fails

    # Notify connected dashboards so the new project & channel appear live
    try:
        sm = get_state_machine()
        await sm._broadcast({"type": "projects_changed"})
    except Exception:
        pass

    # Create and run setup task in-process (stack detection, process discovery, profile)
    try:
        setup_task = _create_setup_task(project_name)
        asyncio.create_task(_run_project_setup(setup_task.id, project_name, str(project_path)))
    except Exception:
        pass  # Don't fail project creation if setup task creation fails

    return {
        "id": db_proj.id,
        "name": project_name,
        "path": str(project_path),
        "description": description,
        "tags": tag_list,
    }


@app.post("/projects/{project}/setup")
async def trigger_project_setup(project: str):
    """Re-run project setup (stack detection, process discovery, profile).

    Creates a task record for UI visibility and runs the setup in-process.
    """
    db_proj = project_repo.get(project)
    if not db_proj:
        raise HTTPException(status_code=404, detail=f"Project not found: {project}")

    task = _create_setup_task(project)
    # Broadcast so the task appears in the UI immediately
    await get_state_machine()._broadcast_state()
    # Run in-process (no worker needed for builtin tasks)
    asyncio.create_task(_run_project_setup(task.id, project, db_proj.path))
    return {"status": "started", "project": project, "task_id": task.id}


def _create_setup_task(project_name: str):
    """Create a task record for project setup (visible in UI)."""
    proj_id = resolve_project_id(project_name) or _ensure_project_in_db(project_name)
    task = task_repo.create(
        project_id=proj_id,
        description=f"Project setup: detect stack, discover processes, build profile",
        metadata={
            "provider": "builtin",
            "builtin_id": "project_setup",
            "recipe_name": "Project Setup",
        },
    )
    return task


async def _run_project_setup(task_id: str, project_name: str, project_path: str):
    """Run project setup in-process, updating the task record with progress."""
    from pathlib import Path
    from .process_discovery import detect_stack, discover_processes
    from .db.repositories import get_process_config_repo, get_project_repo
    from .db.models import ProcessConfig
    from .streaming import get_stream_manager

    stream_manager = get_stream_manager()
    lines: list[str] = []

    async def emit(msg: str):
        lines.append(msg)
        await stream_manager.emit_task_step(task_id, {"type": "text", "content": msg})

    # Mark as in-progress
    task_repo.db.execute("UPDATE tasks SET status = 'in_progress' WHERE id = ?", (task_id,))
    task_repo.db.commit()
    await get_state_machine()._broadcast_state()

    try:
        # Step 1: Detect stack
        await emit("Detecting project stack...")
        try:
            stack_info = await asyncio.to_thread(detect_stack, project_path)
            stack = stack_info.get("stack", [])
            await emit(f"Stack: {', '.join(stack) if stack else 'none detected'}")
            if stack_info.get("test_command"):
                await emit(f"Test command: {stack_info['test_command']}")
        except Exception as e:
            await emit(f"Stack detection failed: {e}")
            stack_info = {}

        # Step 2: Save profile to DB
        await emit("Saving project profile...")
        try:
            repo = get_project_repo()
            db_proj = repo.get(project_name)
            if db_proj:
                existing_config = db_proj.config or {}
                existing_config["profile"] = {
                    "stack": stack_info.get("stack", []),
                    "test_command": stack_info.get("test_command"),
                    "source_dir": stack_info.get("source_dir"),
                    "test_dir": stack_info.get("test_dir"),
                }
                db_proj.config = existing_config
                repo.update(db_proj)
                await emit("Profile saved")
        except Exception as e:
            await emit(f"Profile save failed: {e}")

        # Step 3: Discover processes
        await emit("Discovering processes...")
        try:
            from .ports import get_port_manager
            from .db.models import ActionKind as AK
            discovered = await asyncio.to_thread(discover_processes, project_name, project_path, True)
            if discovered:
                port_manager = get_port_manager()
                for proc in discovered:
                    cwd = str(Path(project_path) / proc.cwd) if proc.cwd else project_path
                    proc_kind = AK.COMMAND if proc.kind == "command" else AK.SERVICE
                    port = None
                    cmd = proc.command
                    if proc.default_port and proc_kind == AK.SERVICE:
                        port = port_manager.assign_port(project_name, proc.name, preferred=proc.default_port)
                        cmd = process_manager._adjust_command_port(proc.command, port)
                    process_manager.register(
                        project=project_name,
                        name=proc.name,
                        command=cmd,
                        cwd=cwd,
                        port=port,
                        kind=proc_kind,
                        description=proc.description,
                        discovered_by="setup",
                        force_update=True,
                    )
                await emit(f"Discovered {len(discovered)} process(es)")
                for proc in discovered:
                    await emit(f"  - {proc.name}: {proc.command}")
            else:
                await emit("No processes discovered")
        except Exception as e:
            await emit(f"Process discovery failed: {e}")

        # Mark completed
        await emit("Setup complete")
        output = "\n".join(lines)
        now = datetime.now().isoformat()
        task_repo.db.execute("""
            UPDATE tasks SET status = 'completed', completed_at = ?, output = ?, result = ?
            WHERE id = ?
        """, (now, output, "Success", task_id))
        task_repo.db.commit()

    except Exception as e:
        logger.error(f"Project setup failed for {project_name}: {e}")
        now = datetime.now().isoformat()
        task_repo.db.execute("""
            UPDATE tasks SET status = 'failed', completed_at = ?, error = ?
            WHERE id = ?
        """, (now, str(e), task_id))
        task_repo.db.commit()

    # Broadcast final state
    await get_state_machine()._broadcast_state()


class ScaffoldProjectRequest(BaseModel):
    name: str
    description: str
    path: str | None = None
    type: str | None = None
    backend: str | None = None
    frontend: str | None = None
    database: str | None = None
    deployment: str | None = None
    collection_id: str | None = None


class BootstrapProjectRequest(BaseModel):
    name: str
    description: str
    path: str | None = None
    collection_id: str | None = None
    # When true: OpenRouter/general LLM + templates scaffold structure (NOT coding agents).
    scaffold: bool = True


@app.post("/projects/bootstrap")
async def bootstrap_empty_project(req: BootstrapProjectRequest):
    """Create a project directory, optionally scaffold with general intelligence, register it.

    Scaffolding uses RDC's general LLM path (OpenRouter/cloud via ``llm_generate``)
    plus deterministic templates — not Codex/Claude coding-agent sessions.
    """
    from pathlib import Path as _Path
    if not req.name.strip() or "/" in req.name or "\\" in req.name:
        raise HTTPException(status_code=422, detail="Use a simple project name without path separators")
    name = req.name.strip()
    description = req.description.strip()
    if req.path:
        project_path = _Path(req.path).expanduser().resolve()
    else:
        from .config import Config
        loaded_config = Config.load()
        from .config import resolve_projects_dir
        projects_dir = loaded_config.projects_dir or os.environ.get("RDC_PROJECTS_DIR") or ""
        project_path = resolve_projects_dir(projects_dir) / name
    if project_path.exists() and any(project_path.iterdir()):
        raise HTTPException(status_code=400, detail=f"Directory is not empty: {project_path}")
    project_path.mkdir(parents=True, exist_ok=True)

    scaffold_meta: dict = {"scaffolded": False, "intelligence": None}
    if req.scaffold:
        from ..llm import analyze_project_description
        from ..scaffold import create_project as scaffold_project

        # General intelligence (OpenRouter/cloud) — not coding CLI agents.
        inferred = await asyncio.to_thread(analyze_project_description, description)
        if not isinstance(inferred, dict):
            inferred = {
                "type": "fullstack",
                "stack": {"backend": "fastapi", "frontend": "react"},
                "database": "sqlite",
                "deployment": "docker",
                "features": [],
            }
        inferred["description"] = description
        await asyncio.to_thread(
            scaffold_project,
            project_path,
            name,
            inferred,
            False,  # register handled below
            False,  # never install deps during bootstrap (host freeze risk)
        )
        scaffold_meta = {
            "scaffolded": True,
            "intelligence": "openrouter_or_cloud_llm",
            "inferred": {
                "type": inferred.get("type"),
                "stack": inferred.get("stack"),
                "database": inferred.get("database"),
            },
        }

    created = await create_project(CreateProjectRequest(
        path=str(project_path),
        name=name,
        description=description,
        collection_id=req.collection_id,
    ))
    if isinstance(created, dict):
        created["scaffold"] = scaffold_meta
    return created


@app.post("/projects/scaffold")
async def scaffold_new_project(req: ScaffoldProjectRequest):
    """Scaffold a new project from scratch."""
    from pathlib import Path as _Path
    from ..llm import analyze_project_description
    from ..scaffold import create_project as scaffold_project
    from .db.repositories import get_project_repo

    if get_project_repo().get(req.name):
        raise HTTPException(status_code=409, detail=f"Project already exists: {req.name}")

    if req.path:
        project_path = _Path(req.path).expanduser().resolve()
    else:
        # Use projects_dir from config, env, or default to ~/projects
        from .config import get_rdc_home, Config
        config = Config.load()
        from .config import resolve_projects_dir
        projects_dir = getattr(config, 'projects_dir', None) or os.environ.get("RDC_PROJECTS_DIR") or ""
        project_path = resolve_projects_dir(projects_dir) / req.name
        project_path.parent.mkdir(parents=True, exist_ok=True)
    
    if project_path.exists() and any(project_path.iterdir()):
        raise HTTPException(status_code=400, detail=f"Directory is not empty: {project_path}")

    # Infer config
    inferred = analyze_project_description(req.description)
    inferred["description"] = req.description
    
    if req.type: inferred["type"] = req.type
    if req.backend: inferred.setdefault("stack", {})["backend"] = req.backend
    if req.frontend: inferred.setdefault("stack", {})["frontend"] = req.frontend
    if req.database: inferred["database"] = req.database
    if req.deployment: inferred["deployment"] = req.deployment

    # Scaffold via templates + general LLM inference (not coding-agent CLIs).
    # Skip dep install here — callers can install later to avoid host freezes.
    result = scaffold_project(
        path=project_path,
        name=req.name,
        config=inferred,
        register=False,  # We'll register it below with collection_id
        install_deps=False,
    )

    # Register
    create_req = CreateProjectRequest(
        name=req.name,
        path=str(project_path),
        description=req.description,
        tags=[inferred.get("type", "backend")] + inferred.get("features", []),
        collection_id=req.collection_id
    )
    return await create_project(create_req)


@app.delete("/projects/{name}")
async def delete_project(name: str):
    """Remove a project from DB without deleting files on disk."""
    from .db.repositories import ProjectRepository

    repo = ProjectRepository()
    db_proj = repo.get(name)
    if not db_proj:
        raise HTTPException(status_code=404, detail=f"Project not found: {name}")

    repo.delete(db_proj.id)

    # Drop links from workstreams. The workstream itself stays unless the
    # client deletes a workstream that only belonged to this project.
    try:
        from .channel_manager import get_channel_manager
        cm = get_channel_manager()
        cm.db.execute(
            "DELETE FROM channel_projects WHERE project_id = ?",
            (db_proj.id,),
        )
        cm.db.commit()
    except Exception:
        pass

    # Stop processes and clear terminals
    try:
        from .processes import get_process_manager
        get_process_manager().remove_by_project(name)
    except Exception:
        pass
        
    try:
        from .terminal import get_terminal_manager
        get_terminal_manager().destroy_by_project(name)
    except Exception:
        pass
        
    event_repo.log("project.deleted", project=name, message=f"Project disconnected: {name}")


    return {"success": True, "message": f"Project {name} removed from tracking."}


@app.get("/projects/{name}")
async def get_project(name: str):
    from .config import resolve_project_kind

    db_proj = project_repo.get(name)
    if not db_proj:
        raise HTTPException(status_code=404, detail=f"Project not found: {name}")

    return {
        "name": db_proj.name,
        "path": db_proj.path,
        "description": db_proj.description,
        "tags": db_proj.tags,
        "kind": resolve_project_kind(db_proj.name, config=db_proj.config, project_path=db_proj.path),
        "config": db_proj.config or {},
        "collection_id": db_proj.collection_id or "general",
    }


@app.get("/projects/{name}/branches")
async def get_project_branches(name: str):
    """List local git branches and active worktrees for a project."""
    from .worktree import get_worktree_manager

    db_proj = project_repo.get(name)
    if not db_proj:
        raise HTTPException(status_code=404, detail=f"Project not found: {name}")

    path = Path(db_proj.path) if db_proj.path else None
    if not path or not path.is_dir():
        return {"is_git": False, "current_branch": "", "branches": [], "worktrees": []}

    wm = get_worktree_manager()
    is_git = wm.is_git_repo(path)
    if not is_git:
        return {"is_git": False, "current_branch": "", "branches": [], "worktrees": []}

    current = wm.get_current_branch(path)
    branches = wm.list_branches(path)
    worktrees = wm.list_worktrees(path)

    return {
        "is_git": True,
        "current_branch": current,
        "branches": branches,
        "worktrees": worktrees,
    }


@app.patch("/projects/{name}/config")
async def update_project_config(name: str, config: dict):
    """Update project configuration."""
    db_proj = project_repo.get(name)
    if not db_proj:
        raise HTTPException(status_code=404, detail=f"Project not found: {name}")

    existing_config = db_proj.config or {}
    existing_config.update(config)
    db_proj.config = existing_config
    project_repo.update(db_proj)

    event_repo.log("project.config_updated", project=name, message=f"Config updated: {list(config.keys())}")

    return {"success": True, "config": existing_config}


# =============================================================================
# Terminal presets (global, editable in frontend)
# =============================================================================

@app.get("/settings/terminal-presets")
async def get_terminal_presets():
    """Return the + menu. Each row is an agent in the same catalog."""
    from .agent_registry import terminal_menu

    return terminal_menu()


@app.patch("/settings/terminal-presets")
async def update_terminal_presets(presets: list[dict] = Body(...)):
    """Save the + menu. A command named here becomes a session agent."""
    from .agent_registry import save_terminal_menu

    return save_terminal_menu(presets)


# =============================================================================
# Collections
# =============================================================================

def _collection_out(c, project_count: int | None = None) -> dict:
    """JSON shape for a collection. archived_at is null while it is in the working set."""
    archived = getattr(c, "archived_at", None)
    payload = {
        "id": c.id,
        "name": c.name,
        "description": c.description,
        "sort_order": c.sort_order,
        "role": getattr(c, "role", "unsorted") or "unsorted",
        "default_agent_id": getattr(c, "default_agent_id", None),
        "archived_at": archived.isoformat() if archived else None,
    }
    if project_count is not None:
        payload["project_count"] = project_count
    return payload


@app.get("/collections")
async def list_collections(include_archived: bool = False):
    """List collections with project counts. Archived collections are omitted unless asked for."""
    from .db.repositories import get_collection_repo
    collection_repo = get_collection_repo()
    collections = collection_repo.list(include_archived=include_archived)
    counts = collection_repo.project_counts()
    return [_collection_out(c, counts.get(c.id, 0)) for c in collections]


class CreateCollectionRequest(BaseModel):
    name: str
    description: str | None = None
    role: str = "unsorted"  # unsorted, own, client, personal
    default_agent_id: str | None = None


@app.post("/collections")
async def create_collection(req: CreateCollectionRequest):
    """Create a new collection."""
    from .db.repositories import get_collection_repo
    from .db.models import Collection
    collection_repo = get_collection_repo()
    if collection_repo.get(req.name):
        raise HTTPException(status_code=409, detail=f"Collection already exists: {req.name}")
    if req.role not in ("unsorted", "own", "client", "personal"):
        raise HTTPException(status_code=422, detail=f"Invalid collection role: {req.role}")
    role = req.role
    default_agent = req.default_agent_id.strip() if req.default_agent_id else None
    if default_agent:
        from .agent_registry import list_registered_wrappers
        registered = {w.id for w in list_registered_wrappers(include_disabled=True)}
        if default_agent not in registered:
            raise HTTPException(status_code=422, detail=f"Agent wrapper '{default_agent}' not found in registry")
    try:
        coll = collection_repo.create(Collection(name=req.name, description=req.description, role=role, default_agent_id=default_agent))
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    return _collection_out(coll)


class UpdateCollectionRequest(BaseModel):
    name: str | None = None
    description: str | None = None
    sort_order: int | None = None
    role: str | None = None  # unsorted, own, client, personal
    default_agent_id: str | None = None


@app.patch("/collections/{collection_id}")
async def update_collection(collection_id: str, req: UpdateCollectionRequest):
    """Update a collection."""
    from .db.repositories import get_collection_repo
    collection_repo = get_collection_repo()
    coll = collection_repo.get(collection_id)
    if not coll:
        raise HTTPException(status_code=404, detail="Collection not found")
    if req.name is not None:
        coll.name = req.name
    if req.description is not None:
        coll.description = req.description
    if req.sort_order is not None:
        coll.sort_order = req.sort_order
    if req.role is not None:
        if req.role not in ("unsorted", "own", "client", "personal"):
            raise HTTPException(status_code=422, detail=f"Invalid collection role: {req.role}")
        if collection_id == "general":
            coll.role = "unsorted"
        else:
            coll.role = req.role
    if req.default_agent_id is not None:
        agent_id = req.default_agent_id.strip()
        if not agent_id:
            coll.default_agent_id = None
        else:
            from .agent_registry import list_registered_wrappers
            registered = {w.id for w in list_registered_wrappers(include_disabled=True)}
            if agent_id not in registered:
                raise HTTPException(status_code=422, detail=f"Agent wrapper '{agent_id}' not found in registry")
            coll.default_agent_id = agent_id
    try:
        coll = collection_repo.update(coll)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    return _collection_out(coll)


@app.post("/collections/{collection_id}/archive")
async def archive_collection(collection_id: str):
    """Hide a collection. Projects, workstreams, and the corpus stay where they are."""
    from .db.repositories import get_collection_repo
    collection_repo = get_collection_repo()
    if collection_id == "general":
        raise HTTPException(status_code=400, detail="Cannot archive the Unclassified collection")
    try:
        coll = collection_repo.archive(collection_id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    if not coll:
        raise HTTPException(status_code=404, detail="Collection not found")
    return _collection_out(coll)


@app.post("/collections/{collection_id}/unarchive")
async def unarchive_collection(collection_id: str):
    """Put an archived collection back in the working set."""
    from .db.repositories import get_collection_repo
    collection_repo = get_collection_repo()
    coll = collection_repo.unarchive(collection_id)
    if not coll:
        raise HTTPException(status_code=404, detail="Collection not found")
    return _collection_out(coll)


def _repair_channel_collection(db, channel_id: str, channel_coll: str | None, remaining_projects: list[dict]) -> str:
    """Repairs a channel's collection_id based on remaining projects."""
    colls = [(p["collection_id"] or "general") for p in remaining_projects]
    if len(set(colls)) == 1:
        target_id = colls[0]
        db.execute("UPDATE channels SET collection_id = ? WHERE id = ?", (target_id, channel_id))
        return target_id

    current_coll = channel_coll or "general"
    if current_coll in colls:
        target_id = current_coll
        for p in remaining_projects:
            if (p["collection_id"] or "general") != target_id:
                db.execute("DELETE FROM channel_projects WHERE channel_id = ? AND project_id = ?", (channel_id, p["id"]))
        db.execute("UPDATE channels SET collection_id = ? WHERE id = ?", (target_id, channel_id))
        return target_id

    from collections import Counter
    counts = Counter(colls)
    sorted_colls = sorted(counts.keys(), key=lambda c: (-counts[c], c))
    target_id = sorted_colls[0]
    for p in remaining_projects:
        if (p["collection_id"] or "general") != target_id:
            db.execute("DELETE FROM channel_projects WHERE channel_id = ? AND project_id = ?", (channel_id, p["id"]))
    db.execute("UPDATE channels SET collection_id = ? WHERE id = ?", (target_id, channel_id))
    return target_id


@app.delete("/collections/{collection_id}")
async def delete_collection(collection_id: str):
    """Delete a collection. Cannot delete 'general'. Moves orphan projects to 'general'."""
    from .db.repositories import get_collection_repo, get_project_repo
    from .db.connection import get_db_manager
    collection_repo = get_collection_repo()
    if collection_id == "general":
        raise HTTPException(status_code=400, detail="Cannot delete the Unclassified collection")
    if not collection_repo.get(collection_id):
        raise HTTPException(status_code=404, detail="Collection not found")

    project_repo = get_project_repo()
    db = get_db_manager().get_connection("rdc")
    proj_rows = db.execute("SELECT name FROM projects WHERE collection_id = ?", (collection_id,)).fetchall()
    for p_row in proj_rows:
        await move_project(p_row["name"], MoveProjectRequest(collection_id="general"))

    with get_db_manager().transaction("rdc") as tx_db:
        ch_rows = tx_db.execute(
            "SELECT id, type, collection_id FROM channels WHERE collection_id = ?",
            (collection_id,),
        ).fetchall()
        for ch in ch_rows:
            ch_id = ch["id"]
            linked_rows = tx_db.execute(
                """SELECT p.id, p.collection_id FROM projects p
                   JOIN channel_projects cp ON cp.project_id = p.id
                   WHERE cp.channel_id = ?""",
                (ch_id,),
            ).fetchall()
            if linked_rows:
                linked = [{"id": r["id"], "collection_id": r["collection_id"]} for r in linked_rows]
                _repair_channel_collection(tx_db, ch_id, ch["collection_id"], linked)
            else:
                tx_db.execute("UPDATE channels SET collection_id = 'general' WHERE id = ?", (ch_id,))

        tx_db.execute("DELETE FROM collections WHERE id = ?", (collection_id,))

    from .config import Config
    cfg = Config.load()
    if cfg.knowledge.enabled:
        from .knowledge_bridge import quarantine_corpus
        quarantine_corpus(collection_id)

    return {"deleted": True}


class IngestKnowledgeNoteRequest(BaseModel):
    title: str
    text: str
    project: str | None = None
    pillar: str | None = None
    entity: str | None = None
    stance: str | None = None
    topic: str | None = None
    scope: str = "project"


@app.post("/collections/{collection_id}/knowledge/notes")
async def ingest_knowledge_note(collection_id: str, req: IngestKnowledgeNoteRequest):
    """Ingest a markdown/text note into the collection corpus."""
    from .db.repositories import get_collection_repo, get_project_repo
    coll = get_collection_repo().get(collection_id)
    if not coll:
        raise HTTPException(status_code=404, detail="Collection not found")

    try:
        req.text.encode("utf-8").decode("utf-8")
    except UnicodeError:
        raise HTTPException(status_code=400, detail="Invalid UTF-8 text")

    proj_uuid = ""
    if req.project:
        p_rec = get_project_repo().get(req.project)
        if p_rec:
            proj_uuid = p_rec.id

    from .knowledge_bridge import (
        ingest_knowledge_note as bridge_ingest,
        KnowledgeDisabledError,
        RejectedWrite,
    )
    try:
        return bridge_ingest(
            collection_id,
            title=req.title,
            text=req.text,
            project=req.project,
            project_id=proj_uuid,
            pillar=req.pillar,
            entity=req.entity,
            stance=req.stance,
            topic=req.topic,
            scope=req.scope,
        )
    except KnowledgeDisabledError:
        raise HTTPException(status_code=400, detail="knowledge_disabled")
    except RejectedWrite as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Ingestion failed: {type(exc).__name__}")


class CompileKnowledgeClaimRequest(BaseModel):
    statement: str
    pillar: str = "fact"
    entity: str | None = None
    stance: str | None = None
    topic: str | None = None
    scope: str = "project"
    project: str | None = None
    provenance: list[str] | None = None


@app.post("/collections/{collection_id}/knowledge/compile")
async def compile_knowledge_claim_endpoint(collection_id: str, req: CompileKnowledgeClaimRequest):
    """Evaluate and compile a fact, operator view, stakeholder view, or agent hypothesis into collection state."""
    from .db.repositories import get_collection_repo, get_project_repo
    coll = get_collection_repo().get(collection_id)
    if not coll:
        raise HTTPException(status_code=404, detail="Collection not found")

    proj_uuid = ""
    if req.project:
        p_rec = get_project_repo().get(req.project)
        if p_rec:
            proj_uuid = p_rec.id

    from .knowledge_bridge import (
        compile_knowledge_claim as bridge_compile,
        KnowledgeDisabledError,
        RejectedWrite,
    )
    try:
        return bridge_compile(
            collection_id,
            statement=req.statement,
            pillar=req.pillar,
            entity=req.entity,
            stance=req.stance,
            topic=req.topic,
            scope=req.scope,
            project=req.project,
            project_id=proj_uuid,
            provenance=req.provenance,
        )
    except KnowledgeDisabledError:
        raise HTTPException(status_code=400, detail="knowledge_disabled")
    except RejectedWrite as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Compile claim failed: {type(exc).__name__}")


@app.get("/collections/{collection_id}/knowledge/state")
async def get_compiled_knowledge_state_endpoint(
    collection_id: str,
    project: str | None = None,
    pillar: str | None = None,
    entity: str | None = None,
    include_commons: bool = True,
):
    """Retrieve the current compiled knowledge view (facts, operator views, stakeholder views, hypotheses)."""
    from .db.repositories import get_collection_repo
    coll = get_collection_repo().get(collection_id)
    if not coll:
        raise HTTPException(status_code=404, detail="Collection not found")

    from .knowledge_bridge import (
        get_compiled_knowledge_state as bridge_get_state,
        KnowledgeDisabledError,
    )
    try:
        return bridge_get_state(
            collection_id,
            project=project,
            pillar=pillar,
            entity=entity,
            include_commons=include_commons,
        )
    except KnowledgeDisabledError:
        raise HTTPException(status_code=400, detail="knowledge_disabled")
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Read compiled state failed: {type(exc).__name__}")


@app.get("/collections/{collection_id}/knowledge/digest")
async def get_knowledge_digest_endpoint(
    collection_id: str,
    project: str | None = None,
    include_commons: bool = True,
):
    """Retrieve a structured digest of Proven Patterns, Perspective Clashes, Dead Ends, and Open Hypotheses."""
    from .db.repositories import get_collection_repo
    coll = get_collection_repo().get(collection_id)
    if not coll:
        raise HTTPException(status_code=404, detail="Collection not found")

    from .knowledge_bridge import (
        get_knowledge_digest as bridge_get_digest,
        KnowledgeDisabledError,
    )
    try:
        return bridge_get_digest(
            collection_id,
            project=project,
            include_commons=include_commons,
        )
    except KnowledgeDisabledError:
        raise HTTPException(status_code=400, detail="knowledge_disabled")
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Read knowledge digest failed: {type(exc).__name__}")


class ProposeKnowledgeRuleRequest(BaseModel):
    slug: str
    title: str
    body: str
    project: str | None = None


@app.post("/collections/{collection_id}/knowledge/rules")
async def propose_knowledge_rule(collection_id: str, req: ProposeKnowledgeRuleRequest):
    """Propose a rule into the collection corpus (kind: rule, confirmed: false)."""
    from .db.repositories import get_collection_repo, get_project_repo
    coll = get_collection_repo().get(collection_id)
    if not coll:
        raise HTTPException(status_code=404, detail="Collection not found")

    proj_uuid = ""
    if req.project:
        p_rec = get_project_repo().get(req.project)
        if p_rec:
            proj_uuid = p_rec.id

    from .knowledge_bridge import (
        propose_knowledge_rule as bridge_propose,
        KnowledgeDisabledError,
        RejectedWrite,
    )
    try:
        return bridge_propose(
            collection_id,
            slug=req.slug,
            title=req.title,
            body=req.body,
            project=req.project,
            project_id=proj_uuid,
        )
    except KnowledgeDisabledError:
        raise HTTPException(status_code=400, detail="knowledge_disabled")
    except RejectedWrite as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Propose rule failed: {type(exc).__name__}")


class ConfirmKnowledgeRuleRequest(BaseModel):
    relpath: str
    confirmed_by: str


@app.post("/collections/{collection_id}/knowledge/rules/confirm")
async def confirm_knowledge_rule(collection_id: str, req: ConfirmKnowledgeRuleRequest):
    """Confirm a proposed rule in the collection corpus."""
    from .db.repositories import get_collection_repo
    coll = get_collection_repo().get(collection_id)
    if not coll:
        raise HTTPException(status_code=404, detail="Collection not found")

    from .knowledge_bridge import (
        confirm_knowledge_rule as bridge_confirm,
        KnowledgeDisabledError,
        RejectedWrite,
        MissingPage,
    )
    try:
        return bridge_confirm(
            collection_id,
            req.relpath,
            confirmed_by=req.confirmed_by,
        )
    except KnowledgeDisabledError:
        raise HTTPException(status_code=400, detail="knowledge_disabled")
    except RejectedWrite as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except MissingPage:
        raise HTTPException(status_code=404, detail="Rule page not found")
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Confirm rule failed: {type(exc).__name__}")


class MoveProjectRequest(BaseModel):
    collection_id: str


@app.post("/projects/{name}/move")
async def move_project(name: str, req: MoveProjectRequest):
    """Move a project to a different collection."""
    from .db.repositories import get_collection_repo, get_project_repo
    from .db.connection import get_db_manager
    project_repo = get_project_repo()
    db_proj = project_repo.get(name)
    if not db_proj:
        raise HTTPException(status_code=404, detail=f"Project not found: {name}")
    collection_repo = get_collection_repo()
    dest = collection_repo.get(req.collection_id)
    if not dest:
        raise HTTPException(status_code=404, detail=f"Collection not found: {req.collection_id}")

    dest_id = dest.id
    channels_moved: list[str] = []
    links_dropped: list[str] = []
    repaired: list[str] = []
    session_dest: dict[str, str] = {}

    with get_db_manager().transaction("rdc") as db:
        ch_rows = db.execute(
            """SELECT c.id, c.type, c.collection_id FROM channels c
               JOIN channel_projects cp ON c.id = cp.channel_id
               WHERE cp.project_id = ?""",
            (db_proj.id,),
        ).fetchall()
        for ch in ch_rows:
            ch_id = ch["id"]
            ch_type = ch["type"]
            if ch_type == "system" or ch_id == "ch-system":
                db.execute("DELETE FROM channel_projects WHERE channel_id = ? AND project_id = ?", (ch_id, db_proj.id))
                continue

            repaired.append(ch_id)
            other_rows = db.execute(
                """SELECT p.id, p.collection_id FROM projects p
                   JOIN channel_projects cp ON cp.project_id = p.id
                   WHERE cp.channel_id = ? AND p.id != ?""",
                (ch_id, db_proj.id),
            ).fetchall()
            others = [{"id": r["id"], "collection_id": r["collection_id"]} for r in other_rows]
            if not others:
                db.execute("UPDATE channels SET collection_id = ? WHERE id = ?", (dest_id, ch_id))
                channels_moved.append(ch_id)
            else:
                db.execute("DELETE FROM channel_projects WHERE channel_id = ? AND project_id = ?", (ch_id, db_proj.id))
                links_dropped.append(ch_id)
                _repair_channel_collection(db, ch_id, ch["collection_id"], others)

        session_ch_rows = db.execute(
            "SELECT DISTINCT channel_id FROM sessions WHERE project IN (?, ?) AND channel_id IS NOT NULL",
            (db_proj.name, db_proj.id),
        ).fetchall()
        for s_row in session_ch_rows:
            s_ch_id = s_row["channel_id"]
            if not s_ch_id or s_ch_id == "ch-system" or s_ch_id in repaired:
                continue
            ch_info = db.execute("SELECT id, type, collection_id FROM channels WHERE id = ?", (s_ch_id,)).fetchone()
            if not ch_info or ch_info["id"] == "ch-system" or ch_info["type"] == "system":
                continue

            linked_rows = db.execute(
                """SELECT p.id, p.collection_id FROM projects p
                   JOIN channel_projects cp ON cp.project_id = p.id
                   WHERE cp.channel_id = ?""",
                (s_ch_id,),
            ).fetchall()
            if not linked_rows:
                continue
            linked = [{"id": r["id"], "collection_id": r["collection_id"]} for r in linked_rows]
            session_dest[s_ch_id] = _repair_channel_collection(db, s_ch_id, ch_info["collection_id"], linked)

        if db_proj.collection_id != dest_id:
            db.execute(
                "UPDATE projects SET collection_id = ?, updated_at = ? WHERE id = ?",
                (dest_id, datetime.now().isoformat(), db_proj.id),
            )

    knowledge_warning = None
    from .config import Config
    cfg = Config.load()
    if cfg.knowledge.enabled:
        from .knowledge_bridge import (
            move_pages,
            reconcile_workstream_page,
            pending_workstream_ids,
            remember_pending_workstream,
            forget_pending_workstream,
        )
        try:
            move_pages(db_proj.id, dest_id)
        except Exception:
            knowledge_warning = "pages_not_moved"

        # repaired and pending reconcile to the post-commit row
        pending = pending_workstream_ids(db_proj.id)
        reconcile_targets = list(repaired)
        for pid in pending:
            if pid not in reconcile_targets:
                reconcile_targets.append(pid)

        from .channel_manager import get_channel_manager
        ch_mgr = get_channel_manager()
        for ch_id in reconcile_targets:
            ch_obj = ch_mgr.get_channel(ch_id)
            if not ch_obj or ch_obj.id == "ch-system" or ch_obj.type == "system":
                forget_pending_workstream(db_proj.id, ch_id)
                continue
            current_coll = ch_obj.collection_id or "general"
            try:
                if reconcile_workstream_page(ch_id, current_coll):
                    forget_pending_workstream(db_proj.id, ch_id)
                else:
                    remember_pending_workstream(db_proj.id, ch_id)
                    knowledge_warning = "pages_not_moved"
            except Exception:
                remember_pending_workstream(db_proj.id, ch_id)
                knowledge_warning = "pages_not_moved"

        # session-only: the page follows the id repair stored, which is the committed row
        for ch_id, stored in session_dest.items():
            try:
                if reconcile_workstream_page(ch_id, stored):
                    forget_pending_workstream(db_proj.id, ch_id)
                else:
                    remember_pending_workstream(db_proj.id, ch_id)
                    knowledge_warning = "pages_not_moved"
            except Exception:
                remember_pending_workstream(db_proj.id, ch_id)
                knowledge_warning = "pages_not_moved"

    return {
        "success": True,
        "project": db_proj.name,
        "collection_id": dest_id,
        "channels_moved": channels_moved,
        "links_dropped": links_dropped,
        "knowledge_warning": knowledge_warning,
    }


class UpdateProjectRequest(BaseModel):
    name: str | None = None
    description: str | None = None
    path: str | None = None
    kind: str | None = None


@app.patch("/projects/{name}")
async def update_project_metadata(name: str, req: UpdateProjectRequest):
    """Update project metadata (name, description, path, kind)."""
    from .config import normalize_project_kind, resolve_project_kind, write_project_kind_to_yaml

    db_proj = project_repo.get(name)
    if not db_proj:
        raise HTTPException(status_code=404, detail=f"Project not found: {name}")

    if req.name is not None and req.name != name:
        if project_repo.get(req.name):
            raise HTTPException(status_code=409, detail=f"Project name already in use: {req.name}")
        db_proj.name = req.name
    if req.description is not None:
        db_proj.description = req.description
    if req.path is not None:
        db_proj.path = str(Path(req.path).expanduser().resolve())
    if req.kind is not None:
        norm_kind = normalize_project_kind(req.kind)
        cfg = dict(db_proj.config or {})
        cfg["kind"] = norm_kind
        db_proj.config = cfg
        write_project_kind_to_yaml(db_proj.name, norm_kind)
    project_repo.update(db_proj)

    event_repo.log("project.updated", project=db_proj.name, message="Project metadata updated")

    return {
        "name": db_proj.name,
        "path": db_proj.path,
        "description": db_proj.description,
        "kind": resolve_project_kind(db_proj.name, config=db_proj.config, project_path=db_proj.path),
    }


@app.get("/projects/{name}/actions")
async def get_project_processes(name: str):
    """Get process configs for a project."""
    from .db.repositories import get_process_config_repo

    proj_uuid = resolve_project_id(name) or _ensure_project_in_db(name)
    if not proj_uuid:
        raise HTTPException(status_code=404, detail=f"Project not found: {name}")

    configs = get_process_config_repo().list(proj_uuid)
    return [
        {
            "name": cfg.name,
            "command": cfg.command,
            "cwd": cfg.cwd,
            "port": cfg.port,
            "description": cfg.description,
            "discovered_by": cfg.discovered_by,
            "kind": cfg.kind.value if hasattr(cfg.kind, 'value') else cfg.kind,
        }
        for cfg in configs
    ]


class ProcessConfigItem(BaseModel):
    name: str
    command: str
    cwd: str | None = None
    port: int | None = None
    description: str | None = None
    discovered_by: str | None = "manual"
    kind: str = "service"


@app.put("/projects/{name}/actions")
async def save_project_processes(name: str, processes: list[ProcessConfigItem]):
    """Save manual process overrides for a project (single source of truth for actions + ports)."""
    from .db.repositories import get_process_config_repo
    from .db.models import ActionKind as AK
    from .processes import get_process_manager
    from .ports import get_port_manager

    proj_uuid = resolve_project_id(name) or _ensure_project_in_db(name)
    if not proj_uuid:
        raise HTTPException(status_code=404, detail=f"Project not found: {name}")

    pm = get_process_manager()
    port_manager = get_port_manager()
    process_config_repo = get_process_config_repo()

    # Snapshot previous port/command per action so port changes sync cleanly into commands
    previous_by_name = {existing.name: existing for existing in pm.list(project=name)}

    # Stop & remove actions that were deleted from the submitted list
    kept_names = {proc.name for proc in processes}
    for existing in list(pm.list(project=name)):
        if existing.name not in kept_names:
            if existing.status.value == "running":
                try:
                    pm.stop(existing.id)
                except Exception:
                    pass
            pm._processes.pop(existing.id, None)
            port_manager.release_port(name, existing.name)

    # Clear old DB rows for this project, then register each action once with canonical ID
    process_config_repo.delete_by_project(proj_uuid)

    db_proj = project_repo.get(name)
    project_path = db_proj.path if db_proj else ""

    for proc in processes:
        cwd = str(Path(project_path) / proc.cwd) if proc.cwd else project_path
        prev = previous_by_name.get(proc.name)
        command = proc.command
        port = proc.port or None
        if port:
            # Keep port_assignments synced to the exact port the user saved
            port_manager._repo.upsert(proj_uuid, proc.name, port)
            # If the user changed the port without manually rewriting the command, update the port flag too
            if prev and prev.port != port and prev.command == proc.command:
                command = pm._update_command_port(command, prev.port, port)
        else:
            port_manager.release_port(name, proc.name)

        proc_kind = AK.COMMAND if proc.kind == "command" else AK.SERVICE
        state = pm.register(
            project=name,
            name=proc.name,
            command=command,
            cwd=cwd,
            port=port,
            kind=proc_kind,
            force_update=True,
        )
        state.description = proc.description
        state.discovered_by = proc.discovered_by or "manual"
        pm._repo.upsert(state)

    try:
        get_state_machine()._broadcast_state_sync()
    except Exception:
        pass

    event_repo.log("project.processes_updated", project=name, message=f"Saved {len(processes)} manual processes")

    return {"success": True, "count": len(processes)}


# =============================================================================
# Activity Log (SQLite event_repo — persistent across restarts)
# =============================================================================

@app.get("/activity")
async def get_activity(limit: int = 30, project: str | None = None, before: str | None = None):
    """Get recent activity from the persistent event log.

    Use `before` (ISO timestamp) for pagination — returns events older than that timestamp.
    """
    from .db.repositories import resolve_project_id

    project_id = resolve_project_id(project) if project else None
    before_dt = datetime.fromisoformat(before) if before else None
    events = event_repo.query(project_id=project_id, before=before_dt, limit=limit)

    return [
        {
            "type": e.type,
            "timestamp": e.timestamp.isoformat(),
            "project": e.project or "",
            "message": e.message or e.type,
            "level": e.level.value if hasattr(e.level, 'value') else str(e.level),
        }
        for e in events
    ]


# =============================================================================
# Events History
# =============================================================================

@app.get("/events")
async def list_events(limit: int = 50, event_type: str | None = None):
    """Get recent events."""
    type_filter = EventType(event_type) if event_type else None
    events = event_bus.get_history(limit=limit, event_type=type_filter)
    
    return [
        {
            "type": e.type.value,
            "timestamp": e.timestamp.isoformat(),
            "project": e.project,
            "data": e.data,
        }
        for e in events
    ]


# Token management endpoints

class CreateTokenRequest(BaseModel):
    name: str
    role: str = "operator"
    expires_in_days: int | None = None


@app.get("/tokens")
async def list_tokens(request: Request):
    """List all API tokens (admin only)."""
    tokens = auth_manager.list_tokens()
    return [
        {
            "id": t.id,
            "name": t.name,
            "role": t.role.value,
            "created_at": t.created_at.isoformat(),
            "expires_at": t.expires_at.isoformat() if t.expires_at else None,
            "last_used_at": t.last_used_at.isoformat() if t.last_used_at else None,
            "revoked": t.revoked,
        }
        for t in tokens
    ]


@app.post("/tokens")
async def create_token(req: CreateTokenRequest, request: Request):
    """Create a new API token (admin only)."""
    token_info = getattr(request.state, "token_info", None)
    
    try:
        role = Role(req.role)
    except ValueError:
        raise HTTPException(status_code=400, detail=f"Invalid role: {req.role}")
    
    plain_token, info = auth_manager.create_token(
        name=req.name,
        role=role,
        expires_in_days=req.expires_in_days,
        created_by=token_info.id if token_info else None,
    )
    
    audit(
        AuditAction.AUTH_TOKEN_CREATED,
        actor_type="user" if token_info else "system",
        actor_id=token_info.id if token_info else None,
        resource_type="token",
        resource_id=info.id,
        channel="api",
        metadata={"name": info.name, "role": info.role.value},
    )
    
    return {
        "token": plain_token,
        "id": info.id,
        "name": info.name,
        "role": info.role.value,
        "expires_at": info.expires_at.isoformat() if info.expires_at else None,
    }


@app.delete("/tokens/{token_id}")
async def revoke_token(token_id: str, request: Request):
    """Revoke an API token (admin only)."""
    token_info = getattr(request.state, "token_info", None)
    
    success = auth_manager.revoke_token(token_id)
    if not success:
        raise HTTPException(status_code=404, detail="Token not found")
    
    audit(
        AuditAction.AUTH_TOKEN_REVOKED,
        actor_type="user" if token_info else "system",
        actor_id=token_info.id if token_info else None,
        resource_type="token",
        resource_id=token_id,
        channel="api",
    )
    
    return {"success": True}


# Orchestrator endpoints

@app.get("/orchestrator/status")
async def orchestrator_status():
    """Get orchestrator status and stats."""
    if not orchestrator:
        return {"running": False, "error": "Orchestrator not initialized"}
    return orchestrator.get_stats()


@app.post("/orchestrator/start")
async def orchestrator_start():
    """Start the orchestrator."""
    if not orchestrator:
        raise HTTPException(status_code=500, detail="Orchestrator not initialized")
    
    await orchestrator.start()
    return {"success": True, "message": "Orchestrator started"}


@app.post("/orchestrator/stop")
async def orchestrator_stop():
    """Stop the orchestrator."""
    if not orchestrator:
        raise HTTPException(status_code=500, detail="Orchestrator not initialized")
    
    await orchestrator.stop()
    return {"success": True, "message": "Orchestrator stopped"}


# Audit log endpoint

@app.get("/audit")
async def get_audit_logs(
    request: Request,
    action: str | None = None,
    since: str | None = None,
    limit: int = 100,
):
    """Get audit logs (admin only)."""
    from datetime import datetime
    
    since_dt = None
    if since:
        try:
            since_dt = datetime.fromisoformat(since)
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid date format")
    
    logger = get_audit_logger()
    entries = logger.query(action=action, since=since_dt, limit=limit)
    
    return [
        {
            "id": e.id,
            "timestamp": e.timestamp.isoformat(),
            "actor_type": e.actor_type,
            "actor_id": e.actor_id,
            "action": e.action,
            "resource_type": e.resource_type,
            "resource_id": e.resource_id,
            "status": e.status,
            "error": e.error,
            "metadata": e.metadata,
        }
        for e in entries
    ]


# =============================================================================
# Admin / System Endpoints
# =============================================================================

@app.get("/admin/logs")
async def get_server_logs(lines: int = 200):
    """Get RDC server logs."""
    import subprocess
    from pathlib import Path
    
    log_file = get_rdc_home() / "logs" / "server.log"

    if not log_file.exists():
        return {"logs": "No log file found"}
    
    try:
        # Use tail for efficiency
        result = subprocess.run(
            ["tail", "-n", str(lines), str(log_file)],
            capture_output=True,
            text=True,
            timeout=5
        )
        return {"logs": result.stdout}
    except Exception as e:
        return {"logs": f"Error reading logs: {e}"}


@app.get("/admin/status")
async def get_server_status():
    """Get RDC server status and stats."""
    import psutil
    
    process = psutil.Process(os.getpid())
    
    return {
        "pid": os.getpid(),
        "uptime_seconds": int(time.time() - process.create_time()),
        "memory_mb": round(process.memory_info().rss / 1024 / 1024, 1),
        "cpu_percent": process.cpu_percent(),
        "agents_active": len([a for a in agent_manager.list() if a.status == "running"]),
        "processes_running": len([p for p in process_manager.list() if p.status.value == "running"]),
        "tasks_pending": len([t for t in task_repo.list() if t.status.value == "pending"]),
        "tasks_in_progress": len([t for t in task_repo.list() if t.status.value == "in_progress"]),
    }


def _is_reloader_active() -> bool:
    """Return True when this uvicorn process is supervised by a --reload watcher."""
    if os.environ.get("RDC_RELOAD_ENABLED") == "1":
        return True
    if "--reload" in sys.argv:
        return True
    try:
        import psutil
        parent = psutil.Process(os.getppid())
        parent_cmd = " ".join(parent.cmdline())
        if "--reload" in parent_cmd or "reload-trigger" in parent_cmd:
            return True
    except Exception:
        pass
    return False


def _spawn_detached_self_restart() -> None:
    """Gracefully terminate this non-reloading uvicorn process and relaunch with --reload."""
    import subprocess

    rdc_home = get_rdc_home()
    trigger_dir = rdc_home / "reload-trigger"
    trigger_dir.mkdir(parents=True, exist_ok=True)
    log_path = rdc_home / "logs" / "server.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    pid_path = rdc_home / "server.pid"

    def _argv_opt(flag: str, default: str | None = None) -> str | None:
        if flag in sys.argv:
            idx = sys.argv.index(flag)
            if idx + 1 < len(sys.argv):
                return sys.argv[idx + 1]
        return default

    cfg = Config.load()
    host = _argv_opt("--host", cfg.server.host or "127.0.0.1") or "127.0.0.1"
    port = _argv_opt("--port", str(cfg.server.port or 8420)) or "8420"
    ssl_cert = _argv_opt("--ssl-certfile")
    ssl_key = _argv_opt("--ssl-keyfile")

    new_cmd = [
        sys.executable, "-m", "uvicorn",
        "remote_dev_ctrl.server.app:app",
        "--host", host,
        "--port", str(port),
        "--reload",
        "--reload-dir", str(trigger_dir),
        "--timeout-graceful-shutdown", "5",
    ]
    if os.environ.get("RDC_TRUST_PROXY") != "1":
        new_cmd.append("--no-proxy-headers")
    if ssl_cert and ssl_key:
        new_cmd.extend(["--ssl-certfile", ssl_cert, "--ssl-keyfile", ssl_key])

    helper = (
        "import json, os, signal, subprocess, sys, time; "
        "old_pid, log_path, pid_path, cmd_json = int(sys.argv[1]), sys.argv[2], sys.argv[3], sys.argv[4]; "
        "cmd = json.loads(cmd_json); "
        "time.sleep(0.35); "
        "try:\n"
        "  os.kill(old_pid, signal.SIGTERM)\n"
        "except ProcessLookupError:\n"
        "  pass\n"
        "for _ in range(50):\n"
        "  try:\n"
        "    os.kill(old_pid, 0)\n"
        "    time.sleep(0.1)\n"
        "  except ProcessLookupError:\n"
        "    break\n"
        "else:\n"
        "  try:\n"
        "    os.kill(old_pid, signal.SIGKILL)\n"
        "    time.sleep(0.3)\n"
        "  except ProcessLookupError:\n"
        "    pass\n"
        "env = os.environ.copy(); env['RDC_RELOAD_ENABLED'] = '1'; "
        "f = open(log_path, 'a'); "
        "p = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=f, stderr=subprocess.STDOUT, start_new_session=True, env=env); "
        "open(pid_path, 'w').write(str(p.pid))"
    )
    subprocess.Popen(
        [sys.executable, "-c", helper, str(os.getpid()), str(log_path), str(pid_path), json.dumps(new_cmd)],
        start_new_session=True,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def trigger_server_restart() -> str:
    """Trigger a real server restart whether running under --reload or standalone."""
    _shutdown_event.set()
    trigger_dir = get_rdc_home() / "reload-trigger"
    trigger_dir.mkdir(parents=True, exist_ok=True)
    if _is_reloader_active():
        # File must end in .py — uvicorn's watchfiles filter only watches *.py
        (trigger_dir / "restart.py").write_text(f"# {datetime.now().isoformat()}")
        return "reload"
    _spawn_detached_self_restart()
    return "respawn"


@app.post("/admin/restart")
async def restart_server():
    """Trigger a graceful server reload (or full respawn if not running with --reload)."""
    event_repo.log("server.restart", message="Server reload triggered via dashboard")

    # Rebuild frontend off the event loop if the source directory exists
    frontend_dir = Path(__file__).resolve().parent.parent.parent.parent / "frontend"
    if (frontend_dir / "package.json").exists():
        import shutil
        import subprocess

        def _rebuild_frontend() -> None:
            use_pnpm = (frontend_dir / "pnpm-lock.yaml").exists()
            bin_name = "pnpm" if use_pnpm else "npm"
            bin_path = shutil.which(bin_name)
            if not bin_path:
                for candidate in (f"/opt/homebrew/bin/{bin_name}", f"/usr/local/bin/{bin_name}"):
                    if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
                        bin_path = candidate
                        break
            if not bin_path and use_pnpm:
                bin_path = shutil.which("npm") or "/opt/homebrew/bin/npm"
            if not bin_path:
                return
            subprocess.run(
                [bin_path, "run", "build"],
                cwd=str(frontend_dir),
                capture_output=True,
                timeout=60,
            )

        try:
            await asyncio.to_thread(_rebuild_frontend)
        except Exception:
            pass  # non-fatal — server still restarts with existing assets

    mode = "reload" if _is_reloader_active() else "respawn"
    # Delay the actual reload/respawn slightly so this HTTP response flushes cleanly to the client
    # before watchfiles/uvicorn tears down the connection.
    try:
        asyncio.get_running_loop().call_later(0.35, trigger_server_restart)
    except RuntimeError:
        trigger_server_restart()
    return {"success": True, "mode": mode, "message": "Server restarting..."}


# =============================================================================
# Caddy proxy management
# =============================================================================

@app.get("/caddy/status")
async def caddy_status():
    """Get Caddy proxy status and active routes."""
    from .caddy import get_caddy_manager
    cm = get_caddy_manager()
    if cm is None:
        return {"enabled": False, "running": False, "routes": []}
    return {
        "enabled": True,
        "running": cm._process is not None and cm._process.poll() is None,
        "available": cm.available,
        "base_domain": cm._config.base_domain,
        "listen_port": cm._config.listen_port,
        "routes": cm.list_routes(),
    }


@app.get("/remote/status")
async def remote_connectivity_status():
    """Get unified remote connectivity status (Tailscale Serve, Cloudflare+Caddy, LAN)."""
    from .remote import get_remote_status
    return get_remote_status()


@app.get("/config/caddy")
async def get_caddy_config():
    """Get Caddy configuration from config.yml."""
    from .config import Config, CaddyConfig
    cfg = Config.load()
    return {"config": cfg.caddy.model_dump()}


@app.patch("/config/caddy")
async def update_caddy_config(request: Request):
    """Update Caddy configuration in config.yml."""
    from .config import Config, CaddyConfig
    body = await request.json()
    cfg = Config.load()
    updated = cfg.caddy.model_copy(update=body)
    cfg.caddy = updated
    cfg.save()
    return {"success": True, "config": updated.model_dump()}


@app.post("/caddy/restart")
async def caddy_restart():
    """Restart Caddy (or start it for the first time) and re-add all process routes."""
    global caddy_manager
    from .config import Config
    from .caddy import CaddyManager, get_caddy_manager, set_caddy_manager, sanitize_subdomain

    cm = get_caddy_manager()

    # If Caddy wasn't initialized at startup, create it now from current config
    if cm is None:
        cfg = Config.load()
        if not cfg.caddy.enabled:
            raise HTTPException(400, "Caddy not enabled in config")
        cm = CaddyManager(cfg.caddy)
        set_caddy_manager(cm)
        caddy_manager = cm

    await cm.stop()
    if not await cm.start():
        raise HTTPException(500, "Caddy failed to start")

    # Re-add routes for running processes
    from .processes import get_process_manager
    pm = get_process_manager()
    for p in pm.list():
        if p.status.value == "running" and p.port:
            sub = sanitize_subdomain(p.project, p.name)
            await cm.add_route(p.id, sub, p.port)

    return {"success": True, "routes": cm.list_routes()}


# =============================================================================
# Channels (v2)
# =============================================================================

@app.get("/channels")
async def list_channels(include_archived: bool = False):
    """List all channels."""
    from .channel_manager import get_channel_manager
    from .db.repositories import ProjectRepository
    cm = get_channel_manager()
    channels = cm.list_channels(include_archived=include_archived)

    # Resolve project IDs to names + collection_ids for frontend filtering
    repo = ProjectRepository()
    project_cache: dict = {}
    def _resolve(pid: str):
        if pid not in project_cache:
            p = repo.get_by_id(pid) if hasattr(repo, 'get_by_id') else repo.get(pid)
            project_cache[pid] = p
        return project_cache[pid]

    result = []
    for ch in channels:
        project_names = []
        collection_ids = set()
        for pid in ch.project_ids:
            p = _resolve(pid)
            if p:
                project_names.append(p.name)
                if p.collection_id:
                    collection_ids.add(p.collection_id)
        result.append({
            "id": ch.id,
            "name": ch.name,
            "type": ch.type.value,
            "parent_channel_id": ch.parent_channel_id,
            "collection_id": ch.collection_id,
            "project_ids": ch.project_ids,
            "project_names": project_names,
            "collection_ids": list(collection_ids | {ch.collection_id}),
            "auto_mode": ch.auto_mode,
            "token_spent": ch.token_spent,
            "token_budget": ch.token_budget,
            "created_at": ch.created_at.isoformat(),
            "archived_at": ch.archived_at.isoformat() if ch.archived_at else None,
        })
    return result


@app.post("/channels")
async def create_channel(request: Request):
    """Create a new channel."""
    from .channel_manager import get_channel_manager
    from .db.models import ChannelType

    body = await request.json()
    name = body.get("name", "")
    if not name:
        raise HTTPException(status_code=400, detail="name is required")
    if not name.startswith("#"):
        name = f"#{name}"

    # Resolve project names to IDs
    from .db.repositories import ProjectRepository
    raw_ids = body.get("project_ids", [])
    project_ids = []
    repo = ProjectRepository()
    for name_or_id in raw_ids:
        proj = repo.get(name_or_id)  # accepts name or UUID
        if proj:
            project_ids.append(proj.id)

    cm = get_channel_manager()
    try:
        ch = cm.create_channel(
            name=name,
            type=ChannelType(body.get("type", "ephemeral")),
            project_ids=project_ids,
            parent_channel_id=body.get("parent_channel_id"),
            collection_id=body.get("collection_id", "general"),
        )
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e

    # Resolve project names and collection IDs for the response
    project_names = []
    collection_ids = set()
    for pid in project_ids:
        proj = repo.get(pid)
        if proj:
            project_names.append(proj.name)
            if proj.collection_id:
                collection_ids.add(proj.collection_id)

    return {
        "id": ch.id,
        "name": ch.name,
        "type": ch.type.value,
        "parent_channel_id": ch.parent_channel_id,
        "collection_id": ch.collection_id,
        "project_ids": ch.project_ids,
        "project_names": project_names,
        "collection_ids": list(collection_ids | {ch.collection_id}),
        "auto_mode": ch.auto_mode,
        "token_spent": 0,
        "token_budget": None,
        "created_at": ch.created_at.isoformat(),
        "archived_at": None,
    }


@app.get("/channels/{channel_id}")
async def get_channel(channel_id: str):
    """Get a channel by ID."""
    from .channel_manager import get_channel_manager
    cm = get_channel_manager()
    ch = cm.get_channel(channel_id)
    if not ch:
        raise HTTPException(status_code=404, detail="Channel not found")
    return {
        "id": ch.id,
        "name": ch.name,
        "type": ch.type.value,
        "parent_channel_id": ch.parent_channel_id,
        "project_ids": ch.project_ids,
        "auto_mode": ch.auto_mode,
        "token_spent": ch.token_spent,
        "token_budget": ch.token_budget,
        "created_at": ch.created_at.isoformat(),
        "archived_at": ch.archived_at.isoformat() if ch.archived_at else None,
    }


@app.get("/channels/{channel_id}/context")
async def get_channel_context(channel_id: str, project: str | None = None):
    """Get assembled workstream context for a channel. Useful for debugging and UI display."""
    from .workstream_context import assemble_workstream_context, ContextBudget
    ctx = assemble_workstream_context(channel_id=channel_id, project=project, budget=ContextBudget())
    return {
        "channel_id": ctx.channel_id,
        "channel_name": ctx.channel_name,
        "project": ctx.project,
        "total_tokens": ctx.total_tokens,
        "truncated": ctx.truncated,
        "layers": [
            {
                "name": l.name,
                "priority": l.priority,
                "token_budget": l.token_budget,
                "estimated_tokens": l.estimated_tokens,
                "content": l.content,
            }
            for l in ctx.layers
        ],
        "prompt": ctx.to_prompt(),
    }


def _session_git_snapshot(project: str, override_path: Path | None = None) -> dict[str, str]:
    from .supervised_sessions import session_git_snapshot

    return session_git_snapshot(project, override_path=override_path)


def _session_review_mode(session) -> str:
    metadata = session.metadata or {}
    if metadata.get("review_mode") in {"advisory", "implementation"}:
        return metadata["review_mode"]
    baseline = metadata.get("git_baseline")
    wt = getattr(session, "worktree_path", None)
    override = Path(wt) if wt and Path(wt).is_dir() else None
    current = _session_git_snapshot(session.project, override_path=override)
    if isinstance(baseline, dict):
        return "implementation" if current != baseline else "advisory"
    # Legacy sessions have no ownership baseline. Treat them as advisory rather
    # than attributing unrelated pre-existing working-tree changes to the agent.
    return "advisory"


def _session_response(session) -> dict:
    metadata = session.metadata or {}
    project_record = get_project_repo().get(session.project)
    project_profile = (project_record.config or {}).get("profile", {}) if project_record else {}
    verification_command = (
        str((session.policy or {}).get("verification_command") or metadata.get("verification_command") or project_profile.get("test_command") or "").strip()
        or None
    )
    
    from .session_manager import get_attention_state, SessionStatus
    from .channel_manager import get_channel_manager
    channel = get_channel_manager().get_channel(session.channel_id)
    collection_id = channel.collection_id if channel and getattr(channel, "collection_id", None) else "general"
    from .db.repositories import get_collection_repo
    coll = get_collection_repo().get(collection_id)
    collection_role = getattr(coll, "role", "unsorted") or "unsorted" if coll else "unsorted"
    collection_name = coll.name if coll else "Unclassified"

    status_val = session.status.value if isinstance(session.status, SessionStatus) else str(session.status)

    return {
        "id": session.id, "channel_id": session.channel_id, "project": session.project,
        "terminal_ids": session.terminal_ids, "task_id": session.task_id,
        "description": session.description, "goal": session.goal or session.description,
        "acceptance_criteria": session.acceptance_criteria,
        "status": status_val, "control_owner": session.control_owner,
        "attention_state": get_attention_state(session.status).value,
        "collection_id": collection_id,
        "collection_role": collection_role,
        "collection_name": collection_name,
        "current_step": session.current_step, "blocker": session.blocker,
        "policy": session.policy, "budget": session.budget,
        "unresolved_risks": session.unresolved_risks,
        "agent_provider": session.agent_provider,
        "agent_id": metadata.get("agent_id"),
        "agent_name": metadata.get("agent_name"),
        "created_at": session.created_at.isoformat(),
        "updated_at": session.updated_at.isoformat(),
        "completed_at": session.completed_at.isoformat() if session.completed_at else None,
        "output_summary": session.output_summary,
        "review_mode": _session_review_mode(session),
        "parent_session_id": metadata.get("parent_session_id") or getattr(session, "discovered_from", None),
        "discovered_from": getattr(session, "discovered_from", None) or metadata.get("parent_session_id"),
        "worktree_mode": getattr(session, "worktree_mode", "isolated") or "isolated",
        "worktree_path": getattr(session, "worktree_path", None),
        "worktree_branch": getattr(session, "worktree_branch", None),
        "handoff_brief": getattr(session, "handoff_brief", None),
        "verification_command": verification_command,
        "loop": metadata.get("loop"),
        "recipe_id": metadata.get("recipe_id"),
        "recipe_name": metadata.get("recipe_name"),
        "recipe_category": metadata.get("recipe_category"),
        "recipe_icon": metadata.get("recipe_icon"),
        "routing_profile": metadata.get("routing_profile") or "balanced",
        "archived_at": metadata.get("archived_at"),
        "pending_steers": [
            {
                "id": str(item.get("id") or ""),
                "text": str(item.get("text") or ""),
                "created_at": item.get("created_at"),
            }
            for item in (metadata.get("pending_steers") or [])
            if isinstance(item, dict) and item.get("applied_round") is None and str(item.get("text") or "").strip()
        ],
        "followup_instructions": [
            {
                "instruction": str(item.get("instruction") or ""),
                "created_at": item.get("created_at"),
            }
            for item in (metadata.get("followup_instructions") or [])
            if isinstance(item, dict)
        ],
    }


class CreateSupervisedSessionRequest(BaseModel):
    channel_id: str
    project: str
    goal: str
    acceptance_criteria: list[str] = Field(default_factory=list)
    provider: str | None = None
    policy: dict = Field(default_factory=dict)
    budget: dict | None = None
    status: str | None = None
    task_id: str | None = None
    parent_session_id: str | None = None
    worktree_mode: str | None = "isolated"
    worktree_branch: str | None = None
    max_rounds: int | None = None
    verification_command: str | None = None
    agent_id: str | None = None
    recipe_id: str | None = None
    routing_profile: str | None = None


class ContinueSessionRequest(BaseModel):
    goal: str
    acceptance_criteria: list[str] = Field(default_factory=list)
    provider: str | None = "orchestrated"
    review_mode: str = Field(default="implementation", pattern="^(implementation|advisory)$")


class SpawnChildWorkflowRequest(BaseModel):
    provider: str | None = None
    focus: str = ""
    routing_profile: str | None = None
    recipe_id: str | None = None


def _find_continuation(parent_session_id: str):
    from .session_manager import get_session_manager
    for candidate in get_session_manager().list_all():
        if (candidate.metadata or {}).get("parent_session_id") == parent_session_id:
            return candidate
    return None


class AgentProviderPolicyRequest(BaseModel):
    preferred_provider: str
    fallback_policy: str = "ask"
    default_routing_profile: str | None = None
    tier_routing: dict[str, str] | None = None


def _agent_provider_policy_path() -> Path:
    from .config import get_rdc_home
    return get_rdc_home() / "agent_provider_policy.json"


def _load_agent_provider_policy() -> dict:
    from .supervised_sessions import _load_agent_provider_policy as _load_policy
    return _load_policy()


@app.get("/settings/agent-providers")
async def get_agent_provider_settings():
    from .agent_registry import list_registered_wrappers
    from .session_manager import list_agent_provider_readiness

    providers = await asyncio.to_thread(list_agent_provider_readiness)
    wrappers = [w.model_dump() for w in list_registered_wrappers(include_disabled=True)]
    return {"policy": _load_agent_provider_policy(), "providers": providers, "wrappers": wrappers}


@app.patch("/settings/agent-providers")
async def update_agent_provider_settings(body: AgentProviderPolicyRequest):
    if body.fallback_policy not in {"ask", "disabled"}:
        raise HTTPException(status_code=422, detail="Fallback policy must be ask or disabled")
    from .agent_registry import list_registered_wrappers, save_agent_provider_policy
    from .session_manager import list_agent_provider_readiness

    providers = await asyncio.to_thread(list_agent_provider_readiness)
    valid_ids = {provider["id"] for provider in providers if provider["id"] != "diagnostic"}
    if body.preferred_provider not in valid_ids:
        raise HTTPException(status_code=422, detail="Unknown preferred provider")
    policy = save_agent_provider_policy(
        body.preferred_provider,
        body.fallback_policy,
        default_routing_profile=body.default_routing_profile,
        tier_routing=body.tier_routing,
    )
    wrappers = [w.model_dump() for w in list_registered_wrappers(include_disabled=True)]
    return {"policy": policy, "providers": providers, "wrappers": wrappers}


class UpsertAgentWrapperRequest(BaseModel):
    label: str
    driver: str = "generic"
    icon: str = "•"
    description: str = ""
    enabled: bool = True
    model_provider: str = "vendor"
    default_model: str | None = None
    model_tier: str = "coding"
    hosting: str = "cloud"
    api_base_url: str | None = None
    env_overrides: dict[str, str] = Field(default_factory=dict)
    executable: str | None = None
    auth_check_args: list[str] = Field(default_factory=list)
    setup_command: str | None = None
    env_key: str | None = None
    supports_sessions: bool = True
    session_command_template: str | None = None
    session_resume_template: str | None = None
    show_in_terminal_menu: bool = True
    terminal_command: str = ""
    terminal_resume_command: str | None = None


@app.get("/settings/agent-providers/instructions")
async def get_agent_wrapper_instructions():
    """Return self-registration prompt, schema, CLI command, and drop-in folder for wrappers."""
    from .agent_registry import get_wrapper_self_registration_instructions

    return get_wrapper_self_registration_instructions()


@app.get("/settings/model-providers")
async def get_model_providers_catalog():
    """Return cloud, local open-source (Ollama), and self-hosted model endpoints & cognitive tiers."""
    from .agent_registry import discover_model_providers, get_model_tier_matrix

    providers = await asyncio.to_thread(discover_model_providers)
    tiers = get_model_tier_matrix()
    return {"providers": providers, "tiers": tiers}


class DecisionEvaluationRequest(BaseModel):
    state: Any
    questions: dict[str, Any]
    model: str | None = None
    prefer_local: bool = False


@app.post("/decision/evaluate")
async def post_evaluate_decision(body: DecisionEvaluationRequest):
    """Run System 1 Decision Engine (Choice, Score, Noul) in sub-50ms."""
    from .decision import get_decision_engine

    res = get_decision_engine().evaluate(
        state=body.state,
        questions=body.questions,
        model=body.model,
        prefer_local=body.prefer_local,
    )
    return res.model_dump()


@app.put("/settings/agent-providers/wrappers/{wrapper_id}")
async def upsert_agent_wrapper(wrapper_id: str, body: UpsertAgentWrapperRequest):
    from .agent_registry import AgentWrapperSpec, list_registered_wrappers, upsert_wrapper_spec
    from .session_manager import list_agent_provider_readiness

    wid = wrapper_id.strip()
    if not wid or wid.lower() == "gemini":
        raise HTTPException(status_code=422, detail="Invalid or deprecated wrapper ID")
    spec = AgentWrapperSpec(id=wid, **body.model_dump())
    saved = upsert_wrapper_spec(spec)
    providers = await asyncio.to_thread(list_agent_provider_readiness)
    wrappers = [w.model_dump() for w in list_registered_wrappers(include_disabled=True)]
    return {"wrapper": saved.model_dump(), "policy": _load_agent_provider_policy(), "providers": providers, "wrappers": wrappers}


@app.delete("/settings/agent-providers/wrappers/{wrapper_id}")
async def delete_agent_wrapper(wrapper_id: str):
    from .agent_registry import list_registered_wrappers, remove_wrapper_spec
    from .session_manager import list_agent_provider_readiness

    removed = remove_wrapper_spec(wrapper_id.strip())
    if not removed:
        raise HTTPException(status_code=404, detail="Wrapper not found")
    providers = await asyncio.to_thread(list_agent_provider_readiness)
    wrappers = [w.model_dump() for w in list_registered_wrappers(include_disabled=True)]
    return {"removed": wrapper_id.strip(), "policy": _load_agent_provider_policy(), "providers": providers, "wrappers": wrappers}


@app.get("/settings/evidence-providers")
async def get_evidence_provider_settings(project: str | None = None):
    from .evidence_providers import list_evidence_provider_readiness
    project_record = get_project_repo().get(project) if project else None
    project_path = Path(project_record.path) if project_record and project_record.path else None
    providers = await asyncio.to_thread(list_evidence_provider_readiness, project_path)
    return {"project": project, "providers": providers}


class EnableEvidenceProviderRequest(BaseModel):
    project: str


@app.post("/settings/evidence-providers/entire/enable")
async def enable_entire_evidence_provider(body: EnableEvidenceProviderRequest):
    from .evidence_providers import enable_entire, list_evidence_provider_readiness
    project_record = get_project_repo().get(body.project)
    if not project_record or not project_record.path:
        raise HTTPException(status_code=404, detail="Project not found")
    project_path = Path(project_record.path)
    if not (project_path / ".git").exists():
        raise HTTPException(status_code=409, detail="Entire requires an existing Git repository")
    preferred = _load_agent_provider_policy()["preferred_provider"]
    try:
        result = await asyncio.to_thread(enable_entire, project_path, preferred)
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    providers = await asyncio.to_thread(list_evidence_provider_readiness, project_path)
    return {"project": body.project, "result": result, "providers": providers}


@app.post("/sessions")
async def create_supervised_session(body: CreateSupervisedSessionRequest):
    """Create a goal-centered session using the current session aggregate."""
    from .supervised_sessions import create_supervised_session as create_supervised

    meta_extra: dict = {}
    if body.parent_session_id:
        meta_extra["parent_session_id"] = body.parent_session_id
    if body.agent_id:
        meta_extra["agent_id"] = body.agent_id.strip()
        from .agent_herd import get_agent_herd_manager

        bound_worker = get_agent_herd_manager().get(body.agent_id.strip())
        if bound_worker:
            meta_extra["agent_name"] = bound_worker.name
    if body.max_rounds is not None or body.verification_command:
        loop_cfg: dict = {"round": 1}
        if body.max_rounds is not None:
            loop_cfg["max_rounds"] = max(1, min(int(body.max_rounds), 10))
        if body.verification_command:
            loop_cfg["verification_command"] = body.verification_command.strip()
            meta_extra["verification_command"] = body.verification_command.strip()
        meta_extra["loop"] = loop_cfg

    try:
        session = create_supervised(
            channel_id=body.channel_id,
            project=body.project,
            goal=body.goal,
            provider=body.provider,
            acceptance_criteria=body.acceptance_criteria,
            policy=body.policy,
            budget=body.budget,
            status=body.status,
            task_id=body.task_id,
            worktree_mode=body.worktree_mode,
            worktree_branch=body.worktree_branch,
            discovered_from=body.parent_session_id,
            metadata_extra=meta_extra or None,
            recipe_id=body.recipe_id,
            routing_profile=body.routing_profile,
        )
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    return _session_response(session)


@app.post("/sessions/{session_id}/review")
async def spawn_cross_model_review(session_id: str, body: SpawnChildWorkflowRequest | None = None):
    """Spawn a cross-model Code Review session on the parent session's worktree & diff."""
    from .agent_registry import pick_reviewer_provider
    from .session_manager import get_session_manager
    from .supervised_sessions import create_supervised_session as create_supervised, start_supervised_session

    sm = get_session_manager()
    parent = sm.get(session_id)
    if not parent:
        raise HTTPException(status_code=404, detail="Parent Session not found")

    req = body or SpawnChildWorkflowRequest()
    reviewer_provider = (
        req.provider.strip()
        if req.provider and req.provider.strip() not in ("", "orchestrated")
        else pick_reviewer_provider(parent.agent_provider)
    )
    focus = req.focus.strip()
    review_goal = (
        f"Review the implementation and git diff for: {(parent.goal or parent.description)[:400]}"
        + (f"\n\nExtra review focus: {focus}" if focus else "")
    )
    wt_mode = "reuse" if (parent.worktree_path and parent.worktree_mode == "isolated") else "direct"
    child = create_supervised(
        channel_id=parent.channel_id,
        project=parent.project,
        goal=review_goal,
        provider=reviewer_provider,
        worktree_mode=wt_mode,
        worktree_branch=parent.worktree_branch,
        discovered_from=parent.id,
        recipe_id=req.recipe_id or "code-review",
        routing_profile=req.routing_profile or "max_quality",
        metadata_extra={
            "parent_session_id": parent.id,
            "review_of_session_id": parent.id,
            "review_author_provider": parent.agent_provider,
            "inherited_context": {
                "parent_goal": parent.goal or parent.description,
                "parent_result": parent.output_summary or "",
                "evidence": [],
            },
        },
    )
    try:
        start_supervised_session(child.id)
    except Exception as exc:
        logger.warning("Cross-model review session %s created but start failed: %s", child.id, exc)
    fresh = sm.get(child.id) or child
    return {
        "session": _session_response(fresh),
        "reviewer_provider": reviewer_provider,
        "author_provider": parent.agent_provider,
    }


@app.post("/sessions/{session_id}/execute-plan")
async def execute_session_plan(session_id: str, body: SpawnChildWorkflowRequest | None = None):
    """Promote an advisory Plan/Spike session into a child coding Session inheriting the plan."""
    from .session_manager import get_session_manager
    from .supervised_sessions import create_supervised_session as create_supervised, start_supervised_session

    sm = get_session_manager()
    parent = sm.get(session_id)
    if not parent:
        raise HTTPException(status_code=404, detail="Parent Session not found")

    req = body or SpawnChildWorkflowRequest()
    extra = req.focus.strip()
    exec_goal = f"Execute the approved plan for: {(parent.goal or parent.description)[:400]}" + (
        f"\n\nAdditional notes: {extra}" if extra else ""
    )
    child = create_supervised(
        channel_id=parent.channel_id,
        project=parent.project,
        goal=exec_goal,
        provider=req.provider or "orchestrated",
        worktree_mode="isolated",
        discovered_from=parent.id,
        recipe_id=req.recipe_id or "feature",
        routing_profile=req.routing_profile or "balanced",
        metadata_extra={
            "parent_session_id": parent.id,
            "executed_from_plan_id": parent.id,
            "inherited_context": {
                "parent_goal": parent.goal or parent.description,
                "parent_result": parent.output_summary or "",
                "evidence": [],
            },
        },
    )
    try:
        start_supervised_session(child.id)
    except Exception as exc:
        logger.warning("Execute-plan session %s created but start failed: %s", child.id, exc)
    fresh = sm.get(child.id) or child
    return {"session": _session_response(fresh)}


@app.post("/sessions/{session_id}/continue")
async def continue_supervised_session(session_id: str, body: ContinueSessionRequest):
    """Create a linked child Session with a durable handoff from its parent."""
    from .session_manager import get_session_manager
    sm = get_session_manager()
    parent = sm.get(session_id)
    if not parent:
        raise HTTPException(status_code=404, detail="Parent Session not found")
    existing = _find_continuation(session_id)
    if existing:
        return _session_response(existing)
    if parent.status.value not in {"completed", "done"}:
        raise HTTPException(status_code=409, detail="Complete the parent Session before continuing its outcome")
    if not body.goal.strip():
        raise HTTPException(status_code=422, detail="A continuation goal is required")
    evidence_rows = sm._db().execute(
        "SELECT id, evidence_type, title, data FROM session_evidence WHERE session_id = ? ORDER BY observed_at",
        (session_id,),
    ).fetchall()
    inherited_context = {
        "parent_goal": parent.goal or parent.description,
        "parent_result": parent.output_summary or "No final report was recorded.",
        "evidence": [
            {"id": row["id"], "type": row["evidence_type"], "title": row["title"], "data": json.loads(row["data"] or "{}")}
            for row in evidence_rows
        ],
    }
    effective_child_provider = (
        body.provider
        if body.provider and body.provider != "orchestrated"
        else parent.agent_provider
    )
    parent_wt = getattr(parent, "worktree_path", None)
    parent_override = Path(parent_wt) if parent_wt and Path(parent_wt).is_dir() else None
    child_wt_mode = "reuse" if (parent.worktree_mode == "isolated" or parent_wt) else (parent.worktree_mode or "direct")
    child = sm.create_session(
        channel_id=parent.channel_id,
        project=parent.project,
        description=body.goal.strip(),
        agent_provider=effective_child_provider,
        metadata={
            "supervised": True,
            "parent_session_id": parent.id,
            "review_mode": body.review_mode,
            "git_baseline": _session_git_snapshot(parent.project, override_path=parent_override),
            "inherited_context": inherited_context,
            "evidence_providers": (parent.metadata or {}).get("evidence_providers", [{"id": "native", "label": "RDC native evidence"}]),
        },
        acceptance_criteria=[item.strip() for item in body.acceptance_criteria if item.strip()],
        policy=parent.policy,
        budget=parent.budget,
        worktree_mode=child_wt_mode,
        worktree_path=parent_wt,
        worktree_branch=getattr(parent, "worktree_branch", None),
        discovered_from=parent.id,
    )
    sm.log_event(child, "session.context_inherited", {"parent_session_id": parent.id, "evidence_ids": [item["id"] for item in inherited_context["evidence"]]})
    return _session_response(child)


@app.get("/sessions/{session_id}/continuation")
async def get_session_continuation(session_id: str):
    from .session_manager import get_session_manager
    if not get_session_manager().get(session_id):
        raise HTTPException(status_code=404, detail="Parent Session not found")
    child = _find_continuation(session_id)
    return _session_response(child) if child else None


@app.get("/sessions")
async def list_supervised_sessions(channel_id: str | None = None):
    from .session_manager import get_session_manager
    manager = get_session_manager()
    sessions = manager.list_for_channel(channel_id) if channel_id else manager.list_all()
    return [_session_response(session) for session in sessions]


@app.get("/homebase/brief")
async def homebase_brief(workstream_id: str | None = None, collection_id: str | None = None):
    """Deterministic HomeBase status brief (no LLM). For voice/text "brief me"."""
    from .brief import build_homebase_brief

    return build_homebase_brief(workstream_id=workstream_id, collection_id=collection_id)


@app.get("/channels/{channel_id}/sessions")
async def list_channel_sessions(channel_id: str):
    """List sessions for a channel."""
    from .session_manager import get_session_manager
    sm = get_session_manager()
    sessions = sm.list_for_channel(channel_id)
    return [_session_response(session) for session in sessions]


@app.get("/sessions/{session_id}")
async def get_session(session_id: str):
    """Get a session by ID."""
    from .session_manager import get_session_manager
    sm = get_session_manager()
    s = sm.get(session_id)
    if not s:
        raise HTTPException(status_code=404, detail="Session not found")
    stale_summaries = {"The agent finished without recording a final report or changing files."}
    has_legacy_tool_chatter = s.output_summary and "exec /bin/" in s.output_summary
    if s.status.value == "verifying" and s.output_summary and ("**Recent commits:**" in s.output_summary or s.output_summary in stale_summaries or has_legacy_tool_chatter):
        summary = await sm._generate_summary(s)
        sm.update_status(s.id, s.status, output_summary=summary)
        s = sm.get(session_id) or s
    return _session_response(s)


@app.get("/sessions/{session_id}/log")
async def get_session_log(session_id: str, tail: int = 200):
    """Get the session's terminal output log."""
    from .config import get_rdc_home
    log_file = get_rdc_home() / "sessions" / f"{session_id}.log"
    if not log_file.exists():
        return {"log": None, "message": "No log file found for this session."}
    try:
        content = log_file.read_text(errors="replace")
        # Strip ANSI escape codes + control chars for readability
        from .utils import strip_ansi
        content = strip_ansi(content)
        # Also strip remaining control characters (cursor movement, etc.)
        import re
        content = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", content)
        # Collapse excessive blank lines
        content = re.sub(r"\n{3,}", "\n\n", content)
        # Return tail lines
        lines = content.split("\n")
        if len(lines) > tail:
            lines = lines[-tail:]
        return {"log": "\n".join(lines), "lines": len(lines), "total_lines": len(content.split("\n"))}
    except Exception as e:
        return {"log": None, "error": str(e)}


@app.get("/sessions/{session_id}/events")
async def get_session_events(session_id: str, limit: int = 100):
    """Get the unified event timeline for a session."""
    from .session_manager import get_session_manager
    sm = get_session_manager()
    events = sm.get_events(session_id, limit=limit)
    return events


def _session_project_path(project: str) -> Path:
    record = get_project_repo().get(project)
    if not record:
        raise HTTPException(status_code=404, detail="Project not found")
    return Path(record.path).resolve()


def _session_effective_path(session) -> Path:
    wt_path = getattr(session, "worktree_path", None)
    if wt_path and Path(wt_path).is_dir():
        return Path(wt_path).resolve()
    return _session_project_path(session.project)


def _decode_session_row(row) -> dict:
    data = dict(row)
    for key in ("data", "details", "evidence_ids"):
        if key in data and data[key]:
            data[key] = json.loads(data[key])
    return data


@app.get("/sessions/{session_id}/evidence")
async def list_session_evidence(session_id: str):
    from .session_manager import get_session_manager
    if not get_session_manager().get(session_id):
        raise HTTPException(status_code=404, detail="Session not found")
    rows = get_session_manager()._db().execute(
        "SELECT * FROM session_evidence WHERE session_id = ? ORDER BY observed_at", (session_id,)
    ).fetchall()
    return [_decode_session_row(row) for row in rows]


class SessionArtifactPayload(BaseModel):
    html: str
    title: str | None = None


def _parse_unified_diff_to_html(raw_diff: str) -> str:
    import html as html_lib

    esc = html_lib.escape
    if not raw_diff or not raw_diff.strip():
        return ""

    files: list[tuple[str, int, int, list[str]]] = []
    current_path: str | None = None
    adds = 0
    dels = 0
    hunk_lines: list[str] = []

    def _flush() -> None:
        nonlocal current_path, adds, dels, hunk_lines
        if current_path:
            files.append((current_path, adds, dels, hunk_lines[:400]))
        current_path = None
        adds = 0
        dels = 0
        hunk_lines = []

    for line in raw_diff.splitlines():
        if line.startswith("diff --git "):
            _flush()
            m = re.match(r"diff --git a/(.+?) b/(.+)$", line)
            current_path = m.group(2) if m else line[11:].strip()
            continue
        if current_path is None:
            continue
        if line.startswith(("index ", "--- ", "+++ ", "new file mode", "deleted file mode")):
            continue
        if line.startswith("@@"):
            hunk_lines.append(f'<div class="dl dl-hunk">{esc(line)}</div>')
        elif line.startswith("+"):
            adds += 1
            hunk_lines.append(f'<div class="dl dl-add">{esc(line)}</div>')
        elif line.startswith("-"):
            dels += 1
            hunk_lines.append(f'<div class="dl dl-del">{esc(line)}</div>')
        else:
            hunk_lines.append(f'<div class="dl">{esc(line)}</div>')
    _flush()

    if not files:
        return ""

    blocks = []
    for idx, (fpath, f_adds, f_dels, lines_html) in enumerate(files[:20]):
        open_attr = " open" if idx < 4 else ""
        body_html = "".join(lines_html) if lines_html else '<div class="dl muted">Binary or mode-only change</div>'
        blocks.append(
            f'<details class="diff-file"{open_attr}>'
            f'<summary class="diff-summary">'
            f'<span class="file-chip">{esc(fpath)}</span>'
            f'<span class="diff-counts"><span class="cnt-add">+{f_adds}</span> <span class="cnt-del">-{f_dels}</span></span>'
            f'</summary>'
            f'<div class="diff-body">{body_html}</div>'
            f'</details>'
        )
    return "".join(blocks)


def _collect_session_diff_html(session, evidence: list[dict]) -> str:
    try:
        proj_path = _session_effective_path(session)
        if not (proj_path / ".git").exists():
            return ""
        # 1. Check live uncommitted diff first
        working_diff = subprocess.run(
            ["git", "diff", "HEAD"],
            cwd=proj_path, text=True, capture_output=True, timeout=6, check=False,
        ).stdout
        if working_diff.strip():
            return _parse_unified_diff_to_html(working_diff)

        # 2. If working tree is clean, check git_baseline..HEAD or most recent commit
        baseline_head = ((session.metadata or {}).get("git_baseline") or {}).get("head", "").strip()
        current_head = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=proj_path, text=True, capture_output=True, timeout=4, check=False,
        ).stdout.strip()
        if baseline_head and current_head and baseline_head != current_head:
            range_diff = subprocess.run(
                ["git", "diff", f"{baseline_head}..{current_head}"],
                cwd=proj_path, text=True, capture_output=True, timeout=6, check=False,
            ).stdout
            if range_diff.strip():
                return _parse_unified_diff_to_html(range_diff)

        # 3. Check if any git evidence recorded a commit SHA
        for ev in reversed(evidence):
            if ev.get("evidence_type") == "git":
                ev_head = str((ev.get("data") or {}).get("head") or "").strip()
                if ev_head:
                    show_diff = subprocess.run(
                        ["git", "show", "--format=", "--patch", ev_head],
                        cwd=proj_path, text=True, capture_output=True, timeout=6, check=False,
                    ).stdout
                    if show_diff.strip():
                        return _parse_unified_diff_to_html(show_diff)
    except Exception:
        pass
    return ""


def _build_synthesized_session_artifact(session, evidence: list[dict], criteria: list[dict]) -> str:
    import html as html_lib

    esc = html_lib.escape
    status_val = session.status.value if hasattr(session.status, "value") else str(session.status)
    status_labels = {
        "pending": ("Queued", "#94a3b8", "rgba(148,163,184,0.14)"),
        "running": ("Working", "#38bdf8", "rgba(56,189,248,0.14)"),
        "waiting": ("Needs You", "#fbbf24", "rgba(251,191,36,0.16)"),
        "verifying": ("Ready for Review", "#a78bfa", "rgba(167,139,250,0.16)"),
        "done": ("Completed", "#34d399", "rgba(52,211,153,0.14)"),
        "completed": ("Completed", "#34d399", "rgba(52,211,153,0.14)"),
        "failed": ("Failed", "#fb7185", "rgba(251,113,133,0.16)"),
        "cancelled": ("Cancelled", "#94a3b8", "rgba(148,163,184,0.14)"),
    }
    s_label, s_color, s_bg = status_labels.get(status_val, (status_val, "#94a3b8", "rgba(148,163,184,0.14)"))
    goal_text = esc(session.goal or session.description or "Untitled Goal")
    provider_text = esc(session.agent_provider or "orchestrated")
    project_text = esc(session.project or "default")

    blocker_html = ""
    detected_blocker = session.blocker
    if not detected_blocker and session.output_summary:
        for line in session.output_summary.splitlines():
            s_line = line.strip()
            if re.search(r"(?i)(commit and push are blocked|cannot write to `?\.git`?|blocked:|permission denied|operation not permitted)", s_line):
                detected_blocker = s_line
                break
    if detected_blocker:
        blocker_html = f"""
        <div class="alert alert-danger">
          <div class="alert-title">Blocker / Action Required</div>
          <div>{esc(detected_blocker)}</div>
        </div>
        """

    # Outcome / summary
    raw_summary = (session.output_summary or "").strip()
    if not raw_summary:
        if status_val in ("pending", "running", "waiting"):
            raw_summary = "Agent loop is currently executing this goal. Live terminal output is available in the Terminal drawer."
        else:
            raw_summary = "No concise text report was recorded by the agent. Inspect the verification and git changes below."
    summary_html = f'<div class="prose">{esc(raw_summary)}</div>'

    # Acceptance Criteria
    criteria_rows = ""
    if criteria:
        items = []
        for c in criteria:
            c_status = str(c.get("status") or "unevaluated")
            c_color = "#34d399" if c_status == "passed" else ("#fb7185" if c_status == "failed" else ("#94a3b8" if c_status == "waived" else "#fbbf24"))
            items.append(
                f'<div class="crit-row">'
                f'<span class="crit-dot" style="background:{c_color}"></span>'
                f'<span class="crit-text">{esc(str(c.get("criterion") or ""))}</span>'
                f'<span class="crit-badge" style="color:{c_color}">{esc(c_status.upper())}</span>'
                f'</div>'
            )
        criteria_rows = f'<section class="card"><div class="card-label">Acceptance Criteria ({len(criteria)})</div><div class="crit-list">{"".join(items)}</div></section>'

    # Evidence cards (Verification + Git + Media)
    verif_cards = []
    git_cards = []
    for ev in evidence:
        ev_type = ev.get("evidence_type")
        data = ev.get("data") if isinstance(ev.get("data"), dict) else {}
        if ev_type == "verification":
            code = data.get("exit_code")
            passed = code == 0
            v_color = "#34d399" if passed else "#fb7185"
            cmd = esc(str(data.get("command") or "verification"))
            dur = data.get("duration_seconds")
            dur_str = f" · {dur}s" if dur is not None else ""
            out_tail = esc(str(data.get("stdout") or data.get("stderr") or "").strip()[-2000:])
            verif_cards.append(
                f'<div class="ev-box">'
                f'<div class="ev-head"><span style="color:{v_color};font-weight:600">{"✓ PASSED" if passed else f"✕ FAILED (exit {code})"}</span>'
                f'<code>{cmd}</code><span class="muted">{esc(dur_str)}</span></div>'
                + (f'<pre>{out_tail}</pre>' if out_tail else '')
                + '</div>'
            )
        elif ev_type == "git":
            diff_stat = esc(str(data.get("diff_stat") or data.get("status") or "Working tree clean"))
            files = data.get("changed_files") or []
            chips = "".join(f'<span class="file-chip">{esc(str(f))}</span>' for f in files[:24])
            git_cards.append(
                f'<div class="ev-box">'
                f'<div class="ev-head"><strong>Git Working Tree Snapshot</strong><span class="muted">HEAD {esc(str(data.get("head") or "")[:8])}</span></div>'
                + (f'<div class="chip-wrap">{chips}</div>' if chips else '')
                + f'<pre>{diff_stat}</pre>'
                + '</div>'
            )

    # If no explicit git evidence was captured yet, include a live lightweight git diff stat
    if not git_cards:
        try:
            proj_path = _session_effective_path(session)
            diff_res = subprocess.run(
                ["git", "diff", "--stat", "HEAD"],
                cwd=proj_path, text=True, capture_output=True, timeout=4, check=False
            )
            status_res = subprocess.run(
                ["git", "status", "--short"],
                cwd=proj_path, text=True, capture_output=True, timeout=4, check=False
            )
            stat_text = (diff_res.stdout.strip() or status_res.stdout.strip())
            if stat_text:
                git_cards.append(
                    f'<div class="ev-box"><div class="ev-head"><strong>Live Working Tree Changes</strong></div><pre>{esc(stat_text)}</pre></div>'
                )
        except Exception:
            pass

    inline_diff_html = _collect_session_diff_html(session, evidence)
    diff_section = ""
    if inline_diff_html:
        diff_section = (
            '<section class="card">'
            '<div class="card-label">Code Changes (Per-File Diff)</div>'
            f'{inline_diff_html}'
            '</section>'
        )

    proof_section = ""
    if verif_cards or git_cards:
        proof_section = (
            '<section class="card"><div class="card-label">Verification &amp; Code Proof</div>'
            + "".join(verif_cards)
            + "".join(git_cards)
            + "</section>"
        )

    return f"""<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8" />
<style>
  :root {{
    color-scheme: dark;
    --bg: #0b0f17;
    --card: #111827;
    --border: #1e293b;
    --text: #e2e8f0;
    --muted: #94a3b8;
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0; padding: 18px 20px;
    background: var(--bg); color: var(--text);
    font-family: -apple-system, BlinkMacSystemFont, "Inter", "Segoe UI", sans-serif;
    font-size: 13.5px; line-height: 1.55;
  }}
  .top {{
    display: flex; align-items: flex-start; justify-content: space-between; gap: 12px;
    padding-bottom: 14px; border-bottom: 1px solid var(--border); margin-bottom: 16px;
  }}
  .goal-title {{ font-size: 16px; font-weight: 600; color: #f8fafc; margin: 0 0 6px; }}
  .meta {{ display: flex; flex-wrap: wrap; gap: 8px; font-size: 11.5px; color: var(--muted); }}
  .pill {{
    display: inline-flex; align-items: center; padding: 3px 10px; border-radius: 999px;
    font-size: 11px; font-weight: 600; white-space: nowrap;
  }}
  .alert {{
    border-radius: 10px; padding: 12px 14px; margin-bottom: 16px;
    border: 1px solid rgba(251,113,133,0.35); background: rgba(251,113,133,0.1); color: #fecdd3;
  }}
  .alert-title {{ font-weight: 600; font-size: 12px; text-transform: uppercase; letter-spacing: 0.05em; margin-bottom: 4px; color: #fb7185; }}
  .card {{
    background: var(--card); border: 1px solid var(--border); border-radius: 10px;
    padding: 14px 16px; margin-bottom: 14px;
  }}
  .card-label {{
    font-size: 11px; font-weight: 600; text-transform: uppercase; letter-spacing: 0.06em;
    color: var(--muted); margin-bottom: 10px;
  }}
  .prose {{ white-space: pre-wrap; color: #e2e8f0; font-size: 13.5px; }}
  .crit-list {{ display: flex; flex-direction: column; gap: 6px; }}
  .crit-row {{
    display: flex; align-items: center; gap: 8px; padding: 7px 10px;
    background: rgba(15,23,42,0.65); border: 1px solid var(--border); border-radius: 8px;
  }}
  .crit-dot {{ width: 8px; height: 8px; border-radius: 999px; flex-shrink: 0; }}
  .crit-text {{ flex: 1; font-size: 13px; }}
  .crit-badge {{ font-size: 10.5px; font-weight: 700; letter-spacing: 0.05em; }}
  .ev-box {{
    background: rgba(9,13,20,0.7); border: 1px solid var(--border); border-radius: 8px;
    padding: 10px 12px; margin-top: 8px;
  }}
  .ev-head {{ display: flex; align-items: center; flex-wrap: wrap; gap: 10px; font-size: 12.5px; }}
  .muted {{ color: var(--muted); font-size: 11.5px; }}
  .chip-wrap {{ display: flex; flex-wrap: wrap; gap: 6px; margin-top: 8px; }}
  .file-chip {{
    font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 11px;
    background: rgba(56,189,248,0.1); color: #7dd3fc; border: 1px solid rgba(56,189,248,0.25);
    padding: 2px 7px; border-radius: 5px;
  }}
  code {{
    font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 12px;
    background: rgba(30,41,59,0.7); padding: 2px 6px; border-radius: 4px; color: #bae6fd;
  }}
  pre {{
    margin: 8px 0 0; padding: 10px; border-radius: 6px; background: #070a10;
    border: 1px solid var(--border); overflow-x: auto;
    font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 11.5px; color: #cbd5e1;
    white-space: pre-wrap;
  }}
  .diff-file {{
    margin-top: 8px; border: 1px solid var(--border); border-radius: 8px; overflow: hidden; background: #070a10;
  }}
  .diff-summary {{
    cursor: pointer; padding: 8px 12px; background: rgba(15,23,42,0.85);
    display: flex; align-items: center; justify-content: space-between; gap: 8px;
    user-select: none; font-size: 12px;
  }}
  .diff-counts {{ font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 11px; display: flex; gap: 6px; }}
  .cnt-add {{ color: #34d399; font-weight: 600; }}
  .cnt-del {{ color: #fb7185; font-weight: 600; }}
  .diff-body {{
    padding: 6px 0; overflow-x: auto; font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
    font-size: 11.5px; line-height: 1.45;
  }}
  .dl {{ padding: 1px 12px; white-space: pre; color: #94a3b8; }}
  .dl-hunk {{ background: rgba(56,189,248,0.1); color: #7dd3fc; padding: 3px 12px; margin: 2px 0; }}
  .dl-add {{ background: rgba(16,185,129,0.14); color: #a7f3d0; }}
  .dl-del {{ background: rgba(244,63,94,0.14); color: #fecdd3; }}
</style>
</head>
<body>
  <div class="top">
    <div>
      <h1 class="goal-title">{goal_text}</h1>
      <div class="meta">
        <span>Project: <strong>{project_text}</strong></span>
        <span>·</span>
        <span>Agent: <strong>{provider_text}</strong></span>
        <span>·</span>
        <span>Session: <code>{esc(session.id)}</code></span>
      </div>
    </div>
    <span class="pill" style="color:{s_color};background:{s_bg};border:1px solid {s_color}44">{esc(s_label)}</span>
  </div>
  {blocker_html}
  <section class="card">
    <div class="card-label">Outcome &amp; Summary</div>
    {summary_html}
  </section>
  {criteria_rows}
  {proof_section}
  {diff_section}
</body>
</html>"""


@app.get("/sessions/{session_id}/artifact")
async def get_session_artifact(session_id: str):
    """Return a rich HTML Proof Artifact for a session (custom agent HTML if written, else synthesized)."""
    from .session_manager import get_session_manager
    manager = get_session_manager()
    session = manager.get(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")

    custom_paths = [
        get_rdc_home() / "sessions" / f"{session_id}.artifact.html",
    ]
    try:
        eff_path = _session_effective_path(session)
        custom_paths.append(eff_path / ".rdc" / "sessions" / f"{session_id}.html")
        custom_paths.append(eff_path / ".rdc" / "artifact.html")
        proj_path = _session_project_path(session.project)
        if proj_path != eff_path:
            custom_paths.append(proj_path / ".rdc" / "sessions" / f"{session_id}.html")
            custom_paths.append(proj_path / ".rdc" / "artifact.html")
    except Exception:
        pass

    for cpath in custom_paths:
        if cpath.exists():
            try:
                return {
                    "session_id": session_id,
                    "source": "custom",
                    "html": cpath.read_text(errors="replace"),
                }
            except OSError:
                pass

    db = manager._db()
    ev_rows = db.execute(
        "SELECT * FROM session_evidence WHERE session_id = ? ORDER BY observed_at", (session_id,)
    ).fetchall()
    crit_rows = db.execute(
        "SELECT * FROM session_criteria WHERE session_id = ? ORDER BY criterion_index", (session_id,)
    ).fetchall()
    evidence = [_decode_session_row(r) for r in ev_rows]
    criteria = [_decode_session_row(r) for r in crit_rows]
    return {
        "session_id": session_id,
        "source": "synthesized",
        "html": _build_synthesized_session_artifact(session, evidence, criteria),
    }


@app.put("/sessions/{session_id}/artifact")
async def put_session_artifact(session_id: str, body: SessionArtifactPayload):
    """Attach or update a custom HTML Proof Artifact for a session."""
    from .session_manager import get_session_manager
    manager = get_session_manager()
    session = manager.get(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")
    artifact_dir = get_rdc_home() / "sessions"
    artifact_dir.mkdir(parents=True, exist_ok=True)
    artifact_file = artifact_dir / f"{session_id}.artifact.html"
    artifact_file.write_text(body.html)
    return {"session_id": session_id, "source": "custom", "saved": True}


@app.post("/sessions/{session_id}/evidence/media")
async def upload_session_media_evidence(
    session_id: str, file: UploadFile = File(...), note: str = Form(""),
):
    """Attach a screenshot or short product video as review evidence."""
    from .session_manager import get_session_manager
    manager = get_session_manager()
    if not manager.get(session_id):
        raise HTTPException(status_code=404, detail="Session not found")
    allowed = {
        "image/png", "image/jpeg", "image/gif", "image/webp",
        "video/mp4", "video/webm", "video/quicktime",
    }
    if file.content_type not in allowed:
        raise HTTPException(status_code=415, detail="Attach a PNG, JPEG, GIF, WebP, MP4, WebM, or MOV file")
    content = await file.read(100 * 1024 * 1024 + 1)
    if len(content) > 100 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="Product evidence must be 100 MB or smaller")
    evidence_id = secrets.token_hex(16)
    original_name = Path(file.filename or "product-evidence").name
    suffix = Path(original_name).suffix.lower()[:10]
    evidence_dir = get_rdc_home() / "session-evidence" / session_id
    evidence_dir.mkdir(parents=True, exist_ok=True)
    stored_name = f"{evidence_id}{suffix}"
    (evidence_dir / stored_name).write_bytes(content)
    data = {
        "filename": original_name, "stored_name": stored_name,
        "content_type": file.content_type, "size": len(content), "note": note.strip(),
    }
    db = manager._db()
    db.execute(
        """INSERT INTO session_evidence
           (id, session_id, evidence_type, title, data, source)
           VALUES (?, ?, 'media', ?, ?, 'user')""",
        (evidence_id, session_id, note.strip() or original_name, json.dumps(data)),
    )
    db.commit()
    return {"id": evidence_id, "evidence_type": "media", "title": note.strip() or original_name, "data": data}


@app.get("/sessions/{session_id}/evidence/{evidence_id}/file")
async def get_session_media_evidence(session_id: str, evidence_id: str):
    from .session_manager import get_session_manager
    row = get_session_manager()._db().execute(
        "SELECT data FROM session_evidence WHERE session_id = ? AND id = ? AND evidence_type = 'media'",
        (session_id, evidence_id),
    ).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Media evidence not found")
    data = json.loads(row["data"] or "{}")
    path = get_rdc_home() / "session-evidence" / session_id / Path(data.get("stored_name", "")).name
    if not path.exists():
        raise HTTPException(status_code=404, detail="Media evidence file is missing")
    return FileResponse(path, media_type=data.get("content_type"), filename=data.get("filename"))


class UpdateSessionEvidenceRequest(BaseModel):
    title: str
    note: str | None = None


@app.patch("/sessions/{session_id}/evidence/{evidence_id}")
async def update_session_evidence(session_id: str, evidence_id: str, body: UpdateSessionEvidenceRequest):
    from .session_manager import get_session_manager
    manager = get_session_manager()
    row = manager._db().execute(
        "SELECT evidence_type, data FROM session_evidence WHERE session_id = ? AND id = ?",
        (session_id, evidence_id),
    ).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Evidence not found")
    title = body.title.strip()
    if not title:
        raise HTTPException(status_code=422, detail="Evidence title is required")
    data = json.loads(row["data"] or "{}")
    if row["evidence_type"] == "media":
        data["note"] = (body.note or title).strip()
    manager._db().execute(
        "UPDATE session_evidence SET title = ?, data = ? WHERE session_id = ? AND id = ?",
        (title, json.dumps(data), session_id, evidence_id),
    )
    manager._db().commit()
    return {"id": evidence_id, "title": title, "data": data}


@app.delete("/sessions/{session_id}/evidence/{evidence_id}")
async def delete_session_evidence(session_id: str, evidence_id: str):
    from .session_manager import get_session_manager
    manager = get_session_manager()
    row = manager._db().execute(
        "SELECT evidence_type, data FROM session_evidence WHERE session_id = ? AND id = ?",
        (session_id, evidence_id),
    ).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Evidence not found")
    if row["evidence_type"] == "media":
        data = json.loads(row["data"] or "{}")
        path = get_rdc_home() / "session-evidence" / session_id / Path(data.get("stored_name", "")).name
        try:
            path.unlink(missing_ok=True)
        except OSError:
            logger.warning("Could not remove media evidence file %s", path)
    manager._db().execute(
        "DELETE FROM session_evidence WHERE session_id = ? AND id = ?", (session_id, evidence_id),
    )
    manager._db().commit()
    return {"deleted": True, "id": evidence_id}


@app.post("/sessions/{session_id}/evidence/git")
async def capture_session_git_evidence(session_id: str):
    from .session_manager import get_session_manager
    session = get_session_manager().get(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")
    path = _session_effective_path(session)

    def collect() -> dict:
        def git(*args: str) -> str:
            result = subprocess.run(
                ["git", *args], cwd=path, text=True, capture_output=True, timeout=30, check=False,
            )
            return result.stdout.strip()
        return {
            "head": git("rev-parse", "HEAD"),
            "status": git("status", "--short"),
            "changed_files": [line for line in git("diff", "--name-only", "HEAD").splitlines() if line],
            "diff_stat": git("diff", "--stat", "HEAD"),
        }

    data = await asyncio.to_thread(collect)
    evidence_id = secrets.token_hex(16)
    db = get_session_manager()._db()
    db.execute(
        """INSERT INTO session_evidence
           (id, session_id, evidence_type, title, data, source)
           VALUES (?, ?, 'git', 'Git working tree', ?, 'rdc')""",
        (evidence_id, session_id, json.dumps(data)),
    )
    db.commit()
    return {"id": evidence_id, "evidence_type": "git", "data": data}


def _default_commit_message_for_session(session, repo_path: Path | None = None) -> str:
    from .commit_planner import fast_suggested_commit_message
    if repo_path is not None and (repo_path / ".git").exists():
        return fast_suggested_commit_message(session, repo_path)
    return fast_suggested_commit_message(session, _session_effective_path(session))


_GIT_SHA = re.compile(r"^[0-9a-f]{7,40}$")
_DIFF_LINE_CAP = 500
_DIFF_FILE_CAP = 60


def _valid_git_sha(value) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip().lower()
    return text if _GIT_SHA.fullmatch(text) else None


def _followup_diff_range(metadata: dict, run: int | None) -> tuple[int, str | None, str | None]:
    """Return (run index, start sha, end sha) for one session run.

    Run 0 is the original review. Later runs start at that follow-up's recorded
    HEAD, or the session git baseline for the first follow-up. The latest run
    ends at the working tree; an earlier run ends where the next one started.
    """
    followups = [
        item for item in (metadata.get("followup_instructions") or [])
        if isinstance(item, dict)
    ]
    baseline = None
    git_baseline = metadata.get("git_baseline")
    if isinstance(git_baseline, dict):
        baseline = _valid_git_sha(git_baseline.get("head"))
    if not followups:
        return 0, baseline, None
    latest = len(followups)
    index = latest if run is None else max(0, min(int(run), latest))
    if index <= 0:
        return 0, None, None
    start = _valid_git_sha(followups[index - 1].get("base_head"))
    if start is None and index == 1:
        start = baseline
    end = None
    if index < len(followups):
        end = _valid_git_sha(followups[index].get("base_head"))
    return index, start, end


def _diff_b_path(header: str) -> str:
    rest = header[len("diff --git "):]
    if rest.startswith('"'):
        parts = re.findall(r'"((?:\\.|[^"\\])*)"', rest)
        if parts:
            token = parts[-1].replace('\\"', '"')
            return token[2:] if token.startswith("b/") else token
    marker = rest.rfind(" b/")
    if marker >= 0:
        return rest[marker + 3:]
    return "unknown"


def _session_range_diff(path: Path, start: str | None, end: str | None) -> dict:
    """Diff one run against its own base, including a later host commit."""

    def git(*args: str) -> str:
        res = subprocess.run(
            ["git", *args], cwd=path, text=True, capture_output=True, timeout=15, check=False,
        )
        return res.stdout if res.returncode == 0 else ""

    tracked_status: dict[str, str] = {}
    if end is None:
        for line in git("status", "--short", "--untracked-files=all").splitlines():
            if len(line) < 4:
                continue
            name = line[3:].strip()
            if " -> " in name:
                name = name.split(" -> ", 1)[1].strip()
            tracked_status[name] = line[:2].strip() or "M"

    diff_args = ["diff", "--no-ext-diff", "--no-color", "--find-renames"]
    if start and end:
        diff_args.extend([start, end])
    elif start:
        diff_args.append(start)
    else:
        diff_args.append("HEAD")

    files: list[dict] = []
    current: str | None = None
    lines: list[str] = []
    saw_new = False
    saw_delete = False
    saw_rename = False

    def flush() -> None:
        nonlocal current, lines, saw_new, saw_delete, saw_rename
        if current is None:
            return
        if ".." in current.split("/") or current.startswith("/"):
            current = None
            lines = []
            return
        kept = lines[:_DIFF_LINE_CAP]
        patch = "\n".join(kept)
        truncated = len(lines) > _DIFF_LINE_CAP
        if truncated:
            patch += f"\n… {len(lines) - _DIFF_LINE_CAP} lines truncated"
        if saw_new:
            status = "A"
        elif saw_delete:
            status = "D"
        elif saw_rename:
            status = "R"
        else:
            status = tracked_status.get(current, "M")
        files.append({
            "path": current,
            "status": status,
            "patch": patch,
            "truncated": truncated,
        })
        current = None
        lines = []
        saw_new = saw_delete = saw_rename = False

    for line in git(*diff_args).splitlines():
        if line.startswith("diff --git "):
            flush()
            current = _diff_b_path(line)
            lines = []
            continue
        if current is None:
            continue
        if line.startswith("new file mode"):
            saw_new = True
        elif line.startswith("deleted file mode"):
            saw_delete = True
        elif line.startswith("rename from") or line.startswith("rename to"):
            saw_rename = True
        lines.append(line)
    flush()

    if end is None:
        seen = {item["path"] for item in files}
        root = path.resolve()
        for path_name, status in tracked_status.items():
            if path_name in seen or ".." in path_name.split("/") or path_name.startswith("/"):
                continue
            file_path = (path / path_name).resolve()
            preview = ""
            truncated = False
            try:
                if not file_path.is_file() or not file_path.is_relative_to(root):
                    continue
                raw = file_path.read_bytes()[:256_000]
                if b"\x00" in raw[:8192] or file_path.stat().st_size >= 256_000:
                    preview = "(binary or oversized file)"
                else:
                    text = raw.decode(errors="replace").splitlines()
                    truncated = len(text) > _DIFF_LINE_CAP
                    preview = "\n".join(f"+{item}" for item in text[:_DIFF_LINE_CAP])
                    if truncated:
                        preview += f"\n… {len(text) - _DIFF_LINE_CAP} lines truncated"
            except OSError:
                continue
            files.append({
                "path": path_name,
                "status": status,
                "patch": preview,
                "truncated": truncated,
            })

    files.sort(key=lambda item: (item["path"].startswith(".rdc/"), item["path"]))
    hidden = max(0, len(files) - _DIFF_FILE_CAP)
    return {"files": files[:_DIFF_FILE_CAP], "truncated_files": hidden}


@app.get("/sessions/{session_id}/diff")
async def get_session_diff(session_id: str, run: int | None = Query(default=None)):
    """Return the file changes for one session run, separate from an earlier proof page."""
    from .session_manager import get_session_manager

    session = get_session_manager().get(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")
    try:
        path = _session_effective_path(session)
    except HTTPException:
        return {"files": [], "run": 0}
    if not (path / ".git").exists():
        return {"files": [], "run": 0}
    index, start, end = _followup_diff_range(session.metadata or {}, run)
    if run is not None and index == 0:
        return {"files": [], "run": 0}
    payload = await asyncio.to_thread(_session_range_diff, path, start, end)
    payload["run"] = index
    if start:
        payload["base"] = start[:12]
    return payload


@app.get("/sessions/{session_id}/git-status")
async def get_session_git_status(session_id: str):
    """Return live Git status, remote presence, blocker detection, and contextual next-step actions."""
    from .session_manager import get_session_manager

    sm = get_session_manager()
    session = sm.get(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")
    try:
        path = _session_effective_path(session)
    except HTTPException:
        return {"has_git": False, "dirty": False, "changed_files": [], "has_remote": False}

    def inspect_repo() -> dict:
        if not (path / ".git").exists():
            return {"has_git": False, "dirty": False, "changed_files": [], "has_remote": False}

        def git(*args: str) -> str:
            res = subprocess.run(["git", *args], cwd=path, text=True, capture_output=True, timeout=15, check=False)
            return res.stdout.strip() if res.returncode == 0 else ""

        raw_status = git("status", "--short")
        status_lines = []
        changed_files = []
        for line in raw_status.splitlines():
            parts = line.strip().split(None, 1)
            if len(parts) == 2:
                fpath = parts[1].strip()
                if fpath == ".rdc" or fpath.startswith(".rdc/"):
                    continue
                status_lines.append(line)
                changed_files.append(fpath)
        status_short = "\n".join(status_lines)
        remotes = git("remote")
        first_remote = remotes.splitlines()[0].strip() if remotes else ""
        remote_url = git("remote", "get-url", first_remote) if first_remote else ""
        # Scrub any embedded credentials from remote URL if present
        remote_url = re.sub(r"://[^/@]+@", "://", remote_url)
        branch = git("rev-parse", "--abbrev-ref", "HEAD") or "main"
        head = git("rev-parse", "--short", "HEAD")
        diff_stat = git("diff", "--stat", "HEAD")
        return {
            "has_git": True,
            "branch": branch,
            "head": head,
            "dirty": bool(status_short),
            "status": status_short,
            "changed_files": changed_files,
            "diff_stat": diff_stat,
            "has_remote": bool(first_remote),
            "remote_name": first_remote,
            "remote_url": remote_url,
        }

    repo_state = await asyncio.to_thread(inspect_repo)
    detected_blocker = session.blocker
    if not detected_blocker and session.output_summary:
        for line in session.output_summary.splitlines():
            s_line = line.strip()
            if re.search(r"(?i)(commit and push are blocked|cannot write to `?\.git`?|blocked:|permission denied|operation not permitted)", s_line):
                detected_blocker = s_line
                break

    suggested_steps: list[dict[str, str]] = []
    dirty = bool(repo_state.get("dirty"))
    changed_count = len(repo_state.get("changed_files") or [])
    if dirty:
        suggested_steps.append({
            "id": "host_commit",
            "kind": "host_commit",
            "label": f"Commit {changed_count} changed file{'s' if changed_count != 1 else ''}",
            "detail": "Commits directly on the host (bypasses agent .git sandbox restriction)",
        })
    from .session_loop import resolve_verification_command
    verif_cmd = resolve_verification_command(session)

    db = sm._db()
    evidence_rows = db.execute(
        "SELECT evidence_type, data FROM session_evidence WHERE session_id = ?", (session_id,)
    ).fetchall()
    has_git_ev = any(row["evidence_type"] == "git" for row in evidence_rows)
    has_verif_ev = any(
        row["evidence_type"] == "verification" and json.loads(row["data"] or "{}").get("exit_code") == 0
        for row in evidence_rows
    )

    from .decision import evaluate_session_triage
    triage = evaluate_session_triage(
        goal=session.goal or session.description or "",
        status=session.status.value,
        output_summary=session.output_summary,
        dirty=dirty,
        has_remote=bool(repo_state.get("has_remote")),
        has_git_evidence=has_git_ev,
        has_verification_evidence=has_verif_ev,
        verification_command=verif_cmd,
    )

    if verif_cmd:
        suggested_steps.append({
            "id": "run_verify",
            "kind": "host_verify",
            "label": f"Run `{verif_cmd}`",
            "detail": "Run independent verification and attach evidence",
        })
    suggested_steps.extend([
        {
            "id": "agent_tests",
            "kind": "agent_prompt",
            "label": "Add unit tests for fixes",
            "prompt": "Add targeted unit tests covering the changes and bug fixes made in this session, then run the test suite to verify.",
        },
        {
            "id": "agent_edge_cases",
            "kind": "agent_prompt",
            "label": "Audit remaining edge cases",
            "prompt": "Audit the modified files for any remaining edge cases, regressions, or performance bottlenecks and fix them.",
        },
    ])

    suggested_commit_message = ""
    cached_plan = None
    if dirty:
        from .commit_planner import collect_working_tree_changes, fast_suggested_commit_message
        snapshot = await asyncio.to_thread(collect_working_tree_changes, path)
        meta_plan = (session.metadata or {}).get("commit_plan")
        if (
            isinstance(meta_plan, dict)
            and meta_plan.get("fingerprint") == snapshot.fingerprint
            and meta_plan.get("commits")
        ):
            cached_plan = meta_plan
            suggested_commit_message = str(meta_plan["commits"][0].get("message") or "")
        if not suggested_commit_message:
            suggested_commit_message = await asyncio.to_thread(fast_suggested_commit_message, session, path)

    return {
        **repo_state,
        "suggested_commit_message": suggested_commit_message,
        "commit_plan": cached_plan,
        "detected_blocker": detected_blocker,
        "decision_triage": triage.get("results"),
        "suggested_next_steps": suggested_steps,
    }


class CommitPlanRequest(BaseModel):
    force: bool = False
    use_llm: bool = True


@app.post("/sessions/{session_id}/git-commit-plan")
async def plan_session_git_commits(session_id: str, body: CommitPlanRequest | None = None):
    """Analyze the actual diff and propose 1 or more logical commits with succinct messages."""
    from .commit_planner import collect_working_tree_changes, generate_commit_plan
    from .session_manager import get_session_manager

    sm = get_session_manager()
    session = sm.get(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")
    path = _session_effective_path(session)
    if not (path / ".git").exists():
        raise HTTPException(status_code=409, detail="Project is not a Git repository")

    force = bool(body and body.force)
    use_llm = True if body is None else bool(body.use_llm)

    if not force:
        snapshot = await asyncio.to_thread(collect_working_tree_changes, path)
        cached = (session.metadata or {}).get("commit_plan")
        if (
            isinstance(cached, dict)
            and snapshot.fingerprint
            and cached.get("fingerprint") == snapshot.fingerprint
            and cached.get("commits")
        ):
            return {**cached, "cached": True}

    plan = await asyncio.to_thread(generate_commit_plan, session, path, use_llm=use_llm)
    if plan.get("commits"):
        meta = dict(session.metadata or {})
        meta["commit_plan"] = plan
        session.metadata = meta
        sm._persist(session)
    return {**plan, "cached": False}


class PlannedCommitItem(BaseModel):
    message: str
    files: list[str] = Field(default_factory=list)


class SessionGitCommitRequest(BaseModel):
    message: str | None = None
    commits: list[PlannedCommitItem] | None = None
    push: bool = False


@app.post("/sessions/{session_id}/git-commit")
async def commit_session_git_changes(session_id: str, body: SessionGitCommitRequest | None = None):
    """Commit working tree changes (single or multi-commit logical plan) on the host and record Git evidence."""
    from .commit_planner import (
        collect_working_tree_changes,
        fast_suggested_commit_message,
        sanitize_commit_message,
    )
    from .session_manager import get_session_manager

    sm = get_session_manager()
    session = sm.get(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")
    path = _session_effective_path(session)
    if not (path / ".git").exists():
        raise HTTPException(status_code=409, detail="Project is not a Git repository")

    planned_items = [item for item in ((body.commits if body else None) or []) if item.message.strip()]
    want_push = bool(body and body.push)

    def perform_commit() -> dict:
        snapshot = collect_working_tree_changes(path)
        if not snapshot.files:
            raise ValueError("Working tree is already clean — nothing to commit")

        file_map = {cf.path: cf for cf in snapshot.files}
        all_changed_paths = [cf.path for cf in snapshot.files]
        total_diff_stat_res = subprocess.run(
            ["git", "diff", "--stat", "HEAD"], cwd=path, text=True, capture_output=True, timeout=15, check=False
        )
        total_diff_stat = total_diff_stat_res.stdout.strip()

        created_commits: list[dict] = []

        if planned_items:
            # Start from an unstaged index so each logical commit stages strictly its own files
            subprocess.run(["git", "reset", "-q"], cwd=path, text=True, capture_output=True, timeout=15, check=False)
            for item in planned_items:
                msg = sanitize_commit_message(item.message)
                if not msg:
                    continue
                target_paths: list[str] = []
                for raw_fp in item.files:
                    fp = raw_fp.strip()
                    if not fp or fp == ".rdc" or fp.startswith(".rdc/") or fp.startswith("/") or ".." in Path(fp).parts:
                        continue
                    cf = file_map.get(fp)
                    if cf and cf.old_path:
                        target_paths.append(cf.old_path)
                    target_paths.append(fp)

                if not target_paths:
                    continue

                add_res = subprocess.run(
                    ["git", "add", "-A", "--", *dict.fromkeys(target_paths)],
                    cwd=path,
                    text=True,
                    capture_output=True,
                    timeout=30,
                    check=False,
                )
                if add_res.returncode != 0:
                    raise RuntimeError(add_res.stderr.strip() or "git add failed")
                subprocess.run(
                    ["git", "reset", "-q", "HEAD", "--", ".rdc"],
                    cwd=path,
                    text=True,
                    capture_output=True,
                    timeout=15,
                    check=False,
                )
                staged_check = subprocess.run(
                    ["git", "diff", "--cached", "--name-only"],
                    cwd=path,
                    text=True,
                    capture_output=True,
                    timeout=15,
                    check=False,
                )
                staged_files = [ln.strip() for ln in staged_check.stdout.splitlines() if ln.strip()]
                if not staged_files:
                    continue

                stat_res = subprocess.run(
                    ["git", "diff", "--cached", "--stat"],
                    cwd=path,
                    text=True,
                    capture_output=True,
                    timeout=15,
                    check=False,
                )
                commit_res = subprocess.run(
                    ["git", "commit", "-m", msg],
                    cwd=path,
                    text=True,
                    capture_output=True,
                    timeout=30,
                    check=False,
                )
                if commit_res.returncode != 0:
                    raise RuntimeError(commit_res.stderr.strip() or commit_res.stdout.strip() or "git commit failed")

                sha = subprocess.run(
                    ["git", "rev-parse", "HEAD"], cwd=path, text=True, capture_output=True, timeout=15, check=False
                ).stdout.strip()
                created_commits.append({
                    "head": sha,
                    "short_head": sha[:8],
                    "message": msg,
                    "files": staged_files,
                    "diff_stat": stat_res.stdout.strip() or f"{len(staged_files)} files committed",
                })

            if not created_commits:
                raise ValueError("No valid files were staged from the commit plan")
        else:
            raw_msg = ((body.message if body else None) or "").strip()
            commit_msg = sanitize_commit_message(raw_msg) if raw_msg else fast_suggested_commit_message(session, path)
            add_res = subprocess.run(
                ["git", "add", "-A"], cwd=path, text=True, capture_output=True, timeout=30, check=False
            )
            if add_res.returncode != 0:
                raise RuntimeError(add_res.stderr.strip() or "git add failed")
            subprocess.run(
                ["git", "reset", "-q", "HEAD", "--", ".rdc"],
                cwd=path,
                text=True,
                capture_output=True,
                timeout=15,
                check=False,
            )
            commit_res = subprocess.run(
                ["git", "commit", "-m", commit_msg],
                cwd=path,
                text=True,
                capture_output=True,
                timeout=30,
                check=False,
            )
            if commit_res.returncode != 0:
                raise RuntimeError(commit_res.stderr.strip() or commit_res.stdout.strip() or "git commit failed")
            sha = subprocess.run(
                ["git", "rev-parse", "HEAD"], cwd=path, text=True, capture_output=True, timeout=15, check=False
            ).stdout.strip()
            created_commits.append({
                "head": sha,
                "short_head": sha[:8],
                "message": commit_msg,
                "files": all_changed_paths,
                "diff_stat": total_diff_stat or f"{len(all_changed_paths)} files committed",
            })

        head_sha = created_commits[-1]["head"]
        branch_res = subprocess.run(
            ["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=path, text=True, capture_output=True, timeout=15, check=False
        )
        branch = branch_res.stdout.strip() or "main"

        pushed = False
        push_detail = ""
        if want_push:
            remotes_res = subprocess.run(
                ["git", "remote"], cwd=path, text=True, capture_output=True, timeout=10, check=False
            )
            remotes = [r.strip() for r in remotes_res.stdout.splitlines() if r.strip()]
            if not remotes:
                push_detail = "Committed locally (no git remote is configured on this repository)."
            else:
                push_res = subprocess.run(
                    ["git", "push", remotes[0], branch],
                    cwd=path,
                    text=True,
                    capture_output=True,
                    timeout=60,
                    check=False,
                )
                if push_res.returncode == 0:
                    pushed = True
                    push_detail = f"Pushed to {remotes[0]}/{branch}."
                else:
                    push_detail = f"Committed locally, but push failed: {(push_res.stderr or push_res.stdout).strip()[:240]}"

        committed_files = list(dict.fromkeys(fp for c in created_commits for fp in c["files"]))
        summary_msg = (
            created_commits[0]["message"]
            if len(created_commits) == 1
            else f"{len(created_commits)} commits ({'; '.join(c['message'].splitlines()[0] for c in created_commits)})"
        )
        return {
            "head": head_sha,
            "short_head": head_sha[:8],
            "branch": branch,
            "message": summary_msg,
            "commits": created_commits,
            "changed_files": committed_files,
            "diff_stat": total_diff_stat or f"{len(committed_files)} files committed",
            "status": f"Committed {len(created_commits)} commit{'s' if len(created_commits) != 1 else ''} (HEAD {head_sha[:8]})",
            "pushed": pushed,
            "push_detail": push_detail,
        }

    try:
        result = await asyncio.to_thread(perform_commit)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc

    # Automatically record Git evidence on the session
    evidence_id = secrets.token_hex(16)
    db = sm._db()
    commit_count = len(result["commits"])
    ev_title = (
        f"Committed {result['short_head']} ({len(result['changed_files'])} files)"
        if commit_count == 1
        else f"Committed {commit_count} logical commits → {result['short_head']} ({len(result['changed_files'])} files)"
    )
    db.execute(
        """INSERT INTO session_evidence
           (id, session_id, evidence_type, title, data, source)
           VALUES (?, ?, 'git', ?, ?, 'rdc')""",
        (
            evidence_id,
            session_id,
            ev_title,
            json.dumps(result),
        ),
    )
    db.commit()

    # Clear any stale .git write blocker & cached commit plan, and record the commit note(s)
    if session.output_summary:
        cleaned_lines = [
            line for line in session.output_summary.splitlines()
            if not re.search(r"(?i)(commit and push are blocked|enable git write access)", line)
        ]
        cleaned_lines.append("")
        for c in result["commits"]:
            first_line = c["message"].splitlines()[0]
            note = f"✓ Host commit `{c['short_head']}` on `{result['branch']}`: {first_line}"
            cleaned_lines.append(note)
        if result.get("push_detail"):
            cleaned_lines[-1] += f" ({result['push_detail']})"
        session.output_summary = "\n".join(cleaned_lines).strip()
    meta = dict(session.metadata or {})
    meta.pop("commit_plan", None)
    session.metadata = meta
    session.blocker = None
    sm._persist(session)
    sm.log_event(
        session,
        "session.git_committed",
        {
            "head": result["short_head"],
            "commits": [{"head": c["short_head"], "message": c["message"]} for c in result["commits"]],
            "message": result["message"],
            "pushed": result["pushed"],
        },
    )

    return {"success": True, "evidence_id": evidence_id, **result}


class VerificationRequest(BaseModel):
    command: str | None = None


@app.post("/sessions/{session_id}/evidence/verification")
async def run_session_verification(session_id: str, body: VerificationRequest):
    from .session_loop import run_verification_sync
    from .session_manager import get_session_manager

    sm = get_session_manager()
    session = sm.get(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")
    try:
        res = await asyncio.to_thread(
            run_verification_sync,
            session,
            body.command,
            source="rdc",
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except TimeoutError as exc:
        raise HTTPException(status_code=408, detail=str(exc)) from exc

    if res.get("data", {}).get("exit_code") == 0:
        fresh = sm.get(session_id) or session
        meta = dict(fresh.metadata or {})
        loop_meta = meta.get("loop")
        if isinstance(loop_meta, dict):
            meta["loop"] = {
                **loop_meta,
                "status": "passed",
                "exit_reason": "success",
                "last_exit_code": 0,
                "last_summary": str(res["data"].get("concise_feedback") or "")[:300],
            }
            fresh.metadata = meta
        fresh.blocker = None
        sm._persist(fresh)

    return res


@app.get("/sessions/{session_id}/criteria")
async def list_session_criteria(session_id: str):
    from .session_manager import get_session_manager
    if not get_session_manager().get(session_id):
        raise HTTPException(status_code=404, detail="Session not found")
    rows = get_session_manager()._db().execute(
        "SELECT * FROM session_criteria WHERE session_id = ? ORDER BY criterion_index", (session_id,)
    ).fetchall()
    return [_decode_session_row(row) for row in rows]


@app.get("/sessions/{session_id}/approvals")
async def list_session_approvals(session_id: str):
    from .session_manager import get_session_manager
    if not get_session_manager().get(session_id):
        raise HTTPException(status_code=404, detail="Session not found")
    rows = get_session_manager()._db().execute(
        "SELECT * FROM session_approvals WHERE session_id = ? ORDER BY requested_at", (session_id,)
    ).fetchall()
    return [_decode_session_row(row) for row in rows]


class ApprovalDecisionRequest(BaseModel):
    decision: str
    reason: str | None = None


@app.post("/sessions/{session_id}/approvals/{approval_id}/decide")
async def decide_session_approval(
    session_id: str, approval_id: str, body: ApprovalDecisionRequest, request: Request,
):
    if body.decision not in {"approved", "rejected"}:
        raise HTTPException(status_code=422, detail="Decision must be approved or rejected")
    from .session_manager import SessionStatus, get_session_manager
    manager = get_session_manager()
    session = manager.get(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")
    row = manager._db().execute(
        "SELECT * FROM session_approvals WHERE id = ? AND session_id = ?", (approval_id, session_id)
    ).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Approval not found")
    if row["status"] != "pending":
        return _decode_session_row(row)
    token_info = getattr(request.state, "token_info", None)
    manager._db().execute(
        """UPDATE session_approvals SET status = ?, decided_by = ?, decision_reason = ?,
           decided_at = ? WHERE id = ?""",
        (body.decision, token_info.id if token_info else None, body.reason,
         datetime.now().isoformat(), approval_id),
    )
    manager._db().commit()
    details = json.loads(row["details"] or "{}")
    terminal_id = details.get("terminal_id")
    if terminal_id:
        from .terminal import get_terminal_manager
        get_terminal_manager().write(terminal_id, b"y\n" if body.decision == "approved" else b"n\n")
    session.control_owner = "agent"
    session.blocker = None
    manager._persist(session)
    manager.update_status(session.id, SessionStatus.RUNNING)
    manager.log_event(session, "session.approval_decided", {"approval_id": approval_id, "decision": body.decision})
    updated = manager._db().execute("SELECT * FROM session_approvals WHERE id = ?", (approval_id,)).fetchone()
    return _decode_session_row(updated)


class SessionGuidanceRequest(BaseModel):
    guidance: str = ""


@app.post("/sessions/{session_id}/take-control")
async def take_session_control(session_id: str):
    from .session_manager import SessionStatus, get_session_manager
    manager = get_session_manager()
    session = manager.get(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")
    if session.status not in {SessionStatus.RUNNING, SessionStatus.WAITING}:
        raise HTTPException(status_code=409, detail=f"Cannot take control while {session.status.value}")
    session.control_owner = "human"
    manager._persist(session)
    manager.log_event(session, "session.control_taken", {})
    return _session_response(session)


@app.post("/sessions/{session_id}/return-control")
async def return_session_control(session_id: str, body: SessionGuidanceRequest):
    from .session_manager import SessionStatus, get_session_manager
    manager = get_session_manager()
    session = manager.get(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")
    if session.control_owner != "human":
        raise HTTPException(status_code=409, detail="Human does not own control")
    if session.status not in {SessionStatus.RUNNING, SessionStatus.WAITING}:
        raise HTTPException(status_code=409, detail=f"Cannot return control while {session.status.value}")
    guidance = body.guidance.strip()
    if guidance and session.terminal_ids:
        from .terminal import get_terminal_manager
        get_terminal_manager().write(session.terminal_ids[0], f"{guidance}\n".encode())
    session.control_owner = "agent"
    session.status = SessionStatus.RUNNING
    session.blocker = None
    manager._persist(session)
    manager.resolve_terminal_approvals(session.id, decided_by="return-control")
    manager.log_event(session, "session.control_returned", {"guidance": guidance})
    return _session_response(session)


class CriterionDecisionRequest(BaseModel):
    status: str
    note: str | None = None
    evidence_ids: list[str] = Field(default_factory=list)


@app.put("/sessions/{session_id}/criteria/{criterion_index}")
async def decide_session_criterion(
    session_id: str, criterion_index: int, body: CriterionDecisionRequest, request: Request,
):
    if body.status not in {"passed", "failed", "waived"}:
        raise HTTPException(status_code=422, detail="Invalid criterion status")
    token_info = getattr(request.state, "token_info", None)
    from .session_manager import get_session_manager
    db = get_session_manager()._db()
    cursor = db.execute(
        """UPDATE session_criteria SET status = ?, note = ?, evidence_ids = ?,
           evaluated_by = ?, evaluated_at = ? WHERE session_id = ? AND criterion_index = ?""",
        (body.status, body.note, json.dumps(body.evidence_ids), token_info.id if token_info else None,
         datetime.now().isoformat(), session_id, criterion_index),
    )
    db.commit()
    if cursor.rowcount == 0:
        raise HTTPException(status_code=404, detail="Criterion not found")
    return {"status": body.status}


class CompleteSessionRequest(BaseModel):
    override: bool = False
    note: str = ""


@app.post("/sessions/{session_id}/complete")
async def complete_session(session_id: str, body: CompleteSessionRequest | None = None):
    """Manually mark a session as done — kills terminals and generates summary."""
    from .session_manager import get_session_manager, SessionStatus
    from .terminal import get_terminal_manager
    sm = get_session_manager()
    tm = get_terminal_manager()
    s = sm.get(session_id)
    if not s:
        raise HTTPException(status_code=404, detail="Session not found")
    if (s.metadata or {}).get("supervised"):
        review_mode = _session_review_mode(s)
        evidence_rows = sm._db().execute(
            "SELECT evidence_type, data FROM session_evidence WHERE session_id = ?", (session_id,)
        ).fetchall()
        has_git = any(row["evidence_type"] == "git" for row in evidence_rows)
        has_passing_verification = any(
            row["evidence_type"] == "verification"
            and json.loads(row["data"] or "{}").get("exit_code") == 0
            for row in evidence_rows
        )
        criteria_rows = sm._db().execute(
            "SELECT status FROM session_criteria WHERE session_id = ?", (session_id,)
        ).fetchall()
        unresolved = [row["status"] for row in criteria_rows if row["status"] not in {"passed", "waived"}]
        missing = []
        if review_mode == "implementation" and not has_git:
            missing.append("Git evidence")
        if review_mode == "implementation" and not has_passing_verification:
            missing.append("passing verification evidence")
        if unresolved:
            missing.append("resolved acceptance criteria")
        from .session_loop import loop_acceptance_block
        blocked = loop_acceptance_block(s)
        if blocked:
            missing.append(blocked)
        if missing:
            note = (body.note if body else "").strip() or "Accepted by operator"
            now = datetime.now().isoformat()
            sm._db().execute(
                """UPDATE session_criteria SET status = 'waived', note = ?, evaluated_by = 'operator-accept', evaluated_at = ?
                   WHERE session_id = ? AND status NOT IN ('passed', 'waived')""",
                (note, now, session_id),
            )
            sm._db().commit()
            risk = f"Accepted with advisory warnings ({', '.join(missing)}): {note}"
            s.unresolved_risks = [*s.unresolved_risks, risk]
            s.metadata = {**(s.metadata or {}), "review_override": {"note": note, "missing": missing, "accepted_at": now}}
            sm._persist(s)
            sm.log_event(s, "session.review_accepted_with_warnings", {"note": note, "missing": missing})
    # Save terminal log before killing
    sm._save_terminal_log(s)
    # Kill associated terminals
    for tid in s.terminal_ids:
        try:
            tm.destroy(tid)
        except Exception:
            pass
    summary = await sm._generate_summary(s)
    sm.update_status(session_id, SessionStatus.COMPLETED, output_summary=summary)
    sm.stop_monitor(session_id)
    # Post completion to channel
    try:
        from .utils import get_channel_manager
        cm = get_channel_manager()
        components = [{"type": "task_card", "title": s.description[:80], "status": "done", "project": s.project}]
        if summary:
            preview = summary.strip()
            if len(preview) > 240:
                preview = preview[:237].rstrip() + "…"
            components.append({"type": "text", "content": preview})
        cm.post_message(s.channel_id, role="system", content="Session completed.",
            metadata={"type": "a2ui", "activity": True, "session_id": s.id, "components": components})
    except Exception:
        pass
    return {"success": True, "session_id": session_id}


@app.post("/sessions/{session_id}/cancel")
async def cancel_session(session_id: str):
    """Permanently stop active execution while retaining its audit record."""
    from .session_controls import SessionControlError, cancel_session as cancel

    try:
        session = cancel(session_id)
    except SessionControlError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    return _session_response(session)


class UpdateSessionRequest(BaseModel):
    description: str


@app.patch("/sessions/{session_id}")
async def update_session(session_id: str, body: UpdateSessionRequest):
    """Rename or pivot a session's goal description without restarting its worktree."""
    from .session_manager import get_session_manager

    sm = get_session_manager()
    s = sm.get(session_id)
    if not s:
        raise HTTPException(status_code=404, detail="Session not found")
    new_desc = (body.description or "").strip()
    if not new_desc:
        raise HTTPException(status_code=400, detail="Goal description cannot be empty")
    s.description = new_desc
    sm._persist(s)
    sm.log_event(s, "session.pivoted", {"description": new_desc})
    return _session_response(s)


@app.post("/sessions/{session_id}/discard")
async def discard_session(session_id: str):
    """One-click abandon: stop terminals, remove isolated worktree, cancel, and archive."""
    from .session_manager import get_session_manager, SessionStatus
    from .terminal import get_terminal_manager

    sm = get_session_manager()
    tm = get_terminal_manager()
    s = sm.get(session_id)
    if not s:
        raise HTTPException(status_code=404, detail="Session not found")

    sm.stop_monitor(session_id)
    for tid in list(s.terminal_ids):
        try:
            tm.destroy(tid)
        except Exception:
            pass

    # Clean up isolated worktree if one was created for this session
    wt_path = s.worktree_path or (s.metadata or {}).get("worktree_path")
    if wt_path:
        try:
            from .worktree import get_worktree_manager
            get_worktree_manager().cleanup_worktree(session_id, worktree_path=Path(str(wt_path)))
        except Exception:
            pass

    if s.status not in (SessionStatus.COMPLETED, SessionStatus.CANCELLED):
        sm.update_status(session_id, SessionStatus.CANCELLED)
    s = sm.get(session_id) or s
    s.metadata = {**(s.metadata or {}), "archived": True, "archived_at": datetime.now().isoformat()}
    sm._persist(s)
    sm.log_event(s, "session.discarded", {})
    return {"success": True, "session": _session_response(s)}


@app.post("/sessions/{session_id}/restore-review")
async def restore_session_review(session_id: str):
    """Recover a cancelled Session whose agent had already delivered an outcome."""
    from .session_manager import get_session_manager, SessionStatus
    manager = get_session_manager()
    session = manager.get(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")
    if session.status != SessionStatus.CANCELLED or not session.output_summary:
        raise HTTPException(status_code=409, detail="Only a cancelled Session with a recorded outcome can restore review")
    session.completed_at = None
    session.blocker = None
    manager.update_status(session.id, SessionStatus.VERIFYING, output_summary=session.output_summary)
    manager.log_event(session, "session.review_restored", {})
    return _session_response(manager.get(session_id))


class ArchiveSessionRequest(BaseModel):
    session_ids: list[str] = Field(default_factory=list)


@app.post("/sessions/{session_id}/archive")
async def archive_session(session_id: str, body: ArchiveSessionRequest | None = None):
    """Archive a goal session (and any sibling runs passed in session_ids) to declutter the board."""
    from .session_manager import SessionStatus, get_session_manager

    sm = get_session_manager()
    target_ids = list(dict.fromkeys([session_id, *((body.session_ids if body else []) or [])]))
    primary = sm.get(session_id)
    if not primary:
        raise HTTPException(status_code=404, detail="Session not found")

    now = datetime.now().isoformat()
    archived: list[str] = []
    for sid in target_ids:
        sess = sm.get(sid)
        if not sess:
            continue
        status_val = sess.status.value if isinstance(sess.status, SessionStatus) else str(sess.status)
        if status_val in (SessionStatus.RUNNING.value, SessionStatus.WAITING.value):
            if sid == session_id:
                raise HTTPException(status_code=409, detail="Stop the running goal before archiving")
            continue
        meta = dict(sess.metadata or {})
        meta["archived_at"] = now
        sess.metadata = meta
        sm._persist(sess)
        sm.log_event(sess, "session.archived", {"archived_at": now})
        archived.append(sid)

    return {"archived": archived, "archived_at": now, "session": _session_response(sm.get(session_id) or primary)}


@app.post("/sessions/{session_id}/unarchive")
async def unarchive_session(session_id: str, body: ArchiveSessionRequest | None = None):
    """Restore an archived goal session (and any sibling runs) back to the active board."""
    from .session_manager import get_session_manager

    sm = get_session_manager()
    target_ids = list(dict.fromkeys([session_id, *((body.session_ids if body else []) or [])]))
    primary = sm.get(session_id)
    if not primary:
        raise HTTPException(status_code=404, detail="Session not found")

    restored: list[str] = []
    for sid in target_ids:
        sess = sm.get(sid)
        if not sess:
            continue
        meta = dict(sess.metadata or {})
        meta.pop("archived_at", None)
        sess.metadata = meta
        sm._persist(sess)
        sm.log_event(sess, "session.unarchived", {})
        restored.append(sid)

    return {"restored": restored, "session": _session_response(sm.get(session_id) or primary)}


@app.delete("/sessions/{session_id}")
async def delete_session(session_id: str):
    """Delete a session and its events."""
    from .session_manager import get_session_manager
    sm = get_session_manager()
    s = sm.get(session_id)
    if not s:
        raise HTTPException(status_code=404, detail="Session not found")
    sm.stop_monitor(session_id)
    db = sm._db()
    db.execute("DELETE FROM session_terminals WHERE session_id = ?", (session_id,))
    db.execute("DELETE FROM events WHERE mission_id = ?", (session_id,))
    db.execute("DELETE FROM sessions WHERE id = ?", (session_id,))
    db.commit()
    sm._sessions.pop(session_id, None)
    # Remove log file
    try:
        from .utils import get_rdc_home
        log_file = get_rdc_home() / "sessions" / f"{session_id}.log"
        if log_file.exists():
            log_file.unlink()
    except Exception:
        pass
    return {"success": True}


class RetrySessionRequest(BaseModel):
    provider: str | None = None


def _session_execution_prompt(session) -> str:
    from .supervised_sessions import session_execution_prompt

    return session_execution_prompt(session)


class AssignStagedAgentRequest(BaseModel):
    provider: str


@app.patch("/sessions/{session_id}/agent")
async def assign_staged_session_agent(session_id: str, body: AssignStagedAgentRequest):
    """Change the agent on a staged goal without starting it."""
    from .supervised_sessions import assign_staged_agent

    try:
        session = assign_staged_agent(session_id, body.provider)
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    except RuntimeError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    return _session_response(session)


@app.post("/sessions/{session_id}/start")
@app.post("/sessions/{session_id}/retry")
async def retry_session(session_id: str, body: RetrySessionRequest | None = None):
    """Start or run a proposed/staged/failed/cancelled session with a fresh terminal."""
    from .supervised_sessions import start_supervised_session

    try:
        return start_supervised_session(
            session_id,
            provider=body.provider if body else None,
        )
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except RuntimeError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


class SessionInstructionRequest(BaseModel):
    instruction: str


@app.post("/sessions/{session_id}/instructions")
async def instruct_session(session_id: str, body: SessionInstructionRequest):
    """Append a durable follow-up and resume work in the same RDC Session."""
    from .session_controls import SessionControlError, instruct_session as instruct

    try:
        return instruct(session_id, body.instruction)
    except SessionControlError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


class SessionSteerRequest(BaseModel):
    guidance: str


@app.post("/sessions/{session_id}/steer")
async def steer_session(session_id: str, body: SessionSteerRequest):
    """Queue mid-flight steering for a running session, or immediately resume a paused/stalled session."""
    from .session_controls import SessionControlError, instruct_session as instruct
    from .session_loop import get_pending_steers, queue_session_steer
    from .session_manager import SessionStatus, get_session_manager

    guidance = body.guidance.strip()
    if not guidance:
        raise HTTPException(status_code=422, detail="Steering guidance is required")

    sm = get_session_manager()
    session = sm.get(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")

    status = session.status if isinstance(session.status, SessionStatus) else SessionStatus(str(session.status))
    if status in (SessionStatus.RUNNING, SessionStatus.WAITING, SessionStatus.PENDING):
        try:
            entry = queue_session_steer(session, guidance)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {
            "mode": "queued",
            "steer": entry,
            "pending_steers": get_pending_steers(session),
            "session": _session_response(session),
        }

    try:
        result = instruct(session_id, guidance)
    except SessionControlError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    return {
        "mode": "applied",
        "result": result,
    }


# ── Native Agent Herd Lifecycle Endpoints ───────────────────────────────────

class SpawnAgentWorkerRequest(BaseModel):
    channel_id: str
    project: str
    provider: str = "orchestrated"
    name: str | None = None
    auto_drain: bool = False
    context_mode: str = "warm"
    start_terminal: bool = False


class AgentSendRequest(BaseModel):
    text: str
    task_id: str | None = None


class UpdateAgentWorkerRequest(BaseModel):
    name: str | None = None
    auto_drain: bool | None = None
    context_mode: str | None = None


class AssignAgentSessionRequest(BaseModel):
    session_id: str


class AgentChatRequest(BaseModel):
    message: str


class CreateAgentTaskRequest(BaseModel):
    channel_id: str
    project: str
    title: str
    agent_id: str | None = None
    status: str = "todo"


class UpdateAgentTaskRequest(BaseModel):
    title: str | None = None
    status: str | None = None
    result_note: str | None = None
    agent_id: str | None = None


@app.get("/herd/agents")
async def list_agent_workers(
    channel_id: str | None = None,
    project: str | None = None,
    include_stopped: bool = False,
):
    """List persistent Agent Workers in the Herd."""
    from .agent_herd import get_agent_herd_manager

    workers = get_agent_herd_manager().list_workers(
        channel_id=channel_id,
        project=project,
        include_stopped=include_stopped,
    )
    return [w.to_dict() for w in workers]


@app.get("/herd/agents/{agent_id}")
async def get_agent_worker(agent_id: str):
    """Get a single Agent Worker with its chat messages and live terminal ID."""
    from .agent_herd import get_agent_herd_manager

    worker = get_agent_herd_manager().get(agent_id)
    if not worker:
        raise HTTPException(status_code=404, detail="Agent worker not found")
    return worker.to_dict()


@app.post("/herd/agents")
async def spawn_agent_worker(body: SpawnAgentWorkerRequest):
    """Spawn / warm up a resident Agent Worker on a workstream and project."""
    from .agent_herd import get_agent_herd_manager

    if not body.channel_id.strip() or not body.project.strip():
        raise HTTPException(status_code=422, detail="channel_id and project are required")
    herd = get_agent_herd_manager()
    worker = herd.spawn_worker(
        channel_id=body.channel_id.strip(),
        project=body.project.strip(),
        provider=body.provider,
        name=body.name,
        auto_drain=body.auto_drain,
        context_mode=body.context_mode,
    )
    if body.start_terminal:
        try:
            ensured = herd.ensure_interactive_terminal(worker.id)
            return ensured["worker"]
        except Exception:
            pass
    return worker.to_dict()


@app.post("/herd/agents/{agent_id}/send")
async def send_text_to_agent_worker(agent_id: str, body: AgentSendRequest):
    """Paste text and press Enter in the agent's live terminal (like `hc send`)."""
    from .agent_herd import get_agent_herd_manager

    try:
        return get_agent_herd_manager().send_to_worker(agent_id, body.text, task_id=body.task_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.post("/herd/agents/{agent_id}/pull-task")
async def pull_next_task_for_agent_worker(agent_id: str):
    """Claim the next Todo task card on the board and send it into the agent's live terminal."""
    from .agent_herd import get_agent_herd_manager

    try:
        return get_agent_herd_manager().pull_next_task_for_worker(agent_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@app.post("/herd/agents/{agent_id}/chat")
async def chat_with_agent_worker(agent_id: str, body: AgentChatRequest):
    """Send a direct prompt/instruction to a Resident Agent in Agent Mode."""
    from .agent_herd import get_agent_herd_manager

    try:
        return get_agent_herd_manager().chat_with_worker(agent_id, body.message)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.post("/herd/agents/{agent_id}/terminal")
async def ensure_agent_worker_terminal(agent_id: str):
    """Return an active interactive CLI terminal for this agent, spawning one if needed."""
    from .agent_herd import get_agent_herd_manager

    try:
        return get_agent_herd_manager().ensure_interactive_terminal(agent_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.get("/herd/tasks")
async def list_agent_tasks(
    channel_id: str | None = None,
    project: str | None = None,
    agent_id: str | None = None,
):
    """List tasks on the Agent Mode Task Board."""
    from .agent_herd import get_agent_herd_manager

    cards = get_agent_herd_manager().list_tasks(
        channel_id=channel_id,
        project=project,
        agent_id=agent_id,
    )
    return [c.to_dict() for c in cards]


@app.post("/herd/tasks")
async def create_agent_task(body: CreateAgentTaskRequest):
    """Add a task card to the Agent Mode Task Board."""
    from .agent_herd import get_agent_herd_manager

    try:
        card = get_agent_herd_manager().create_task(
            channel_id=body.channel_id.strip(),
            project=body.project.strip(),
            title=body.title,
            agent_id=body.agent_id,
            status=body.status,
            created_by="user",
        )
        return card.to_dict()
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.patch("/herd/tasks/{task_id}")
async def update_agent_task(task_id: str, body: UpdateAgentTaskRequest):
    """Update a task card on the Agent Mode Task Board."""
    from .agent_herd import get_agent_herd_manager

    try:
        card = get_agent_herd_manager().update_task(
            task_id,
            title=body.title,
            status=body.status,
            result_note=body.result_note,
            agent_id=body.agent_id,
        )
        return card.to_dict()
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.delete("/herd/tasks/{task_id}")
async def delete_agent_task(task_id: str):
    """Delete a task card from the Agent Mode Task Board."""
    from .agent_herd import get_agent_herd_manager

    ok = get_agent_herd_manager().delete_task(task_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Task not found")
    return {"deleted": True, "id": task_id}


@app.patch("/herd/agents/{agent_id}")
async def update_agent_worker(agent_id: str, body: UpdateAgentWorkerRequest):
    """Update an Agent Worker's name, auto_drain toggle, or context_mode."""
    from .agent_herd import get_agent_herd_manager

    try:
        worker = get_agent_herd_manager().update_worker(
            agent_id,
            name=body.name,
            auto_drain=body.auto_drain,
            context_mode=body.context_mode,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return worker.to_dict()


@app.post("/herd/agents/{agent_id}/reset-context")
async def reset_agent_worker_context(agent_id: str):
    """Reset an Agent Worker's context window so its next session starts fresh."""
    from .agent_herd import get_agent_herd_manager

    try:
        worker = get_agent_herd_manager().reset_context(agent_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return worker.to_dict()


@app.post("/herd/agents/{agent_id}/assign")
async def assign_session_to_agent_worker(agent_id: str, body: AssignAgentSessionRequest):
    """Assign a staged or existing session to a specific Agent Worker and start it."""
    from .agent_herd import get_agent_herd_manager

    try:
        return get_agent_herd_manager().assign_session(agent_id, body.session_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.post("/herd/agents/{agent_id}/stop")
async def stop_agent_worker(agent_id: str):
    """Stop a resident Agent Worker and interrupt any active session."""
    from .agent_herd import get_agent_herd_manager

    try:
        worker = get_agent_herd_manager().stop_worker(agent_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return worker.to_dict()


@app.delete("/herd/agents/{agent_id}")
async def delete_agent_worker(agent_id: str):
    """Remove an Agent Worker from the Herd."""
    from .agent_herd import get_agent_herd_manager

    ok = get_agent_herd_manager().delete_worker(agent_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Agent worker not found")
    return {"deleted": True, "id": agent_id}


@app.patch("/channels/{channel_id}")
async def update_channel(channel_id: str, request: Request):
    """Update a channel (rename, toggle auto-mode, set budget)."""
    from .channel_manager import get_channel_manager
    cm = get_channel_manager()
    ch = cm.get_channel(channel_id)
    if not ch:
        raise HTTPException(status_code=404, detail="Channel not found")

    body = await request.json()
    if "name" in body:
        cm.rename_channel(channel_id, body["name"])
    if "auto_mode" in body:
        cm.set_auto_mode(channel_id, bool(body["auto_mode"]))
    if "token_budget" in body:
        cm.db.execute(
            "UPDATE channels SET token_budget = ? WHERE id = ?",
            (body["token_budget"], channel_id),
        )
        cm.db.commit()
    if "collection_id" in body and body["collection_id"]:
        target_coll = body["collection_id"]
        if target_coll != ch.collection_id:
            if ch.id == "ch-system" or ch.type.value == "system":
                raise HTTPException(status_code=403, detail="Cannot change collection of system channel")
            linked_rows = cm.db.execute("SELECT project_id FROM channel_projects WHERE channel_id = ?", (channel_id,)).fetchall()
            if linked_rows:
                raise HTTPException(status_code=422, detail="move_projects_instead")
            cm.db.execute(
                "UPDATE channels SET collection_id = ? WHERE id = ?",
                (target_coll, channel_id),
            )
            cm.db.commit()
            ch.collection_id = target_coll
    if "project_ids" in body and isinstance(body["project_ids"], list):
        from .db.repositories import ProjectRepository
        from .channel_manager import assert_link_allowed
        repo = ProjectRepository()
        resolved_pids = []
        for name_or_id in body["project_ids"]:
            proj = repo.get(name_or_id)
            if proj:
                try:
                    assert_link_allowed(ch, proj)
                except ValueError as e:
                    raise HTTPException(status_code=422, detail=str(e)) from e
                resolved_pids.append(proj.id)
        cm.db.execute("DELETE FROM channel_projects WHERE channel_id = ?", (channel_id,))
        for pid in resolved_pids:
            cm.db.execute(
                "INSERT OR IGNORE INTO channel_projects (channel_id, project_id) VALUES (?, ?)",
                (channel_id, pid),
            )
        cm.db.commit()

    return {"success": True}


@app.post("/channels/{channel_id}/archive")
async def archive_channel(channel_id: str):
    """Archive a channel."""
    from .channel_manager import get_channel_manager
    cm = get_channel_manager()
    cm.archive_channel(channel_id)
    return {"success": True}


@app.delete("/channels/{channel_id}")
async def delete_channel(channel_id: str):
    """Permanently delete a channel and its messages."""
    from .channel_manager import get_channel_manager
    cm = get_channel_manager()
    ch = cm.get_channel(channel_id)
    if not ch:
        raise HTTPException(status_code=404, detail="Channel not found")
    if ch.type.value == "system":
        raise HTTPException(status_code=403, detail="Cannot delete system channels")
    # Delete messages, terminal links, and the channel itself
    cm.db.execute("DELETE FROM channel_messages WHERE channel_id = ?", (channel_id,))
    cm.db.execute("DELETE FROM terminal_channels WHERE channel_id = ?", (channel_id,))
    cm.db.execute("DELETE FROM channel_projects WHERE channel_id = ?", (channel_id,))
    cm.db.execute("DELETE FROM channels WHERE id = ?", (channel_id,))
    cm.db.commit()
    return {"success": True}


# ── Channel Projects ──

@app.post("/channels/{channel_id}/projects")
async def add_project_to_channel(channel_id: str, request: Request):
    """Link a project to a channel."""
    from .channel_manager import get_channel_manager, assert_link_allowed
    from .db.repositories import ProjectRepository

    body = await request.json()
    project_name = body.get("project_name", "")
    if not project_name:
        raise HTTPException(status_code=400, detail="project_name is required")

    repo = ProjectRepository()
    proj = repo.get(project_name)
    if not proj:
        raise HTTPException(status_code=404, detail=f"Project not found: {project_name}")

    cm = get_channel_manager()
    ch = cm.get_channel(channel_id)
    if not ch:
        raise HTTPException(status_code=404, detail="Channel not found")

    try:
        assert_link_allowed(ch, proj)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e

    cm.db.execute(
        "INSERT OR IGNORE INTO channel_projects (channel_id, project_id) VALUES (?, ?)",
        (channel_id, proj.id),
    )
    cm.db.commit()
    return {"success": True, "project_id": proj.id, "project_name": proj.name}


@app.delete("/channels/{channel_id}/projects/{project_name}")
async def remove_project_from_channel(channel_id: str, project_name: str):
    """Unlink a project from a channel."""
    from .channel_manager import get_channel_manager
    from .db.repositories import ProjectRepository

    repo = ProjectRepository()
    proj = repo.get(project_name)
    if not proj:
        raise HTTPException(status_code=404, detail=f"Project not found: {project_name}")

    cm = get_channel_manager()
    cm.db.execute(
        "DELETE FROM channel_projects WHERE channel_id = ? AND project_id = ?",
        (channel_id, proj.id),
    )
    cm.db.commit()
    return {"success": True}


# ── Channel Messages ──

@app.get("/channels/{channel_id}/messages")
async def list_channel_messages(channel_id: str, limit: int = 50, before: str | None = None):
    """List messages in a channel (chronological order)."""
    from .channel_manager import get_channel_manager
    cm = get_channel_manager()
    messages = cm.list_messages(channel_id, limit=limit, before=before)
    return [
        {
            "id": m.id,
            "channel_id": m.channel_id,
            "role": m.role.value,
            "content": m.content,
            "metadata": m.metadata,
            "created_at": m.created_at.isoformat(),
        }
        for m in messages
    ]


@app.delete("/channels/{channel_id}/messages")
async def clear_channel_messages(channel_id: str, through_id: str = Body(embed=True, min_length=1)):
    """Clear this workstream's shared Control log through a confirmed message."""
    from .channel_manager import get_channel_manager

    cleared = get_channel_manager().clear_messages(channel_id, through_id)
    if not cleared:
        raise HTTPException(409, "Log changed. Refresh and try again.")
    await get_state_machine()._broadcast_event("channel_message", {"channel_id": channel_id})
    return {"cleared": cleared}


@app.post("/channels/{channel_id}/messages")
async def post_channel_message(channel_id: str, request: Request):
    """Post a message to a channel."""
    from .channel_manager import get_channel_manager
    from .db.models import ChannelMessageRole

    body = await request.json()
    content = body.get("content", "")
    if not content:
        raise HTTPException(status_code=400, detail="content is required")

    cm = get_channel_manager()
    msg = cm.post_message(
        channel_id=channel_id,
        role=ChannelMessageRole(body.get("role", "user")),
        content=content,
        metadata=body.get("metadata"),
    )
    return {
        "id": msg.id,
        "channel_id": msg.channel_id,
        "role": msg.role.value,
        "content": msg.content,
        "created_at": msg.created_at.isoformat(),
    }


# ── Channel Terminals ──

@app.post("/channels/{channel_id}/terminals")
async def link_terminal_to_channel(channel_id: str, request: Request):
    """Link a terminal to a channel."""
    from .channel_manager import get_channel_manager
    body = await request.json()
    terminal_id = body.get("terminal_id", "")
    if not terminal_id:
        raise HTTPException(status_code=400, detail="terminal_id is required")

    cm = get_channel_manager()
    cm.link_terminal(terminal_id, channel_id)
    return {"success": True}


@app.get("/channels/{channel_id}/terminals")
async def get_channel_terminals(channel_id: str):
    """Get terminal IDs linked to a channel."""
    from .channel_manager import get_channel_manager
    cm = get_channel_manager()
    return {"terminal_ids": cm.get_channel_terminals(channel_id)}


# ── Events ──

@app.get("/events/search")
async def search_events(
    q: str | None = None,
    type: str | None = None,
    channel_id: str | None = None,
    limit: int = 50,
):
    """Search the event store."""
    from .channel_manager import get_channel_manager
    cm = get_channel_manager()
    events = cm.search_events(query=q, type=type, channel_id=channel_id, limit=limit)
    return [
        {
            "id": e.id,
            "timestamp": e.timestamp.isoformat(),
            "type": e.type,
            "channel_id": e.channel_id,
            "project_id": e.project_id,
            "mission_id": e.mission_id,
            "data": e.data,
        }
        for e in events
    ]


# =============================================================================
# SPA catch-all — MUST be last so API routes take priority
# =============================================================================

@app.api_route("/{path:path}", methods=["GET", "HEAD"])
async def react_spa(path: str = ""):
    """Serve the React frontend SPA for all non-API routes."""
    # Skip API-like paths (they should have been handled above)
    index = FRONTEND_DIST / "index.html"
    if index.exists():
        return FileResponse(str(index), headers={"Cache-Control": "no-cache, no-store, must-revalidate"})
    return HTMLResponse("<h1>Frontend not built. Run: cd frontend && npm run build</h1>", status_code=404)


def create_app() -> FastAPI:
    """Create and return the FastAPI app."""
    return app


def run_server(host: str = "127.0.0.1", port: int = 8420):
    """Run the server."""
    import uvicorn
    uvicorn.run(
        app,
        host=host,
        port=port,
        proxy_headers=os.environ.get("RDC_TRUST_PROXY") == "1",
    )
