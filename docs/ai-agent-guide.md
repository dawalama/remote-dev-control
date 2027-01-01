# AI Agent Guide

Instructions for AI assistants (Claude, Cursor, GPT, etc.) working with RDC (Remote Dev Ctrl).

This guide covers two contexts:
1. **CLI context** — When you have shell access and can run `rdc` commands
2. **Dashboard context** — When the user is interacting via the web dashboard and you're operating as an orchestrated agent

---

## System Overview

RDC is a command center for AI-assisted development:

- **Server** (`rdc server start`) — FastAPI backend on port 8420
- **Dashboard** — React web UI with desktop, mobile, and kiosk layouts
- **CLI** (`rdc`) — Direct terminal access to all features
- **MCP Server** (`rdc-mcp`) — Model Context Protocol for IDE integration
- **SQLite databases** at `~/.rdc/data/` — projects, tasks, logs, auth

---

## CLI Quick Reference

```bash
rdc --version                         # Check the installed CLI
rdc collections list --all            # Discover names and IDs, including archived entries
rdc collections add "My Client" --role client
rdc collections show "My Client"       # Check project membership
rdc list                              # List registered projects
rdc add <path> [-n name] -c "My Client"
rdc collections move <name> "My Client"

# Server
rdc server start                      # Start server (foreground)
rdc server start -d                   # Start as daemon
rdc server status                     # Check if running
rdc server stop                       # Stop RDC, leaving project services running

# Secrets
rdc config set-secret KEY             # Human enters value at the hidden prompt
```

---

