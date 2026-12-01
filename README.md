# RDC - Remote Dev Ctrl

**Supervised mission control for AI coding agents from anywhere — phone, tablet, browser, or Telegram.**

RDC is an open-source command center for developers orchestrating multiple AI agents (Claude Code, Codex, Cursor, OpenRouter, and custom CLI wrappers) across all your projects.

Your development workstation acts as **HomeBase**; your phones, tablets, and remote browsers connect as lightweight **Nodes**. Brief your agents, supervise goals, review proof artifacts with Git and automated test evidence, and approve critical actions on the go.

[![License](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](pyproject.toml)
[![FastAPI](https://img.shields.io/badge/backend-FastAPI-009688.svg)](https://fastapi.tiangolo.com/)
[![React 19](https://img.shields.io/badge/frontend-React%2019-61DAFB.svg)](https://react.dev/)

<p align="center">
  <img src="docs/assets/rdc-desktop.png" alt="RDC Workbench — Live Shell & Claude Code Tabs alongside Project Control, Goals, and Services" width="100%" />
</p>

<details>
<summary>More views: Project Control desk, Auto-Verify Goals, and Mobile layout</summary>
<p align="center">
  <img src="docs/assets/rdc-desktop-control.png" alt="RDC Project Control Desk" width="100%" />
</p>
<p align="center">
  <img src="docs/assets/rdc-desktop-goals.png" alt="RDC Auto-Verify Goals Board" width="100%" />
</p>
<p align="center">
  <img src="docs/assets/rdc-mobile.png" alt="RDC Mobile Control and Live Tabs" width="300" />
  &nbsp;&nbsp;
  <img src="docs/assets/rdc-mobile-terminal.png" alt="RDC Mobile Live Terminal Overlay" width="300" />
</p>
</details>

> 🌐 **Project site:** [dawalama.github.io/remote-dev-control](https://dawalama.github.io/remote-dev-control/)

---

## Why RDC?

- **Persistent Project Control + Live Tabs Workbench**: One unified tabbed workbench per workstream—a pinned full-height **Control** desk (`⌘1`) that can launch, inspect, and steer live tabs or background Goals, a pinned **Goals** tab (`⌘2`), and closable live tabs (`+` / `⌘T`) for interactive shells, **Claude Code**, **Codex CLI**, **Antigravity (`agy`)**, **Cursor**, and streaming service logs.
- **Smart Auto-Verify Goals & Semantic Timeline**: Run bounded worktree goals with live NDJSON structured streaming (tool calls, reasoning, file changes, mid-flight steers). Goals automatically use **Auto-verify (≤3x)** for verifiable code changes and **Single pass** for plans, reviews, or projects without a test check—producing a proof artifact with Git diff and test evidence.
- **Issue-Type Recipes & Project Kinds**: Built-in playbooks (`Auto`, `🐞 Bugfix`, `✨ Feature`, `🔧 Refactor`, `🗺 Plan / Spike`, `🔍 Code Review`, `🛡 Code Audit`) plus project kinds (`code`, `writing`, `video`, `general`) and 1-click **Execute Plan** / **Cross-Model Review** transitions.
- **Multi-Model Cost & Reasoning Routing**: Choose `⚖ Balanced` (reasoning tier plans, reviews, and auto-escalates on loop stall; coding tier implements), `🧠 Max Quality`, or `⚡ Fast` across your installed CLI agents.
- **Unified Ports, Services & Preview Proxy**: Changing a service port updates the action command, `PORT` env var, and built-in **Caddy** subdomain preview route in lockstep (with automatic stale-process cleanup on startup).
- **Zero-Clutter Centralized Config**: Project configs live centrally under `~/.rdc/projects/<name>.yaml` and HTML artifacts under `~/.rdc/sessions/` so RDC never dirties client or open-source repos (while still honoring opt-in repo-local `rdc.yaml` files).
- **Mobile-First & Multi-Channel Control**: Three responsive layouts (Desktop, Mobile with live-tabs pill strip + `Control | Goals | Services` bottom nav, and Kiosk), browser Voice input/briefs, Telegram bot with inline approval buttons, and shared CDP browser automation.

---

## Quick Start

### 1. Install

Using **uv** (recommended for isolated, fast installation):

```bash
uv tool install rdc
```

Or with **pip**:

```bash
pip install rdc
```

Or run directly without installing:

```bash
uvx rdc setup
```

### 2. Guided Setup

Run the interactive setup wizard to configure your default project directories, agent providers, API keys, and optional Telegram bot:

```bash
rdc setup
```

### 3. Start Command Center

```bash
# Start server in background (opens on http://localhost:8420)
rdc server start -d

# Check status
rdc server status

# Open web dashboard
open http://localhost:8420
```

---

## Install from Source

If you want to contribute or modify RDC:

```bash
git clone https://github.com/dawalama/remote-dev-control.git
cd remote-dev-control

# Install backend dependencies with uv
uv sync

# Build frontend assets
cd frontend
pnpm install
pnpm run build
cd ..

# Run guided setup and start
.venv/bin/rdc setup
.venv/bin/rdc server start
```

---

## Core Concepts & Workflow

```
                                 ┌──────────────────────────────────────────────┐
                                 │              RDC COMMAND CENTER              │
                                 │  ~/.rdc/data/{rdc.db, tasks.db, logs.db}     │
                                 └──────────────────────┬───────────────────────┘
                                                        │
                      ┌─────────────────────────────────┼─────────────────────────────────┐
                      ▼                                 ▼                                 ▼
         ┌─────────────────────────┐       ┌─────────────────────────┐       ┌─────────────────────────┐
         │     Web / Mobile UI     │       │      Telegram Bot       │       │    MCP / CLI Agents     │
         │ Desktop · Mobile · Kiosk│       │ Inline Approvals & Log  │       │ claude · codex · cursor │
         └─────────────────────────┘       └─────────────────────────┘       └─────────────────────────┘
```

### 1. Workstreams, Project Control & Live Tabs
Projects are organized into workstream channels (e.g. `#web-app`, `#api-service`, `#system`). Each workstream opens a single tabbed workbench:
- **Control (`⌘1` / `⌘/`)**: Persistent project orchestrator desk that can inspect code, start/stop services, launch bounded Goals, and spawn, read, or send input to live terminal tabs (`open_terminal`, `read_terminal_output`, `send_to_terminal`).
- **Goals (`⌘2`)**: Bounded background runs with structured timelines and proof artifacts.
- **Live Tabs (`+` / `⌘T`)**: Interactive PTY sessions (`$SHELL`, `claude`, `codex`, `agy`, `cursor`) backed by surviving PTY relays, plus live streaming tabs whenever you click **Logs** on any action or service.

### 2. Goals, Recipes & Smart Verify-and-Retry
Create a **Goal** and pick a **Recipe** (`Auto`, `Bugfix`, `Feature`, `Refactor`, `Plan`, `Review`, `Audit`) and **Routing Profile** (`Balanced`, `Max Quality`, `Fast`):
1. **Working (`Timeline`)**: Live structured tool calls, reasoning, and responses stream into a responsive Semantic Timeline. You can **Queue Steer** mid-flight to inject guidance into the next verify round without interrupting the agent.
2. **Smart Auto-Verify (`≤3x`) vs Single Pass**: For code goals with a verification command (`pytest`, `npm run build`, etc.), RDC automatically verifies and retries up to 3 rounds—escalating to a reasoning model on stall and failing fast on non-retryable auth/quota or runtime errors. Advisory goals (plans, reviews) or projects without a check default to a clean **Single pass**.
3. **Needs You (`waiting`)**: When an agent hits a permission or decision gate, approve or steer from Desktop, Mobile, or Telegram.
4. **Ready for Review (`verifying`)**: Inspect the clean markdown outcome, Git diff, and test evidence, then **Accept & Commit** in 1 click, run a **🔍 Cross-Model Review** (using a different provider family than the author), or click **⚡ Execute Plan** on advisory spikes.

### 3. Centralized Configuration (`~/.rdc/projects/`)
RDC keeps all per-project YAML configs in `~/.rdc/projects/<name>.yaml` and session artifacts in `~/.rdc/sessions/` so connecting existing repositories never creates untracked files or pollutes `git status`. Repo-local `rdc.yaml` files are still honored as an opt-in fallback when present.

---

## CLI Reference

```bash
# Server Management
rdc server start [-d] [--port 8420]   # Start server (foreground or daemon; binds 127.0.0.1 by default)
rdc server status                     # Check server PID, memory, active sessions
rdc server restart                    # Clean restart
rdc server stop                       # Gracefully terminate running server

# Remote Connectivity (Tailscale, Cloudflare, LAN)
rdc remote enable --provider tailscale  # Private HTTPS via Tailscale Serve (+ optional tailnet dev previews)
rdc remote enable --provider cloudflare # Cloudflare Tunnel + Caddy wildcard subdomain previews
rdc remote enable --provider lan        # Bind 0.0.0.0 for local network access
rdc remote status                       # Inspect active connectivity layer & preview routes
rdc remote disable                      # Reset remote access & lock bind host to 127.0.0.1

# Projects & Workstreams
rdc add <path> [-n name]              # Register a project directory
rdc list                              # List registered projects and active services
rdc remove <name>                     # Unregister a project

# Agent Wrappers & Model Providers
rdc wrapper list                      # List available wrappers (claude, codex, cursor, etc.)
rdc wrapper register <spec.json>      # Register custom AI agent wrapper
rdc wrapper instructions              # Print self-registration instructions for agents

# API Tokens & Security
rdc token create <name> [--role admin]# Generate API token for dashboard or remote nodes
rdc token list                        # List active API tokens
rdc token revoke <id>                 # Revoke token

# Configuration & Secrets
rdc config show                       # Display current ~/.rdc/config.yml
rdc config set-secret KEY VALUE       # Store credentials in encrypted/scrubbed vault
```

---

## Remote Access & Multi-Device Control

Control your workstation securely from your smartphone or laptop while away from your desk. RDC separates the **connectivity layer** (`tailscale`, `cloudflare`, or `lan`) from the HomeBase runtime—and supports running both Tailscale private previews and Cloudflare + Caddy wildcard previews together.

### Option A: Tailscale Serve (Recommended for Personal Workstations)

Zero-config private HTTPS over your tailnet—RDC stays bound to `127.0.0.1:8420` (never exposed to LAN or the public internet), and running dev servers can be previewed privately at `https://<machine>.<tailnet>.ts.net:<port>`:

```bash
rdc remote enable --provider tailscale
rdc remote status
```

### Option B: Cloudflare Tunnel + Built-in Caddy Proxy (Wildcard Previews & Sharing)

```
Phone / Browser ──HTTPS──> Cloudflare Tunnel ──> Caddy (:8888) ──> RDC (:8420)
                                                               └──> Dev Servers (:3000, :5173)
```

1. Install and authenticate `cloudflared`:
   ```bash
   brew install cloudflared
   cloudflared tunnel login
   cloudflared tunnel create rdc-workstation
   ```
2. Enable Caddy in `~/.rdc/config.yml`:
   ```yaml
   caddy:
     enabled: true
     base_domain: yourdomain.com
     rdc_domain: rdc.yourdomain.com
     listen_port: 8888
   ```
3. Run tunnel:
   ```bash
   cloudflared tunnel run rdc-workstation
   ```

### Option C: Telegram Bot Integration

Set up an interactive bot via `@BotFather` to receive instant push alerts and control missions directly from your phone chat:

```bash
rdc config set-secret TELEGRAM_BOT_TOKEN "123456789:ABCdef..."
```

Enable Telegram in `~/.rdc/config.yml`:
```yaml
channels:
  telegram:
    enabled: true
    allowed_users: [123456789] # Your numeric Telegram User ID
```

**Commands available in Telegram:**
- `/brief` — Generate daily HomeBase overview with voice/text summary
- `/status` — View active sessions, pending approvals, and dev servers
- `/sessions` — List recent goal sessions and their outcome status
- `/actions` — Start, stop, or view logs for project dev servers and commands
- Inline interactive buttons for one-tap **Approve**, **Accept Review**, or **Request Changes**.

---

## MCP (Model Context Protocol) Integration

RDC includes a native Model Context Protocol (MCP) server so external IDE assistants (Claude Desktop, Cursor, Antigravity/Gemini) can inspect HomeBase state, create sessions, and query tasks.

Add to your MCP configuration (e.g. `claude_desktop_config.json`):

```json
{
  "mcpServers": {
    "remote-dev-ctrl": {
      "command": "rdc-mcp",
      "env": {
        "RDC_URL": "http://127.0.0.1:8420"
      }
    }
  }
}
```

---

## REST & WebSocket APIs

Full interactive Swagger documentation is available at `http://localhost:8420/docs`.

| Endpoint | Method | Description |
|----------|--------|-------------|
| `/ws/state` | `WS` | Real-time state synchronization (sessions, actions, agents, terminals) |
| `/terminals/{id}/ws` | `WS` | Full duplex PTY binary and ANSI terminal stream |
| `/homebase/brief` | `GET` | HomeBase overview, active sessions, spoken brief audio URL |
| `/sessions` | `GET`, `POST` | List or create goal-first supervised sessions |
| `/sessions/{id}` | `GET`, `PATCH` | Inspect session details, criteria, and outcomes |
| `/sessions/{id}/evidence` | `GET`, `POST` | Query or attach Git diff, verification logs, and media |
| `/sessions/{id}/criteria` | `GET`, `POST` | Manage acceptance criteria status (`passed`, `failed`, `waived`) |
| `/sessions/{id}/approvals` | `GET`, `POST` | List and approve pending agent command execution requests |
| `/actions` | `GET` | Discover and monitor dev servers and one-shot commands |
| `/actions/{id}/start` | `POST` | Start a dev server or execute a verification command |
| `/settings/agent-providers` | `GET`, `POST` | Query readiness and self-register AI agent wrappers |

---

## Architecture & Codebase Layout

```
src/remote_dev_ctrl/
├── cli.py                  # Typer CLI application (rdc)
├── server/
│   ├── app.py              # FastAPI application & route declarations
│   ├── session_manager.py  # Supervised session lifecycle & terminal monitors
│   ├── channel_manager.py  # Workstream channels, messaging, and events
│   ├── channels/           # Telegram bot, voice runtime (Deepgram Aura), phone
│   ├── agent_registry.py   # Wrapper specifications, provider policies, readiness
│   ├── orchestrator.py     # Task queue and background agent process lifecycle
│   ├── terminal.py         # PTY terminal manager, sessions, and ANSI buffer relay
│   ├── processes.py        # Managed actions (dev servers & one-shot commands)
│   ├── browser.py          # Chrome CDP integration & screencast viewer
│   └── db/                 # SQLite repositories (rdc.db, tasks.db, logs.db, auth.db)
frontend/src/
├── layouts/                # Desktop, Mobile, and Kiosk responsive viewports
├── features/
│   ├── workbench/          # Unified Control + Goals + Live Terminal/Log tabs workbench
│   ├── sessions/           # Goal-first sessions hub, session viewer, proof artifact
│   ├── channels/           # Workstream sidebar, chat, and live action panels
│   ├── terminal/           # xterm.js terminal view, virtual keyboard overlay
│   ├── right-tabs/         # Services, commands, ports, and action logs
│   ├── browser/            # CDP screencast browser viewer & PinchTab preview
│   └── voice/              # HomeBase voice brief panel & speech playback
```

---

## Contributing

Contributions are welcome! Please feel free to submit issues or pull requests on [GitHub](https://github.com/dawalama/remote-dev-control).

1. Fork the repository
2. Create your feature branch (`git checkout -b feat/my-new-feature`)
3. Run tests (`uv run pytest tests/`)
4. Commit your changes
5. Push to the branch (`git push origin feat/my-new-feature`)
6. Open a Pull Request

---

## License

[MIT](LICENSE) © 2026 Dawa
