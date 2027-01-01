# RDC — Remote Dev Ctrl

**Approve, steer, and monitor your coding agents from anywhere.**

Run **Claude Code**, **Codex**, **Cursor**, and interactive shells on your own Mac or Linux machine—then check in, unblock approvals, and inspect verified Git diffs from your **phone**, **browser**, or **Telegram**.

[![PyPI](https://img.shields.io/pypi/v/rdc.svg)](https://pypi.org/project/rdc/)
[![License](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](pyproject.toml)
[![Site](https://img.shields.io/badge/site-github.io-3b82f6.svg)](https://dawalama.github.io/remote-dev-control/)

<p align="center">
  <img src="docs/assets/rdc-desktop-control.png" alt="Project Control showing a checkout review, live shell and agent tabs, and Hold to talk" width="100%" />
</p>

<details>
<summary>Explore Goals, live terminals, kiosk split view, and mobile</summary>
<p align="center">
  <img src="docs/assets/rdc-desktop-goals.png" alt="Goals Stream with work needing input first" width="100%" />
  <img src="docs/assets/rdc-kiosk.png" alt="Kiosk with a live terminal beside Control" width="100%" />
  <img src="docs/assets/rdc-desktop.png" alt="RDC Live Terminal Tab" width="100%" />
</p>
<p align="center">
  <img src="docs/assets/rdc-mobile.png" alt="RDC Mobile Control and Live Tabs" width="300" />
  &nbsp;&nbsp;
  <img src="docs/assets/rdc-mobile-terminal.png" alt="RDC Mobile Live Terminal Overlay" width="300" />
</p>
Screenshots show sample projects and terminal output.
</details>

---

## Why RDC?

- **Surviving Live Tabs + Project Control**: One tabbed workbench per project—a persistent **Control** desk (`⌘1`), background **Goals** (`⌘2`), and live PTY tabs (`⌘T`) for shells, **Claude Code**, **Codex**, **Cursor**, and service logs that survive browser refreshes and server restarts.
- **Verified Goals with Proof**: Delegate bounded work in an isolated Git worktree. RDC streams tool calls and diffs in real time, runs your project's test/build check automatically (retrying up to 3x on code tasks), and gives you a diff + test evidence before you accept.
- **Voice and camera** — Hold the mic to ask Control for a brief. In a mobile or kiosk terminal, review the transcript before sending it. Use the camera beside the Control input to attach a photo to the active workstream.
- **Read-only logs** — Open **Log** for a snapshot. RDC automatically uses recognized agent JSON streams when available and replays terminal output through xterm otherwise. Tap **Go to bottom** to fetch the latest output. A running Goal’s log checks for new messages, plans, tool summaries and file changes every five seconds.
- **Terminal history** — New terminal relays keep output in a private temporary file for the lifetime of the session, including across RDC restarts. Closing the session releases its history. Capture stops if disk space runs low. Older relays can show only retained output.
- **Services** — Restarting or stopping the RDC server leaves project services running. RDC reconnects to them on startup. To shut one down, select **Stop** in Services. One-shot commands still end on graceful server shutdown.
- **Kiosk and mobile** — Open a live terminal from its tab. Tap **Select** to copy text while the terminal keeps running. Tap **Done** to return. For a keyboard shortcut, tap **More → Ctrl** and choose a letter. Tap **Log** for session history. Scroll up for earlier output or tap **Search** and choose **Search all history** to include older pages. Tap **Terminal** to return to the live session. Choose **Split** on a wide kiosk screen to keep the terminal beside Control, Goals, or Services. Under **More**, switch off **Type helper** for direct typing.
- **Telegram** — Get approval notifications and voice briefs away from your desk.
- **Local-First & Zero Repo Clutter**: Everything runs on your own machine with no vendor lock-in. Configs and artifacts live in `~/.rdc/` so RDC never dirties your repositories.

---

## Quick Start

### 1. Install

**Prerequisite:** Install [`dbmate`](https://github.com/amacneil/dbmate#installation) (used for SQLite migrations):

```bash
# macOS
brew install dbmate
```

Install RDC with **uv** (recommended) or **pip**:

```bash
uv tool install rdc
# or: pip install rdc
```

### 2. Setup & Start

```bash
rdc setup                 # Detect installed CLIs & configure projects folder
rdc server start -d       # Start in background on http://127.0.0.1:8420
rdc server status         # Check PID, status, and active sessions
```

On first start, RDC creates an initial `admin` token (printed on an interactive terminal, or saved to `~/.rdc/.initial-admin-token` with mode `0600` in daemon mode). You can create additional tokens anytime with `rdc token create <name>`.

Open **http://localhost:8420** to sign in, or add a project with `rdc add <path>`.

### 3. Connect From Your Phone (Recommended: Tailscale)

Keep RDC bound to `127.0.0.1` and expose it privately over your tailnet with automatic HTTPS:

```bash
rdc remote enable --provider tailscale
rdc remote status
```

Sign in on your computer using the HTTPS address your phone can reach. Open **Settings → Paired devices → Pair a device**. Scan the QR code with your phone and enter the six-digit PIN within five minutes. A QR code created on localhost points back to the phone itself.

See the [device pairing guide](docs/human-guide.md#pair-a-phone-or-tablet) for manual entry and the [speech settings](docs/configuration.md#speech-to-text) for local or cloud transcription.

Other remote options:
- **Cloudflare Tunnel + Caddy** (`rdc remote enable --provider cloudflare`) for custom-domain and wildcard dev-server previews.
- **LAN** (`rdc remote enable --provider lan`) for local network access (pair with `--tls` if on an untrusted network).
- **Telegram Bot** — set `TELEGRAM_BOT_TOKEN` via `rdc config set-secret` and add your numeric Telegram user ID to `channels.telegram.allowed_users` in `~/.rdc/config.yml` (fails closed when empty).

---

## Security Model

RDC grants remote shell and agent control to your workstation, so it defaults to closed:

- **Loopback by default**: Binds `127.0.0.1:8420` unless explicitly configured otherwise.
- **Deny-by-default auth**: Every non-public HTTP route requires a hashed bearer token (`~/.rdc/data/auth.db`), and WebSockets require short-lived, path-bound tickets with origin checks.
- **Role-based tokens & pairing**: `admin`, `operator` (shell/agent control), and `viewer` (read-only). Paired device tokens inherit parent expiry (default 30 days) and cascade-revoke with their parent.
- **Fail-closed gates**: Agent approval requests reject on timeout, Telegram rejects all users until `allowed_users` is configured, and `~/.rdc` is created `0700` with atomic `0600` secret writes (`age`-encrypted when `age` is installed).

See [docs/configuration.md](docs/configuration.md) for full auth, TLS, and proxy (`RDC_TRUST_PROXY`) settings.

---

## CLI Reference

```bash
# Server
rdc server start [-d] [--port 8420]     # Start server (foreground or daemon)
rdc server status | restart | stop      # Inspect or manage running server

# Remote Access
rdc remote enable --provider tailscale  # Private HTTPS via Tailscale Serve
rdc remote enable --provider cloudflare # Cloudflare Tunnel + Caddy previews
rdc remote status | disable             # Inspect or lock back to 127.0.0.1

# Collections
rdc collections list [--all]            # Show IDs and counts. --all includes archived collections
rdc collections add "My Client" --role client
rdc collections show "My Client"        # Show details and member projects
rdc collections move my-project "My Client"

# Projects & Agents
rdc --version                           # Also available as rdc -V or rdc version
rdc add . --collection "My Client"      # Use a collection name or ID
rdc add <path> [-n name]                # Register a project
rdc list | remove <name>                # List or unregister projects
rdc wrapper list                        # Check installed CLI agents (claude, codex, cursor)

# Tokens & Secrets
rdc token create <name> [--role admin]  # Create bearer token (admin | operator | viewer)
rdc token list | revoke <id>            # Manage tokens (revoking cascades to paired devices)
rdc config show                         # Display ~/.rdc/config.yml
rdc config set-secret KEY VALUE         # Store secret in 0600 vault (age-encrypted if installed)
```

Collection names are case-insensitive. If `rdc add -c` cannot find a collection,
it asks whether to create it. Declining cancels registration. Omit `-c` to use
Unclassified. Collection roles are `client`, `own`, `personal`, and `unsorted` (default).

Moving a project moves its dedicated workstreams and unlinks it from shared
workstreams. Use `rdc collections move --yes` to skip confirmation in scripts.

---

## MCP Integration

RDC ships a native MCP server (`rdc-mcp`) so Claude Desktop, Cursor, and other MCP clients can inspect and capture browser contexts:

```json
{
  "mcpServers": {
    "remote-dev-ctrl": {
      "command": "rdc-mcp",
      "env": {
        "RDC_SERVER_URL": "http://127.0.0.1:8420",
        "RDC_TOKEN": "YOUR_RDC_BEARER_TOKEN"
      }
    }
  }
}
```

See [docs/mcp-setup.md](docs/mcp-setup.md) for full setup details.

---

## Install from Source

```bash
git clone https://github.com/dawalama/remote-dev-control.git
cd remote-dev-control

# Backend (requires uv and dbmate)
uv sync --extra dev

# Frontend
cd frontend && pnpm install && pnpm run build && cd ..

# Run
.venv/bin/rdc setup
.venv/bin/rdc server start
```

Run the test suite with `uv run pytest -q` (and `pnpm --dir frontend run lint` for frontend checks). To inspect OpenAPI/Swagger docs locally, start the server with `RDC_EXPOSE_API_DOCS=1`.

---

## Documentation

- [Project Site](https://dawalama.github.io/remote-dev-control/)
- [Human Guide](docs/human-guide.md)
- [Configuration Reference](docs/configuration.md)
- [MCP Setup](docs/mcp-setup.md)

## License

[MIT](LICENSE) © 2026 Dawa
