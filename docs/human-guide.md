# Human Guide

This guide covers RDC v0.7.18. Run `rdc --version` to check the CLI on your host.

## Table of Contents

1. [Installation](#installation)
2. [Starting the Server](#starting-the-server)
3. [Dashboard](#dashboard)
4. [Managing Projects & Workstreams](#managing-projects--workstreams)
5. [Terminals & Live Tabs](#terminals--live-tabs) · [Read and search logs](#read-and-search-terminal-history) · [Attachments](#manage-attachments)
6. [Goal Sessions, Supervision & Proof Artifacts](#goal-sessions-supervision--proof-artifacts)
7. [Actions (Services & Commands)](#actions)
8. [Project Control, Briefs & Voice](#project-control--orchestrator)
9. [Telegram Bot Integration](#telegram-bot-integration)
10. [AI Agent & Model Wrappers](#ai-agent--model-wrappers)
11. [MCP Integration](#mcp-integration)
12. [Configuration](#configuration)
13. [Troubleshooting](#troubleshooting)

---

## Installation

See [Quick Setup](../SETUP.md) for package installation, building from source and first sign-in. For a source checkout, activate the environment with `source .venv/bin/activate` before running the commands below.

---

## Starting the Server

```bash
# Foreground (see logs in terminal)
rdc server start

# Background daemon
rdc server start -d

# Custom port
rdc server start --port 9000

# Check status
rdc server status

# Stop
rdc server stop

# Restart
rdc server restart
```

RDC initializes its databases on first start. After a server restart, reload the dashboard and check **Services** and the live tabs before starting another copy of anything.

| What was running | What happens when RDC restarts |
|---|---|
| Project service | Keeps running. RDC reconnects on startup. Use **Stop** in Services to shut it down deliberately. |
| One-off command | Ends during a graceful server shutdown. Let long builds finish before restarting. |
| Live terminal with a surviving relay | Reconnects to the existing process and its retained history. |

These behaviors apply to restarting RDC on the same running host. Rebooting the host ends the processes.

---

## Dashboard

Access at `http://localhost:8420` after starting the server.

### Layouts

Choose a layout in the desktop header or under **Menu → Layout** on mobile and kiosk.

**Desktop** opens a workbench with workstreams on the left and tools on the right. Use **Control** to ask about the project and **Goals** to review background work. Open a shell with **⌘T** or switch to a running terminal using its tab.

![Stream shows goals waiting for input first](assets/rdc-desktop-goals.png)

**Kiosk** starts on Control and remembers your view. Choose **Terminal** to focus on the shell. On screens at least 1024 pixels wide, **Split** puts a terminal beside Control, Goals, or Services. The second pane hides when you rotate to a narrower screen and returns when there is room. **Context** opens the project and its attachments.

![Kiosk showing the terminal and Control side by side](assets/rdc-kiosk.png)

**Mobile** keeps live tabs above the conversation. Tap a tab to open it full screen or **+ Tab** to start a session. The bottom bar has **Control**, **Goals**, **Services**, and **Hold**. Tap the camera beside the Control input to upload a photo and post an attachment to the selected workstream.

<p><img src="assets/rdc-mobile-goals.png" alt="Mobile Goals with inset stream cards and controls" width="300" /></p>

### Find active workstreams

Select **Active** in the sidebar or **Active only** in the mobile or kiosk workstream picker. RDC checks all visible collections for running terminals, services, commands and active agents. The browser remembers **Active** when you open a workstream, switch layouts or reload. Choose **All** on desktop or tap **Active only** again on touch screens to return to the selected collection. Choosing a collection exits Active mode. Failed sessions appear under **Errors**.

### Clear the Control log

In **Control**, select **Clear log** and check the workstream name before confirming. This permanently removes that workstream’s chat and activity messages for everyone, including older messages outside the visible list. Messages posted after you opened the prompt stay in the log. You need session control permission.

This clears the shared log only. Project conversation memory, goals, uploaded files and terminals remain available.

### Pair a phone or tablet

1. On the original device, open RDC using an HTTPS address the new device can reach. A QR code generated at localhost will direct the phone to itself.
2. Sign in with the original token and open **Settings → Paired devices → Pair a device**.
3. On the new device, scan the QR code and enter the six-digit PIN shown on the original device. For manual entry, open the same server and choose **Pair from another device** on the sign-in page. Enter both the invitation code and PIN.
4. Select **Done** on the original device to refresh the list. Revoke a device there when it no longer needs access.

Each invitation works once and expires after five minutes or five incorrect PIN attempts. **Replace invitation** invalidates the previous code. Revoking the parent token also revokes its paired devices.

---

## Managing Projects & Workstreams

A **project** is a registered folder. A **workstream** is a named place for conversations, Goals and tabs. A **collection** organizes related projects and workstreams. A workstream can link several projects in the same collection.

For example, `#launch` might link both `web` and `api`. When you open Project Settings from that workstream, check the project name before editing it. To rename `#launch` or change which projects it includes, open **Workstream Settings**.

### Register a project in a collection

From inside the repository you want to register, run the following commands. Skip the first command if the collection exists.

```bash
rdc collections add "My Client" --role client
rdc collections list
rdc add . --collection "My Client"
rdc collections show "My Client"
```

**Where is the ID?** The list shows each collection’s ID, name, role and project count. Use the ID in place of the quoted name if names are ambiguous. Add `--all` to include archived collections. Collection roles are `client`, `own`, `personal` and `unsorted` (default).

`--collection` (or `-c`) needs a name or ID. If the name does not exist, RDC offers to create it. Declining cancels registration. Omit the option to use Unclassified. To specify a different folder and display name, use `rdc add ~/code/api --name api -c "My Client"`.

### Choose the right settings

On mobile and kiosk, open **Menu** for the selected project or workstream. On desktop, use the workstream and project settings controls. Check the name at the top before saving.

| I want to… | Where to go |
|---|---|
| Group the sidebar by project | Choose **Group** on desktop. **Flat** restores the list. This only changes the view. |
| Change a project’s profile, default terminal or services | Open **Project Settings** and choose **Profile**, **Terminal** or **Actions**. |
| Connect an existing project to a workstream | Open **Workstream Settings → Linked projects**, choose the project, then **Link project**. Only projects in that collection are available. |
| Disconnect a project but keep its registration | Choose **Unlink** next to the project. |
| Rename a workstream or keep its messages out of the active list | Use **Rename** or **Archive** in Workstream Settings. |

### Move between collections

**Move one project.** In **Project Settings → General**, choose a collection and select **Move and save**. From the CLI, use `rdc collections move api "My Client"`. Dedicated workstreams follow the project. Shared workstreams stay behind and lose their link to that project.

**Move a workstream.** In **Workstream Settings → Collection**, choose the destination and select **Move workstream**. Linked projects move too. To leave them in place, unlink them first. After the move, link projects from the destination collection.

---

## Terminals & Live Tabs

### Spawning Interactive Tabs

From the workbench tab bar, click **New** (or **`+ Tab`** on mobile) to launch a tab:

| Option | Description |
|--------|-------------|
| New Shell (`Cmd+T`) | Plain login shell (`$SHELL`) |
| Claude / Codex / `agy` / Cursor | Configured CLI agent presets from Settings |
| New Goal | Switches to the Goals tab for a supervised background run |

### Terminal Features

- **Surviving PTY relays** — Live tabs run behind per-session PTY relays, surviving RDC server reloads and browser refreshes
- **Raw PTY accuracy** — Coalesced WebSocket streaming and native PTY line handling keep TUI input prompts (`agy`, Claude Code, Codex) responsive while output streams
- **Redraw** refreshes the display without restarting the running process. **Restart** and **Kill** affect the process itself.

### Read and search terminal history

Open a live tab and choose **Log** on desktop, mobile or kiosk. This opens a read-only snapshot. You can select and copy text without sending keystrokes to the shell.

1. Scroll up for older output. If the page is too short to scroll, choose **Load earlier** when available.
2. Choose **Search** and type part of a line. The filter ignores capitalization. If earlier pages exist, use **Search all history** to include them. Close search to return to your reading position.
3. Outside search, **Go to bottom** jumps to the end and requests the latest output. While searching, it jumps to the last matching line.
4. Switch back to **Terminal** to type, answer a prompt or watch live output.

<img src="assets/rdc-mobile-log.png" width="320" alt="Mobile Log with Search and Go to bottom above the agent’s plan and test results" />

RDC uses recognized structured agent events when available. For ordinary shells and interactive apps, it replays recorded output through xterm to reconstruct readable text. Full-screen redraws can still look different from the live display.

A relay keeps its history in a private temporary file for the life of the terminal. Closing the session releases it. Older relays and low disk space can limit capture. If history is unavailable, RDC can show the current screen. **Clear log** in Control affects the conversation only.

### Mobile and kiosk terminal controls

<img src="assets/rdc-mobile-terminal.png" width="320" alt="Mobile terminal with the keyboard controls open" />

- **Scroll** with a swipe or hold **▲ / ▼**. Full-screen programs can handle scrolling themselves. If the program captures scrolling, open **Log** to read earlier output.
- **More** opens cursor arrows, **PgUp**, **PgDn**, **Tab**, **Paste** and other keys. For command history, use the cursor arrows here. For a shortcut, choose **More → Ctrl + …** and tap a letter. For example, **C** sends Ctrl+C and can interrupt a running command.
- **Select** opens selectable terminal text. Long-press and drag, tap **Copy selection**, then **Done** to return. **Copy all** copies the snapshot when nothing is selected. The process keeps running.
- **More → Txt** opens the editor. Hold its mic to append dictation to the same draft. Turn off **Type helper** under **More** for direct typing. This setting stays in the browser.
- **Hold** the terminal mic and release to review the draft. Edit it, then choose **Submit to terminal** to send the text followed by Enter. Cancel to discard the draft. If the connection drops before Enter, inspect the live terminal before retrying. The Control mic sends to Control instead.

### Manage attachments

On mobile or kiosk, open **Ctx** in a terminal. Tap an attachment to preview the screenshot or file. Search by name, sort by **Newest**, **Oldest** or **Name**, or choose **Load older attachments**.

- **Edit** changes the title or assigned project. Choose **Save** to apply the change.
- **Delete** permanently removes the attachment and its stored files after confirmation. To reorganize a file, change its project under **Edit**.
- **Insert** immediately sends an instruction with the file path and Enter to the active terminal. Check that the intended agent is ready first. In the attachment list outside the terminal picker, use **Copy path** to paste it yourself.

To share a photo in Control, use the camera beside the input. Check the selected workstream before uploading.

### Clean up session errors

Select **Errors** in the desktop, mobile, or kiosk header to see failures across projects. The badge appears only while errors exist. A red terminal tab indicates an error. A stopped tab is a separate state.

- **Remove tab** discards a failed terminal and its scrollback.
- **Clear error** marks an inactive agent stopped and retains its logs. It does not retry the task.

Confirm one entry at a time. Cleanup requires control permission and an inactive session. An agent in error can appear here even when its project has no open terminal.

### Attention System

When a terminal is waiting for input (e.g., an approval prompt or `y/n`), its tab dot pulses amber and an attention pill lets you jump directly to it.

## Goal Sessions, Supervision & Proof Artifacts

RDC organizes work around **Goal Sessions** within dedicated Workstream channels. Instead of manually watching a terminal, you define what needs to be achieved and let the agent work under supervision.

### Review goals

**Stream** opens by default. Select a goal title to open the run, or **Details** to see its actions and evidence. Work needing a decision appears first. Each group shows the most recently updated goals first.

On desktop and kiosk, **Board** lets you compare the groups side by side. RDC remembers the view in your browser. Both views use the same filters.

![The Goals Board groups cards by work state](assets/rdc-desktop-board.png)

| Group | What it includes |
|---|---|
| Needs you | Waiting for input, ready for review, blocked checks and failed runs |
| In progress | Pending and running |
| Staged | Proposed goals awaiting a start |
| Accepted | Completed goals |

Expand **Closed** below the list for done and cancelled runs. **Archived** holds goals you have put away.

### Creating a Goal Session

1. Open the workstream and select **Goals**.
2. Enter the outcome in **New goal**. Use **Options** for acceptance criteria, verification and worktree settings.
3. Choose **Stage** to save it for later or **Run** to start immediately.

### Session Supervision Lifecycle

```
[Pending] ──> [Working] ──> [Needs You / Waiting] (if approval needed)
                   │                │
                   ▼                ▼
            [Verifying] ◄───────────┘
                 │
                 ├──> [Accept] ──> [Completed]
                 └──> [Tell Agent Next Step] ──> [Working]
```

1. **Pending** — Queued for execution.
2. **Working** — The AI agent wrapper is executing in an isolated background PTY terminal.
3. **Needs You (`waiting`)** — The agent encountered an interactive question or command execution boundary requiring human approval. Approve via Web UI or Telegram.
4. **Ready for Review (`verifying`)** — Agent execution is finished. RDC automatically runs the project's independent verification command and captures Git diffs.
5. **Accept or Continue** — Review the **Proof Artifact**, accept the outcome, or provide instructions for the next loop.

### Review the result and activity

Open the Goal’s details. Choose **Log** to follow messages, published plans, tool results and file changes as they become available. While a run is active, the visible log checks for updates every five seconds. Scroll up to read without being pulled to the end.

Tool output can be summarized. Older runs may only have saved text. For the terminal transcript, open the run’s terminal and use its own **Log** switch. To respond to an approval request, return to the live controls.

Use **Timeline** to trace state changes. When the run is ready, check **Review** for the outcome, diff and verification evidence before accepting or asking for another pass.

---

## Actions

RDC auto-discovers actions defined in your project (from `package.json` scripts, `Makefile`, `Procfile`, etc.). Actions come in two kinds:

- **Services** — Long-running processes like dev servers, APIs, and workers. They have ports, and support start, stop, restart, and attach.
- **Commands** — One-off operations like builds, tests, lints, and migrations. They have a Run button and show output logs on completion.

You can also add actions manually or use **Ask AI** to suggest the right command for your project.

### Service Controls

- **Start** — Launch the service (auto-installs missing `node_modules` on first start for JS projects and injects `PORT` / `VITE_API_TARGET` env vars)
- **Stop** — Kill the service
- **Restart** — Stop then start
- **Attach** — Reconnect to an orphaned process (e.g., after server restart when a dev server is still running on its port)
- **Logs** — Opens a live streaming log tab right in the unified workbench with **Pause/Resume** and **Close**
- **Unified Ports** — Editing a port in Actions or Ports syncs the service's saved port, rewrites embedded `--port`/`-p` flags, injects `PORT`, and updates Caddy preview routing together

### Command Controls

- **Run** — Execute the command
- **Logs** — View output after completion or failure

---

## Project Control & Orchestrator

### Natural Language Control

Use the pinned **Control** tab (`Cmd+1` on Desktop, first tab on Mobile) as your persistent project command desk:

```
open a claude tab
check what my shell tab is doing
run pytest in the open shell tab
start the frontend service
brief me
```

### How It Works

1. **Local matching first** — Common commands (`brief me`, navigation) resolve instantly without an LLM round-trip
2. **Tab-aware server tools** — Project Control can inspect files, start/stop services, launch bounded Goals, and spawn (`open_terminal`), inspect (`read_terminal_output`), or send input to (`send_to_terminal`) live interactive tabs
3. **Live client sync** — Server-created tabs broadcast across connected devices and focus automatically on the originating client

### HomeBase and Nodes

- **HomeBase** is the machine running the RDC server (repos, agents, terminals).
- **Nodes** are paired phones, tablets, or browsers that supervise HomeBase remotely.
- Say or type **Brief me** to check what is running and what needs attention. Workstream and collection briefs include live agent tabs as well as Goal sessions.
- Nodes allow you to review outcomes, inspect diffs, and accept or reject changes while away from your desk.

### Voice Control

Use **Hold to talk** in the desktop or kiosk header, or **Hold** in the mobile bottom bar. Allow microphone access, hold while speaking, and release to send to Control. Slide left until you see **Release to cancel** to discard the recording. You can also focus the button and hold Space or Enter.

Try “Brief me” or “Next tab.” When one terminal is waiting, “Approve” shows a two-second cancellation banner. If several terminals are waiting, choose the intended terminal yourself.

In kiosk Split view, the header mic sends to Control. The mic below the terminal opens a draft for review. See [speech settings](configuration.md#speech-to-text) to choose a transcription provider.

---

## Telegram Bot Integration

RDC includes a native interactive Telegram Bot so you can supervise HomeBase and approve actions directly from your phone chat without opening a browser.

### Setup

1. Create a bot with `@BotFather` on Telegram and copy your bot token.
2. Store the token in the vault:
   ```bash
   rdc config set-secret TELEGRAM_BOT_TOKEN
   ```
3. In `~/.rdc/config.yml`, enable Telegram:
   ```yaml
   channels:
     telegram:
       enabled: true
       allowed_users: [123456789] # Your numeric Telegram User ID
   ```
4. Restart RDC: `rdc server restart`.

### Bot Capabilities & Inline Buttons

- **`/brief`** — Spoken and written briefing of running sessions, what needs your attention, and recommended next steps.
- **`/status`** — Instant health check across agents, queues, and dev servers.
- **`/sessions`** — List active and reviewable goal sessions.
- **`/actions`** — Start or stop dev servers and inspect logs.
- **Interactive Approval Buttons**:
  - `[Approve]` and `[Deny]` for pending agent command execution requests.
  - `[Accept Outcome]` and `[Request Changes]` when a session is in review.

---

## AI Agent & Model Wrappers

RDC supports multiple AI agent CLI tools and model routers:

- **Claude Code** (`claude`)
- **OpenAI Codex CLI** (`codex`)
- **Cursor Agent** (`cursor-agent`)
- **OpenRouter Models** (multi-tier routing: free, cheap, premium)
- **Local Ollama** (e.g., `gemma4`, `llama3`)

### Managing Wrappers

```bash
# List all registered wrappers and their readiness
rdc wrapper list

# View instructions for model wrappers to self-register
rdc wrapper instructions

# Register or update a wrapper specification
rdc wrapper register spec.json
```

---

## MCP Integration

Add to your AI assistant's MCP config:

```json
{
  "mcpServers": {
    "remote-dev-ctrl": {
      "command": "python",
      "args": ["-m", "remote_dev_ctrl.mcp.server"],
      "env": {
        "PYTHONPATH": "/path/to/remote-dev-control/src"
      }
    }
  }
}
```

This gives AI assistants access to RDC's browser context, session creation, and state inspection tools.

---

## Configuration

See [configuration.md](configuration.md) for full reference.

Key files:
- `~/.rdc/config.yml` — Server, providers, channels
- `~/.rdc/secrets.json` — API keys (managed via `rdc config set-secret`)
- `~/.ai/rules.md` — Global AI rules

---

## Troubleshooting

### `rdc` command not found

If you installed with `uv sync`, the binary is in the virtualenv:

```bash
# Option 1: Activate the venv
source ~/remote-dev-control/.venv/bin/activate

# Option 2: Add to PATH (in ~/.zshrc or ~/.bashrc)
export PATH="$HOME/remote-dev-control/.venv/bin:$PATH"
```

### Server won't start

Check if the port is in use:
```bash
lsof -i :8420
```

### Dashboard shows old version

Compare `rdc --version` with the dashboard version. In a source checkout, run `.venv/bin/rdc --version` to check that installation specifically. The dashboard bundles its version at build time. Follow the [update steps](../SETUP.md#update-an-existing-installation), then reload the page.

### Terminals disconnecting

Terminal WebSocket connections auto-reconnect with exponential backoff (up to 10 attempts). If a terminal process survives a server restart, RDC auto-rediscovers relay processes.

### Database issues

RDC runs migrations on startup. Check that `dbmate --version` works in the server environment. If a migration fails, preserve the database and the error message before troubleshooting. Deleting the database can erase saved work.

### Process won't start (port in use)

Use the "Attach" button on a stopped process to reconnect to an orphaned process still running on that port.