For unattended registration, resolve an existing collection first. A missing name prompts for creation. Moving a project moves its dedicated workstreams and unlinks it from shared workstreams. [Review assignment behavior](human-guide.md#move-between-collections) before automating a move.

## REST API Reference

When operating as an agent through the dashboard or programmatically:

### Projects

```
GET  /projects                        → [{name, path, description, ...}]
POST /projects                        → Create project
GET  /projects/{name}/profile         → Stack detection, AI context
```

### Collections and workstreams

The API calls a workstream a channel. Resolve the project name and channel ID separately. A shared workstream can refer to multiple projects.

| Request | Purpose |
|---|---|
| `GET /collections` | Look up IDs and project counts. Use `?include_archived=true` for archived collections. |
| `POST /collections` | Create a collection with `name` and optional `role`. |
| `POST /projects/{name}/move` | Set the destination using `collection_id`. Dedicated workstreams move with the project. Shared workstreams lose the link. |
| `POST /channels/{channel_id}/projects` | Link a project in the same collection using `project_name`. |
| `DELETE /channels/{channel_id}/projects/{project_name}` | Unlink the project and keep its registration. |

### Terminals

```
POST /terminals?project=X&command=Y   → {id} — Spawn terminal
WS   /terminals/{id}/ws               → Binary PTY I/O stream
DELETE /terminals/{id}                 → Kill terminal
```

### Read output without sending input

| Request | Response |
|---|---|
| `GET /terminals/{id}/output` | Plain text in `output` by default. |
| `GET /terminals/{id}/output?render=auto` | `source: agent` gives readable activity. `source: xterm` gives terminal data to replay at the returned `cols` and `rows`. |
| `GET /sessions/{id}/log?activity=true` | Goal activity in `log` from recorded events, with saved output as a fallback. The field can be null before activity is available. |

Terminal pages start at the newest output. Pass `before=<start_byte>` for the preceding page and stop at zero. Prepend older pages in chronological order. The default `max_bytes` is 512,000 and the cap is 1,048,576. A positive `start_byte` means older bytes are available. `partial` indicates incomplete capture.

The dashboard reads a terminal snapshot on demand. It checks an active Goal’s log every five seconds while visible. Structured Goal logs summarize tools and include reported messages, plans and file changes. An interactive terminal may only have a PTY transcript.

### Goal Sessions & Supervision

```
GET  /sessions                           → [{id, channel_id, project, status, goal, ...}]
POST /sessions                           → Create supervised goal session
     body: {channel_id, project, goal, acceptance_criteria?, provider?}
GET  /sessions/{id}                      → Get session details, criteria, blockers
POST /sessions/{id}/retry                → Start / retry agent execution for session
GET  /sessions/{id}/artifact             → Get rendered Proof Artifact
GET  /sessions/{id}/evidence             → [{id, evidence_type, data, ...}]
POST /sessions/{id}/evidence             → Attach evidence item (git, verification, media)
GET  /sessions/{id}/criteria             → [{id, title, status: passed|failed|waived, ...}]
POST /sessions/{id}/criteria             → Add acceptance criterion
PATCH /sessions/{id}/criteria/{cid}      → Update criterion status (passed, failed, waived)
GET  /sessions/{id}/approvals            → List pending command approvals
POST /sessions/{id}/approvals/{aid}/resolve → Resolve approval (action: approve|deny)
POST /sessions/{id}/complete             → Accept outcome and complete review
GET  /homebase/brief                     → HomeBase summary, active sessions, audio brief
```

### Tasks (Legacy Queue)

```
GET  /tasks                           → [{id, status, description, ...}]
POST /tasks                           → Create task
     body: {project, description, recipe_id?, model?}
POST /tasks/{id}/run                  → Execute pending task
POST /tasks/{id}/cancel               → Cancel running task
POST /tasks/{id}/retry                → Retry failed task
POST /tasks/{id}/review               → Approve/reject
     body: {action: "approve"|"reject", reason?}
GET  /tasks/{id}/output               → Get task output
```

### Actions (Services & Commands)

Actions have a `kind` field: `"service"` (long-running) or `"command"` (one-off).

```
GET  /processes                       → [{id, name, kind, status, port, ...}]
POST /processes/register              → Register a new action
     body: {project, name, command, cwd, port?, kind?}
POST /processes/suggest               → AI-suggest an action
     body: {project, description}
     → {name, command, kind, port, cwd}
POST /processes/{id}/start            → Start/run action
POST /processes/{id}/stop             → Stop action
POST /processes/{id}/restart          → Restart service
POST /processes/{id}/attach?port=N    → Attach to orphaned process
GET  /processes/{id}/logs             → Get action output logs
POST /processes/{id}/create-fix-task  → Create fix task from error
```

### Orchestrator

```
POST /orchestrator                    → Send natural language command
     body: {message, channel, project?, client_id}
     → {response, actions[], executed[]}
```

### Models & Recipes

```
GET  /models                          → [{id, label, provider, tags, ...}]
GET  /recipes                         → [{id, name, description, model, ...}]
```

### State (WebSocket)

```
WS   /ws/state                        → Real-time state updates
     Receives: {type: "state", data: {terminals, processes, tasks, ...}}
     Send:     {type: "register", client_id, client_name}
```

---

## When to Use What

### Use the REST API for:
- Creating/managing tasks programmatically
- Spawning terminals for specific projects
- Starting/stopping processes
- When operating within the dashboard context

---

## Task System

### Creating Tasks

```bash
# Via CLI (uses the REST API internally)
curl -X POST http://localhost:8420/tasks \
  -H "Content-Type: application/json" \
  -d '{"project": "my-project", "description": "Audit security of auth module", "model": "opus-4.6"}'
```

### Task Statuses

| Status | Meaning | Available Actions |
|--------|---------|-------------------|
| `pending` | Created, not started | run, cancel |
| `running` / `in_progress` | Executing | cancel, view output |
| `needs_review` / `awaiting_review` | Needs human approval | approve, reject |
| `completed` | Done | view output, continue, delete |
| `failed` | Error | retry, edit & retry, fix with AI, delete |
| `blocked` | Waiting on dependency | cancel |

### Recipes

Recipes are task templates with pre-filled prompts. The `recipe_id` field links a task to a recipe. Placeholders like `{project_name}`, `{stack}`, `{project_path}` are auto-filled.

---

## Project Context

The dashboard's Project Settings page shows auto-detected stack info.

---

## Terminal Management

### Spawning

Terminals can run any command. Common presets:

| Preset | Command | Use Case |
|--------|---------|----------|
| Shell | `$SHELL` | General purpose |
| Claude | `claude` | Claude Code agent |
| Codex | `codex` | Interactive Codex agent |
| Cursor | `cursor-agent` | Cursor AI agent |
| agy | `agy` | Interactive agent |

### Attention Detection

The server monitors terminal output for patterns indicating the terminal needs user input (e.g., MCP approval screens, y/n prompts). When detected, `waiting_for_input` is set to `true` in the state.

### Session Persistence

Terminal metadata (command, project, PID) is persisted to `~/.rdc/terminal_sessions.json`. RDC rediscovers surviving relays on startup. New relays keep output in private temporary files until the terminal closes. Older relays can return a shorter buffer. For service and command lifetimes, see [restart behavior](human-guide.md#starting-the-server).

---

## Orchestrator Actions

When sending messages to `/orchestrator`, the server may return `actions` or `executed` arrays. Each action has an `action` field:

| Action | Parameters | Effect |
|--------|-----------|--------|
| `select_project` | `project`, `collection_id?` | Switch active project |
| `open_terminal` | `project` | Open terminal overlay |
| `show_tab` | `tab` | Switch dashboard tab |
| `create_task` | — | Open task creation form |
| `start_process` | `process_id` | Start a process |
| `stop_process` | `process_id` | Stop a process |
| `open_browser` | — | Open browser session dialog |
| `show_activity` | — | Show activity log |
| `set_layout` | `layout` | Switch dashboard layout |
| `set_theme` | `theme` | Switch UI theme |
| `rename_client` | `name` | Rename the connected device |
| `kill_terminal` | `terminal_id` | Kill a terminal |
| `restart_terminal` | `terminal_id` | Restart a terminal |

---

## File Structure

```
~/.rdc/                    # RDC home
  config.yml               # Server configuration
  data/*.db                # SQLite databases
  logs/                    # Runtime logs
  terminal_sessions.json   # Persisted terminal metadata
  secrets.json             # Encrypted API keys

```

---

## Best Practices

1. **Use recipes for common tasks** — Don't reinvent the wheel
2. **Check task status** — Before creating duplicate tasks, check existing ones

---

## Command Cheatsheet

| Task | Command |
|------|---------|
| Server status | `rdc server status` |
| List projects | `rdc list` |
| Add project | `rdc add <path> -n <name>` |
| Remove project | `rdc remove <name>` |
