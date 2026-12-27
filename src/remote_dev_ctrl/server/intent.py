"""Orchestrator intent engine — LLM-powered intent understanding + action execution.

Routes all user input (voice, mobile command bar, desktop chat) through a single
smart layer that uses tool calling for reliable structured output.
"""

import json as _json_mod
import logging
import os
import re
import subprocess
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Tool definitions for the LLM (OpenAI-compatible function-calling schema)
# ---------------------------------------------------------------------------

ORCHESTRATOR_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "navigate",
            "description": "Navigate to a page in the dashboard. 'settings' = project settings, 'admin' = system/admin settings.",
            "parameters": {
                "type": "object",
                "properties": {
                    "page": {
                        "type": "string",
                        "enum": ["dashboard", "settings", "admin", "debug"],
                        "description": "Page to navigate to",
                    }
                },
                "required": ["page"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "select_project",
            "description": "Select/focus on a project by name",
            "parameters": {
                "type": "object",
                "properties": {
                    "project": {"type": "string", "description": "Project name (fuzzy matched)"}
                },
                "required": ["project"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_projects",
            "description": "Open the project search dialog",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "add_project",
            "description": "Open a dialog for the user to browse and register an EXISTING project directory in RDC. Use only when the user wants to import a project that already exists on disk ('add the project I already have', 'import a folder'). Do NOT use for creating new projects — use create_project for that.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "create_project",
            "description": "Create a brand new project from scratch: scaffolds a new directory, initializes code, registers it in RDC. Use ONLY when the user wants a NEW project to exist that doesn't exist yet ('build me a X', 'create a new project called Y', 'scaffold Z'). Do NOT use for adding a task to an existing project (use create_task), delegating work to an agent (use spawn_agent), or importing an existing directory (use add_project).",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Project name (short, kebab-case, e.g. 'wallet-scanner')"},
                    "description": {"type": "string", "description": "What the project does — used to infer tech stack and scaffold files"},
                },
                "required": ["name", "description"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "select_collection",
            "description": "Switch to a project collection",
            "parameters": {
                "type": "object",
                "properties": {
                    "collection": {"type": "string", "description": "Collection name (fuzzy matched)"}
                },
                "required": ["collection"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "start_action",
            "description": "Start a service action (dev server, database, etc.)",
            "parameters": {
                "type": "object",
                "properties": {
                    "process_id": {"type": "string", "description": "Action ID to start"}
                },
                "required": ["process_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "execute_action",
            "description": "Execute an action — works for both services (start) and one-shot commands (run). Prefer this over start_action for commands.",
            "parameters": {
                "type": "object",
                "properties": {
                    "action_id": {"type": "string", "description": "Action/process ID to execute"}
                },
                "required": ["action_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "stop_action",
            "description": "Stop a running action/service",
            "parameters": {
                "type": "object",
                "properties": {
                    "process_id": {"type": "string", "description": "Action ID to stop"}
                },
                "required": ["process_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "open_terminal",
            "description": (
                "Spawn and open a new live terminal tab for a project (shell, Claude, Codex, agy, etc.). "
                "Use when the user asks to open a shell/terminal tab, start Claude/Codex/agy interactively, "
                "or spin up a tab for interactive work. IMPORTANT: 'project' is a project name (e.g. 'web-app'), "
                "NOT a workstream/channel name; omit it to default to the active project."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "project": {
                        "type": "string",
                        "description": "Project name (defaults to active project if omitted).",
                    },
                    "command": {
                        "type": "string",
                        "description": "Optional command to launch in the tab (e.g. 'claude', 'codex', 'agy', or '' for a plain login shell).",
                    },
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "send_to_terminal",
            "description": "Send text or a command directly to a live terminal tab's PTY (e.g. a running shell, Claude, or Codex tab).",
            "parameters": {
                "type": "object",
                "properties": {
                    "text": {"type": "string", "description": "Text or command to send"},
                    "terminal_id": {"type": "string", "description": "Specific terminal tab ID (optional; defaults to latest running tab for project)"},
                    "project": {"type": "string", "description": "Project name to resolve a running tab if terminal_id is omitted"},
                    "press_enter": {"type": "boolean", "description": "Append newline/Enter after text (default true)"},
                },
                "required": ["text"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "focus_terminal",
            "description": "Switch the user's workbench view to an existing live terminal tab.",
            "parameters": {
                "type": "object",
                "properties": {
                    "project": {"type": "string", "description": "Project name to find terminal for"},
                    "terminal_id": {"type": "string", "description": "Specific terminal ID (optional)"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_terminal_output",
            "description": "Read recent output from an open live terminal tab (ANSI-stripped) to check status, errors, or what a shell/Claude/Codex tab is doing.",
            "parameters": {
                "type": "object",
                "properties": {
                    "terminal_id": {"type": "string", "description": "Specific terminal tab ID (optional; defaults to latest running tab for project)"},
                    "project": {"type": "string", "description": "Project name to resolve a running tab if terminal_id is omitted"},
                    "lines": {"type": "integer", "description": "Number of recent lines to return (default 60, max 200)"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "open_browser",
            "description": "Open the browser tab. Optionally navigate to a URL. Use when user says 'open browser', 'go to localhost', etc.",
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "URL to navigate to (optional)"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "browser_navigate",
            "description": "Navigate the browser to a URL using PinchTab automation. Use for 'go to localhost:3000', 'open google.com', etc.",
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "URL to navigate to"},
                    "tab_id": {"type": "string", "description": "Tab ID (optional, uses active tab)"},
                },
                "required": ["url"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "browser_snapshot",
            "description": "Get interactive element tree with ref numbers from the current page. Use for 'what's on the screen?', 'what do you see?', 'read the page'.",
            "parameters": {
                "type": "object",
                "properties": {
                    "tab_id": {"type": "string", "description": "Tab ID (optional)"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "browser_click",
            "description": "Click an interactive element by its ref from a previous snapshot. Refs are strings like 'e27'.",
            "parameters": {
                "type": "object",
                "properties": {
                    "ref": {"type": "string", "description": "Element ref from snapshot (e.g. 'e27')"},
                    "tab_id": {"type": "string", "description": "Tab ID (optional)"},
                },
                "required": ["ref"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "browser_fill",
            "description": "Type text into an input element and press Enter to submit. Refs are strings like 'e27'. This is the primary way to search or submit forms — just fill the input and it auto-submits.",
            "parameters": {
                "type": "object",
                "properties": {
                    "ref": {"type": "string", "description": "Element ref from snapshot (e.g. 'e27')"},
                    "value": {"type": "string", "description": "Text to type in"},
                    "submit": {"type": "boolean", "description": "Press Enter after typing (default: true)"},
                    "tab_id": {"type": "string", "description": "Tab ID (optional)"},
                },
                "required": ["ref", "value"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "browser_text",
            "description": "Extract readable text content from the current page.",
            "parameters": {
                "type": "object",
                "properties": {
                    "tab_id": {"type": "string", "description": "Tab ID (optional)"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "browser_tabs",
            "description": "List all open browser tabs.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "browser_eval",
            "description": "Run JavaScript in the PinchTab browser automation page. Only use when the user explicitly asks to execute JS in a browser tab. Do NOT use for general questions.",
            "parameters": {
                "type": "object",
                "properties": {
                    "expression": {"type": "string", "description": "JavaScript expression to evaluate"},
                    "tab_id": {"type": "string", "description": "Tab ID (optional)"},
                },
                "required": ["expression"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "browser_find",
            "description": "Find elements on the page by natural language description. Returns matching element refs with confidence scores.",
            "parameters": {
                "type": "object",
                "properties": {
                    "description": {"type": "string", "description": "Natural language description of the element(s) to find, e.g. 'the search box' or 'the login button'"},
                    "tab_id": {"type": "string", "description": "Tab ID (optional)"},
                },
                "required": ["description"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "focus_input",
            "description": "Focus a specific input on the dashboard. Use when user wants to type in a specific area.",
            "parameters": {
                "type": "object",
                "properties": {
                    "target": {
                        "type": "string",
                        "enum": ["terminal", "command_bar", "browser_url", "search"],
                        "description": "Which input to focus",
                    }
                },
                "required": ["target"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "create_task",
            "description": "Add a tracked TODO/task to a project's task list. Use when the user says 'add a task', 'remind me to X', 'track this work', 'put this on the list'. Tasks are passive trackers — they do NOT execute or delegate. Use spawn_agent to delegate actual work to a CLI agent, or create_project to start a new project.",
            "parameters": {
                "type": "object",
                "properties": {
                    "project": {"type": "string", "description": "Project name"},
                    "description": {"type": "string", "description": "Task description"},
                },
                "required": ["description"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "show_tab",
            "description": "Switch to a dashboard tab. Use 'processes' for actions (services and commands). Use 'browser' for browser sessions/recordings. Use 'activity' for audit log.",
            "parameters": {
                "type": "object",
                "properties": {
                    "tab": {
                        "type": "string",
                        "enum": ["processes", "tasks", "browser", "contexts", "workers", "system", "chat", "pinchtab", "project", "activity"],
                        "description": "Tab to show. 'processes' = actions (services + commands), 'activity' = audit event log",
                    }
                },
                "required": ["tab"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "show_logs",
            "description": "Open the live logs panel. Can show system logs or logs for a specific action. To show action logs, pass the action/process ID exactly as shown in the actions list.",
            "parameters": {
                "type": "object",
                "properties": {
                    "process_id": {
                        "type": "string",
                        "description": "Process ID to show logs for (e.g. 'myproject-web'). Omit for system logs.",
                    }
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "show_activity",
            "description": "Open the activity / audit log panel showing recent system events. NOT for showing actions/services — use show_tab(tab='processes') for that.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "show_screenshots",
            "description": "Open the screenshots panel",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "open_preview",
            "description": "Open browser preview for a running service action",
            "parameters": {
                "type": "object",
                "properties": {
                    "process_id": {"type": "string", "description": "Process ID to preview"}
                },
                "required": ["process_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "take_screenshot",
            "description": "Capture a screenshot of a project's preview",
            "parameters": {
                "type": "object",
                "properties": {
                    "project": {"type": "string", "description": "Project name"}
                },
                "required": ["project"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "spawn_agent",
            "description": "Start a supervised coding session on an EXISTING project. Use for any change to project files. Creates the same durable Sessions Hub session as the UI. If another active session holds that checkout, the start fails and names that session — tell the user, and do not start a second writer on the same path. An isolated worktree is its own checkout. Do NOT use for simply recording a task (use create_task) or for creating a new project (use create_project).",
            "parameters": {
                "type": "object",
                "properties": {
                    "project": {"type": "string", "description": "Project name"},
                    "task": {"type": "string", "description": "Task description / goal for the agent"},
                    "provider": {"type": "string", "description": "Optional agent provider. claude, codex, or cursor launches that CLI. hosted runs a Tinfoil or OpenRouter model with file tools and does not launch a CLI. Default orchestrated uses the HomeBase preferred provider."},
                    "model": {"type": "string", "description": "Optional catalog model id for provider=hosted, such as tinfoil/glm-5-3. Omit to use the pinned orchestrator model."},
                },
                "required": ["project", "task"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "brief_homebase",
            "description": "Get a deterministic HomeBase status brief across the whole machine: active supervised sessions, live terminal tabs (including standalone agents), what needs the user (approvals/blockers), and a recommended next step. Default is ALL workstreams/projects. Only pass workstream_id when the user explicitly asks about one workstream/project. Do NOT invent status via run_command when this tool is available.",
            "parameters": {
                "type": "object",
                "properties": {
                    "workstream_id": {
                        "type": "string",
                        "description": "Optional. Only set when the user explicitly scopes the brief to one workstream/channel.",
                    },
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "present_options",
            "description": "Show clickable options for the user to choose from. Use when offering choices.",
            "parameters": {
                "type": "object",
                "properties": {
                    "options": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "List of options the user can click",
                    }
                },
                "required": ["options"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "end_phone_call",
            "description": "End/hangup the current phone call when user says goodbye or wants to hang up",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "pair_with_client",
            "description": "Pair this phone call with a dashboard client for remote control. If no client_name given, pairs with the first connected client.",
            "parameters": {
                "type": "object",
                "properties": {
                    "client_name": {
                        "type": "string",
                        "description": "Name of the client to pair with (fuzzy matched). Omit to auto-select.",
                    }
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "unpair_client",
            "description": "Unpair the phone call from the dashboard client, returning to conversational mode.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "enable_type_mode",
            "description": "Enable type mode: all subsequent speech is sent as raw text to the terminal (or specified input). Bypasses AI interpretation. User says 'type mode' or 'start typing'.",
            "parameters": {
                "type": "object",
                "properties": {
                    "target": {
                        "type": "string",
                        "enum": ["terminal"],
                        "description": "Input target. Default: terminal.",
                    }
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "disable_type_mode",
            "description": "Disable type mode, return to normal voice chat.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "rename_client",
            "description": "Rename this client/device to a friendly name (e.g. 'tesla', 'office-mac', 'phone')",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {
                        "type": "string",
                        "description": "The new friendly name for this client",
                    }
                },
                "required": ["name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "set_layout",
            "description": "Switch the dashboard layout. Use when user says 'switch to kiosk mode', 'use mobile layout', 'desktop mode', etc.",
            "parameters": {
                "type": "object",
                "properties": {
                    "layout": {
                        "type": "string",
                        "enum": ["desktop", "mobile", "kiosk"],
                        "description": "Layout mode to switch to",
                    }
                },
                "required": ["layout"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "set_theme",
            "description": "Change the dashboard color theme. Use when user says 'dark theme', 'switch to modern', 'brutalist mode', etc.",
            "parameters": {
                "type": "object",
                "properties": {
                    "theme": {
                        "type": "string",
                        "enum": ["default", "modern", "brutalist"],
                        "description": "Theme to apply",
                    }
                },
                "required": ["theme"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "restart_server",
            "description": "Restart the RDC server. Use when user says 'restart server', 'reload server', 'reboot RDC'.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "server_status",
            "description": "Get current server health and status info.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "kill_terminal",
            "description": "Kill/close a terminal session. If no terminal_id given, kills the current project's terminal.",
            "parameters": {
                "type": "object",
                "properties": {
                    "terminal_id": {"type": "string", "description": "Terminal session ID to kill (optional — defaults to current project terminal)"},
                    "project": {"type": "string", "description": "Project whose terminal to kill (optional)"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "restart_terminal",
            "description": "Restart a terminal session. If no terminal_id given, restarts the current project's terminal.",
            "parameters": {
                "type": "object",
                "properties": {
                    "terminal_id": {"type": "string", "description": "Terminal session ID to restart (optional)"},
                    "project": {"type": "string", "description": "Project whose terminal to restart (optional)"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "toggle_sidebar",
            "description": "Toggle the sidebar panel open or closed.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "toggle_chat",
            "description": "Toggle the chat panel open or closed.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "restart_action",
            "description": "Restart a running service action (stop then start).",
            "parameters": {
                "type": "object",
                "properties": {
                    "process_id": {"type": "string", "description": "Action ID to restart"},
                },
                "required": ["process_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "stop_all_actions",
            "description": "Stop all running actions, optionally filtered to a project.",
            "parameters": {
                "type": "object",
                "properties": {
                    "project": {"type": "string", "description": "Only stop actions for this project (optional — omit to stop all)"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "start_all_actions",
            "description": "Start all stopped actions, optionally filtered to a project.",
            "parameters": {
                "type": "object",
                "properties": {
                    "project": {"type": "string", "description": "Only start actions for this project (optional — omit to start all)"},
                },
            },
        },
    },
    # ── A2UI: structured UI components in responses ──
    {
        "type": "function",
        "function": {
            "name": "present_ui",
            "description": "Present structured UI components to the user. Use for: approval requests, multi-choice, progress indicators, diff summaries, file lists. The components render as interactive elements in the chat.",
            "parameters": {
                "type": "object",
                "properties": {
                    "components": {
                        "type": "array",
                        "description": "Array of UI components to render",
                        "items": {
                            "type": "object",
                            "properties": {
                                "type": {
                                    "type": "string",
                                    "enum": ["text", "code", "actions", "confirm", "input", "progress", "diff", "file_list", "task_card"],
                                    "description": "Component type",
                                },
                                "content": {"type": "string", "description": "Text content (for text/code types)"},
                                "language": {"type": "string", "description": "Language hint (for code type)"},
                                "label": {"type": "string", "description": "Label or title"},
                                "title": {"type": "string", "description": "Title (for confirm/task_card)"},
                                "description": {"type": "string", "description": "Description text"},
                                "placeholder": {"type": "string", "description": "Placeholder (for input type)"},
                                "multiline": {"type": "boolean", "description": "Multiline input"},
                                "items": {
                                    "type": "array",
                                    "description": "Action buttons (for actions type)",
                                    "items": {
                                        "type": "object",
                                        "properties": {
                                            "id": {"type": "string"},
                                            "label": {"type": "string"},
                                            "style": {"type": "string", "enum": ["primary", "danger", "default"]},
                                        },
                                        "required": ["id", "label"],
                                    },
                                },
                                "confirm_label": {"type": "string"},
                                "cancel_label": {"type": "string"},
                                "steps": {
                                    "type": "array",
                                    "description": "Progress steps",
                                    "items": {
                                        "type": "object",
                                        "properties": {
                                            "label": {"type": "string"},
                                            "status": {"type": "string", "enum": ["pending", "running", "done", "failed"]},
                                        },
                                        "required": ["label", "status"],
                                    },
                                },
                                "files": {
                                    "type": "array",
                                    "description": "File entries (for diff/file_list)",
                                    "items": {
                                        "type": "object",
                                        "properties": {
                                            "path": {"type": "string"},
                                            "additions": {"type": "integer"},
                                            "deletions": {"type": "integer"},
                                            "status": {"type": "string"},
                                            "description": {"type": "string"},
                                        },
                                        "required": ["path"],
                                    },
                                },
                                "summary": {"type": "string"},
                                "status": {"type": "string"},
                                "project": {"type": "string"},
                            },
                            "required": ["type"],
                        },
                    },
                },
                "required": ["components"],
            },
        },
    },
    # ── Read-only inspection tools ──
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "Read a file from the project directory. Use when user asks about a specific file or you need to inspect code.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "File path relative to project root (e.g. 'src/main.py', 'package.json')"},
                    "project": {"type": "string", "description": "Project name (optional — uses active project if omitted)"},
                    "max_lines": {"type": "integer", "description": "Max lines to return (default: 100)"},
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "fetch_url",
            "description": "Fetch a URL and return its content. Use when the user shares a link and asks you to look at it, analyze a webpage, or reference external content. Returns the page text (HTML stripped to readable text).",
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "The URL to fetch"},
                    "raw_html": {"type": "boolean", "description": "Return raw HTML instead of extracted text (default: false)"},
                },
                "required": ["url"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_sessions",
            "description": "List active supervised sessions (pending, running, waiting, verifying). Optional project filter. Returns id, project, goal, status, blocker, and control_owner from the session row. Does not include terminal output.",
            "parameters": {
                "type": "object",
                "properties": {
                    "project": {"type": "string", "description": "Optional project name. Omit to list every active session."},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "session_status",
            "description": "Status of one supervised session by id. Returns the row fields plus output_summary and approval_pending. When approval_pending is true, an approval is waiting for the person in the session. Do not invent a decision. Does not include terminal output or approval text.",
            "parameters": {
                "type": "object",
                "properties": {
                    "session_id": {"type": "string", "description": "Session id"},
                },
                "required": ["session_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "instruct_session",
            "description": "Send a follow-up to a finished supervised session (verifying, completed, done, failed, or cancelled) and resume that same session. Refuses while the session is running or waiting, and does not type into a live terminal.",
            "parameters": {
                "type": "object",
                "properties": {
                    "session_id": {"type": "string", "description": "Session id"},
                    "instruction": {"type": "string", "description": "What the agent should do next"},
                },
                "required": ["session_id", "instruction"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "cancel_session",
            "description": "Stop a running supervised session and keep its record. Refuses while the session is verifying or already finished.",
            "parameters": {
                "type": "object",
                "properties": {
                    "session_id": {"type": "string", "description": "Session id"},
                },
                "required": ["session_id"],
            },
        },
    },
    # ── Workstream (channel) tools ──
    {
        "type": "function",
        "function": {
            "name": "list_workstreams",
            "description": "List all workstreams (channels). Returns names, projects, and status.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "switch_workstream",
            "description": "Switch to a different workstream by name (fuzzy matched). Use when user says 'switch to X', 'open workstream X', 'go to the X workstream'. Pass only the workstream's core name — do NOT include the word 'workstream' or 'channel' in the `name` param, and do NOT include the leading '#'. For example if the user says 'switch to web-app workstream', call this with name='web-app'.",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Workstream core name (no '#' prefix, no 'workstream' suffix). Fuzzy matched."},
                },
                "required": ["name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "create_workstream",
            "description": "Create a new workstream (a chat/coordination channel), optionally linked to a project. Workstreams are for communication threads — NOT code. Use when the user says 'new workstream', 'new channel', 'new chat', 'start a conversation about X'. Do NOT use for creating code/projects (use create_project).",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Workstream name"},
                    "project": {"type": "string", "description": "Project to link (optional)"},
                },
                "required": ["name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "archive_workstream",
            "description": "Archive a workstream. Use when user says 'archive workstream', 'close workstream', 'remove workstream'.",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Workstream name (fuzzy matched). If omitted, archives the current active workstream."},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "delete_workstream",
            "description": "Permanently delete a workstream and all its messages. Use when user says 'delete workstream' or 'delete this workstream'.",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Workstream name (fuzzy matched). If omitted, deletes the current active workstream."},
                },
            },
        },
    },
]

# Trimmed tool set for local models — fewer tools = less context = faster responses
_LOCAL_TOOL_NAMES = {
    "navigate", "select_project", "show_tab", "open_terminal", "focus_terminal",
    "send_to_terminal", "read_terminal_output",
    "start_action", "stop_action", "execute_action", "create_task", "create_project",
    "spawn_agent", "brief_homebase", "present_options", "present_ui", "select_collection",
    "set_layout", "set_theme", "restart_server", "restart_action",
    "kill_terminal", "restart_terminal", "toggle_sidebar", "toggle_chat",
    "read_file", "fetch_url",
    "list_sessions", "session_status", "instruct_session", "cancel_session",
    "list_workstreams", "switch_workstream", "create_workstream",
    "archive_workstream", "delete_workstream",
}
ORCHESTRATOR_TOOLS_LOCAL = [t for t in ORCHESTRATOR_TOOLS if t["function"]["name"] in _LOCAL_TOOL_NAMES]

# Tools whose results should be fed back to the LLM (triggers follow-up call)
TOOLS_WITH_OUTPUT = {
    "read_file", "fetch_url",
    "open_terminal", "send_to_terminal", "read_terminal_output",
    "list_workstreams", "browser_snapshot", "browser_text",
    "browser_tabs", "browser_find", "server_status", "brief_homebase",
    "spawn_agent", "list_sessions", "session_status", "instruct_session", "cancel_session",
}

# ---------------------------------------------------------------------------
# Tool routing scope — single source of truth for post-execution behaviour.
#
# Each orchestrator tool falls into exactly one scope:
#
#   client_nav  The action mutates only client-side UI state (zustand stores,
#               routing). Routed directly to the originating client so other
#               devices don't flip layout; short confirmations don't land in
#               chat history (the UI change is the confirmation).
#
#   control     The action creates, destroys, renames, or otherwise mutates
#               a shared RDC-level resource (project, workstream, server).
#               The orchestrator response posts to the #system workstream
#               regardless of where the user spoke from, and the originating
#               client gets a toast so they know where it went.
#
#   workstream  Default. The orchestrator response posts to the originating
#               channel — normal workstream chat behaviour.
#
# Adding a new tool: append to ORCHESTRATOR_TOOLS above, then classify it
# here. Tools not listed default to "workstream".
# ---------------------------------------------------------------------------

SYSTEM_CHANNEL_ID = "ch-system"

_TOOL_SCOPES: dict[str, str] = {
    # Client-side UI navigation — applied instantly on originating client only.
    "navigate": "client_nav",
    "select_project": "client_nav",
    "select_collection": "client_nav",
    "show_tab": "client_nav",
    "set_layout": "client_nav",
    "set_theme": "client_nav",
    "toggle_sidebar": "client_nav",
    "toggle_chat": "client_nav",
    "switch_workstream": "client_nav",
    "focus_terminal": "client_nav",
    # Control-plane — response routed to #system, origin client gets a toast.
    "create_project": "control",
    "add_project": "control",
    "create_workstream": "control",
    "archive_workstream": "control",
    "delete_workstream": "control",
    "restart_server": "control",
    # Everything else defaults to "workstream".
}

_SCOPE_HINTS: dict[str, str] = {
    "client_nav": "UI-only: applies instantly on the originating client; no chat message is produced.",
    "control": "Control-plane: the confirmation is posted to the #system workstream regardless of origin.",
    "workstream": "",
}


def _augment_tools_with_scope(tools: list[dict]) -> None:
    """Append the scope hint to each tool's LLM-facing description, in place.

    Gives the model a clearer semantic boundary between workstream-level tools
    (create_task, spawn_agent) and control-plane tools (create_project,
    create_workstream) at zero extra prompt-engineering cost — a new tool
    added to _TOOL_SCOPES automatically gets the hint surfaced to the LLM.
    """
    for t in tools:
        fn = t.get("function") or {}
        name = fn.get("name", "")
        scope = _TOOL_SCOPES.get(name, "workstream")
        hint = _SCOPE_HINTS.get(scope, "")
        if not hint:
            continue
        desc = (fn.get("description") or "").rstrip()
        if hint in desc:
            continue
        sep = "" if not desc or desc.endswith(".") else "."
        fn["description"] = f"{desc}{sep} {hint}".strip()


_augment_tools_with_scope(ORCHESTRATOR_TOOLS)


# Derived sets — kept for backward compatibility with existing imports.
CLIENT_NAV_ACTIONS: set[str] = {n for n, s in _TOOL_SCOPES.items() if s == "client_nav"}
CONTROL_INTENTS: set[str] = {n for n, s in _TOOL_SCOPES.items() if s == "control"}


def _validate_tool_scopes() -> None:
    """Fail loud if _TOOL_SCOPES drifts from ORCHESTRATOR_TOOLS.

    Catches the common mistake of renaming a tool or removing it from the
    registry while leaving a dangling scope entry (which would silently
    never match at runtime). Raising at import time means the server won't
    start with a broken config.
    """
    tool_names = {t["function"]["name"] for t in ORCHESTRATOR_TOOLS}
    unknown = set(_TOOL_SCOPES) - tool_names
    if unknown:
        raise RuntimeError(
            f"_TOOL_SCOPES has entries that don't match any ORCHESTRATOR_TOOLS "
            f"name: {sorted(unknown)}. Remove them or restore the tool."
        )


_validate_tool_scopes()


# ---------------------------------------------------------------------------
# Data models
# ---------------------------------------------------------------------------

@dataclass
class ToolCall:
    name: str
    params: dict
    result: dict | None = None


@dataclass
class IntentResult:
    response: str
    actions: list[ToolCall] = field(default_factory=list)
    options: list[str] = field(default_factory=list)
    ui_components: list[dict] = field(default_factory=list)
    usage: dict = field(default_factory=dict)


@dataclass
class ProjectInfo:
    name: str
    description: Optional[str] = None
    collection: Optional[str] = None
    collection_id: Optional[str] = None


@dataclass
class OrchestratorContext:
    project: Optional[str] = None
    collection: Optional[str] = None
    projects: list[str] = field(default_factory=list)
    project_details: list[ProjectInfo] = field(default_factory=list)
    collections: list[str] = field(default_factory=list)
    processes: list[dict] = field(default_factory=list)
    tasks: list[dict] = field(default_factory=list)
    terminals: list[dict] = field(default_factory=list)
    agents: list[dict] = field(default_factory=list)
    contexts: list[dict] = field(default_factory=list)
    terminal_open: bool = False
    channel: str = "desktop"
    connected_clients: list[dict] = field(default_factory=list)
    active_call_sid: Optional[str] = None
    client_id: Optional[str] = None
    paired_client_id: Optional[str] = None
    paired_client_name: Optional[str] = None
    project_profile: Optional[dict] = None
    pinchtab_available: bool = False
    pinchtab_tabs: list[dict] = field(default_factory=list)
    workstreams: list[dict] = field(default_factory=list)
    active_workstream: Optional[str] = None
    active_workstream_id: Optional[str] = None
    user_message: str = ""


# ---------------------------------------------------------------------------
# Fuzzy matching
# ---------------------------------------------------------------------------

def fuzzy_match(query: str, candidates: list[str]) -> Optional[str]:
    """Fuzzy match a query against a list of candidates."""
    if not query or not candidates:
        return None

    q = query.lower().strip().replace(" ", "-")

    # Exact match
    for c in candidates:
        if c.lower() == q:
            return c

    # Substring match
    matches = [c for c in candidates if q in c.lower()]
    if len(matches) == 1:
        return matches[0]

    # Partial word match — query words all appear somewhere in candidate
    q_words = query.lower().split()
    if q_words:
        word_matches = []
        for c in candidates:
            cl = c.lower()
            if all(w in cl for w in q_words):
                word_matches.append(c)
        if len(word_matches) == 1:
            return word_matches[0]
        if word_matches:
            # Return shortest match (most specific)
            return min(word_matches, key=len)

    # If substring found multiple, return shortest
    if matches:
        return min(matches, key=len)

    return None


def fuzzy_match_action(query: str, processes: list[dict]) -> Optional[str]:
    """Fuzzy match an action query against available actions."""
    ids = [p.get("id", "") for p in processes if p.get("id")]
    names = [p.get("name", "") for p in processes if p.get("name")]

    # Try matching against IDs first (more specific)
    result = fuzzy_match(query, ids)
    if result:
        return result

    # Try matching against names, then map back to ID
    name_match = fuzzy_match(query, names)
    if name_match:
        for p in processes:
            if p.get("name") == name_match:
                return p.get("id", name_match)

    return None


# ---------------------------------------------------------------------------
# Nanobot config — global orchestrator settings stored in ~/.rdc/nanobot.json
# ---------------------------------------------------------------------------

AVAILABLE_MODELS = [
    {"id": "google/gemini-2.5-flash", "name": "Gemini 2.5 Flash", "tier": "fast"},
    {"id": "anthropic/claude-haiku-4-5-20251001", "name": "Claude Haiku 4.5", "tier": "fast"},
    {"id": "anthropic/claude-sonnet-4", "name": "Claude Sonnet 4", "tier": "mid"},
    {"id": "openai/gpt-4o-mini", "name": "GPT-4o Mini", "tier": "fast"},
    {"id": "openai/gpt-4o", "name": "GPT-4o", "tier": "mid"},
]

_RETIRED_MODEL_MIGRATIONS = {
    "google/gemini-2.0-flash-001": "google/gemini-2.5-flash",
    "google/gemini-2.0-flash": "google/gemini-2.5-flash",
}

DEFAULT_NANOBOT_CONFIG = {
    "model_fast": "google/gemini-2.5-flash",
    "model_mid": "anthropic/claude-sonnet-4",
    "word_threshold": 12,  # Messages with <= this many words use fast model
    "max_tokens": 1000,
    "compress_enabled": False,  # Enable LLMLingua-2 prompt compression
    "compress_rate": 0.5,      # Keep this fraction of tokens (0.5 = 50%)
    "projects_base_path": "",  # Base directory for new projects (empty = ~/projects)
    "ollama_model": "gemma4",  # Local Ollama model name
    "llm_provider": "cloud",    # "cloud" (OpenRouter/OpenAI), "tinfoil", "ollama", or custom id
    "fallback_provider": "",    # Optional secondary provider used if primary fails
    "routing_mode": "auto",     # "auto" (complexity-based) or "manual" (word-count)
    "model_overrides": {},      # Legacy flat overrides (migrated/scoped via provider_overrides)
    "provider_overrides": {},   # Per-provider tier pins: {"tinfoil": {"model_trivial": "..."}}
}


def _migrate_retired_model(model_id: Any) -> Any:
    if isinstance(model_id, str):
        return _RETIRED_MODEL_MIGRATIONS.get(model_id.strip(), model_id)
    return model_id


def _nanobot_config_path() -> Path:
    from .config import get_rdc_home
    return get_rdc_home() / "nanobot.json"


def load_nanobot_config() -> dict:
    """Load nanobot config from disk, auto-migrating any retired model IDs."""
    path = _nanobot_config_path()
    if path.exists():
        try:
            with open(path) as f:
                stored = _json_mod.load(f)
            # Merge with defaults for any missing keys
            merged = {**DEFAULT_NANOBOT_CONFIG, **stored}
            merged["model_fast"] = _migrate_retired_model(merged.get("model_fast"))
            merged["model_mid"] = _migrate_retired_model(merged.get("model_mid"))
            if isinstance(merged.get("model_overrides"), dict):
                merged["model_overrides"] = {
                    k: _migrate_retired_model(v) for k, v in merged["model_overrides"].items()
                }
            return merged
        except Exception:
            pass
    return dict(DEFAULT_NANOBOT_CONFIG)


def save_nanobot_config(config: dict) -> dict:
    """Save nanobot config to disk. Returns the saved config."""
    path = _nanobot_config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    merged = {**DEFAULT_NANOBOT_CONFIG, **config}
    with open(path, "w") as f:
        _json_mod.dump(merged, f, indent=2)
    return merged


# ---------------------------------------------------------------------------
# Layer 1: JSONL audit log — every interaction, by day
# ---------------------------------------------------------------------------

def _nanobot_log_dir() -> Path:
    from .config import get_rdc_home
    d = get_rdc_home() / "nanobot_logs"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _nanobot_log_path(day: date) -> Path:
    return _nanobot_log_dir() / f"nanobot_{day.isoformat()}.jsonl"


def log_nanobot_interaction(
    *,
    channel: str,
    project: Optional[str],
    message: str,
    response: str,
    actions: list[dict],
    model: str,
    prompt_tokens: int = 0,
    completion_tokens: int = 0,
    duration_ms: int = 0,
    flags: list[str] | None = None,
) -> None:
    """Append a nanobot interaction to today's JSONL log file."""
    entry = {
        "ts": datetime.now().isoformat(timespec="seconds"),
        "channel": channel,
        "project": project,
        "message": message,
        "response": response,
        "actions": actions,
        "model": model,
        "tokens": {"prompt": prompt_tokens, "completion": completion_tokens},
        "duration_ms": duration_ms,
        "flags": flags or [],
    }
    try:
        path = _nanobot_log_path(date.today())
        with open(path, "a") as f:
            f.write(_json_mod.dumps(entry, ensure_ascii=False) + "\n")
    except Exception:
        logger.exception("Failed to write nanobot log")


def load_recent_history(n: int = 5, project: Optional[str] = None) -> list[dict]:
    """Load the last N nanobot interactions from today + yesterday, scoped to `project` when given."""
    entries: list[dict] = []
    target_proj = (project or "").strip().lower()
    for day in [date.today() - timedelta(days=1), date.today()]:
        path = _nanobot_log_path(day)
        if not path.exists():
            continue
        try:
            with open(path) as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        entry = _json_mod.loads(line)
                    except (ValueError, TypeError):
                        continue
                    if target_proj and str(entry.get("project") or "").strip().lower() != target_proj:
                        continue
                    entries.append(entry)
        except Exception:
            logger.exception("Failed to read nanobot log %s", path)
    return entries[-n:] if len(entries) > n else entries


# ---------------------------------------------------------------------------
# Layer 2: Per-project memory — curated knowledge
# ---------------------------------------------------------------------------

def _project_memory_dir(project_name: str) -> Path:
    from .config import get_rdc_home
    d = get_rdc_home() / "project_memory" / project_name
    d.mkdir(parents=True, exist_ok=True)
    return d


def _project_memory_path(project_name: str) -> Path:
    return _project_memory_dir(project_name) / "memory.jsonl"


def append_project_memory(project: str, entry: dict) -> None:
    """Append a knowledge entry to a project's memory."""
    entry.setdefault("ts", datetime.now().isoformat(timespec="seconds"))
    entry.setdefault("source", "nanobot")
    try:
        path = _project_memory_path(project)
        with open(path, "a") as f:
            f.write(_json_mod.dumps(entry, ensure_ascii=False) + "\n")
    except Exception:
        logger.exception("Failed to write project memory for %s", project)


def load_project_memory(project: str, n: int = 10) -> list[dict]:
    """Load last N knowledge entries for a project."""
    path = _project_memory_path(project)
    if not path.exists():
        return []
    entries: list[dict] = []
    try:
        with open(path) as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    entries.append(_json_mod.loads(line))
                except (ValueError, TypeError):
                    continue
    except Exception:
        logger.exception("Failed to read project memory for %s", project)
    return entries[-n:] if len(entries) > n else entries


KNOWLEDGE_EXTRACTION_PROMPT = """You are a knowledge extractor for a software project management system.
Given a user message and assistant response, extract key facts worth remembering about the project.

Return ONLY valid JSON (no markdown fences):
{"worth_saving": true/false, "type": "conversation|decision|user_story|task|design|bug|feature", "summary": "one line summary", "details": "optional extra context or empty string"}

If the interaction is just a simple command (start process, navigate, switch tabs, select project, etc.) with no knowledge value, return:
{"worth_saving": false}"""


async def extract_knowledge(
    message: str, response: str, project: str, actions: list[dict]
) -> None:
    """Extract key facts from an interaction and append to project memory.

    Runs as a fire-and-forget async task — never blocks the orchestrator response.
    """
    import asyncio

    # Quick filter: skip pure navigation/command actions with no conversational content
    action_only_names = {"navigate", "show_tab", "show_logs", "show_screenshots",
                         "search_projects", "select_project", "select_collection"}
    if actions:
        action_names = {a.get("action", "") for a in actions}
        if action_names and action_names.issubset(action_only_names):
            return

    try:
        engine = get_intent_engine()

        user_content = f"User: {message}\nAssistant: {response}"
        if actions:
            action_strs = [a.get("action", "?") for a in actions]
            user_content += f"\nActions executed: {', '.join(action_strs)}"

        ke_model = select_model("")  # short message → fast model (or ollama model)

        def _call():
            return engine._create_completion(
                model=ke_model,
                messages=[
                    {"role": "system", "content": KNOWLEDGE_EXTRACTION_PROMPT},
                    {"role": "user", "content": user_content},
                ],
                max_tokens=200,
            )

        resp = await asyncio.to_thread(_call)
        text = (resp.choices[0].message.content or "").strip()

        # Strip markdown fences if present
        if text.startswith("```"):
            text = text.split("\n", 1)[-1].rsplit("```", 1)[0].strip()

        parsed = _json_mod.loads(text)
        if not parsed.get("worth_saving"):
            return

        append_project_memory(project, {
            "type": parsed.get("type", "conversation"),
            "summary": parsed.get("summary", ""),
            "details": parsed.get("details", ""),
        })
    except Exception:
        logger.debug("Knowledge extraction failed for %s", project, exc_info=True)


# ---------------------------------------------------------------------------
# Git activity
# ---------------------------------------------------------------------------

def fetch_git_activity(project_path: str, n: int = 5) -> list[str]:
    """Fetch last N git commits from a project directory. Returns [] on failure."""
    try:
        result = subprocess.run(
            ["git", "log", "--oneline", f"-{n}"],
            cwd=project_path,
            capture_output=True,
            text=True,
            timeout=2,
        )
        if result.returncode != 0:
            return []
        return [l.strip() for l in result.stdout.strip().split("\n") if l.strip()]
    except (subprocess.TimeoutExpired, FileNotFoundError, OSError):
        return []
    except Exception:
        logger.debug("Git log failed for %s", project_path, exc_info=True)
        return []


def _resolve_project_path(project_name: Optional[str]) -> Optional[str]:
    """Resolve a project name to its filesystem path."""
    if not project_name:
        return None
    try:
        from .db.repositories import get_project_repo
        repo = get_project_repo()
        proj = repo.get(project_name)
        return proj.path if proj else None
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Prompt compression (LLMLingua-2)
# ---------------------------------------------------------------------------

_compressor = None
_compressor_failed = False


def _get_compressor():
    """Lazy-load the LLMLingua-2 prompt compressor (singleton)."""
    global _compressor, _compressor_failed
    if _compressor is not None:
        return _compressor
    if _compressor_failed:
        return None
    try:
        from llmlingua import PromptCompressor
        _compressor = PromptCompressor(
            "microsoft/llmlingua-2-xlm-roberta-large-meetingbank",
            use_llmlingua2=True,
            device_map="cpu",
        )
        logger.info("LLMLingua-2 compressor loaded")
        return _compressor
    except Exception:
        _compressor_failed = True
        logger.info("LLMLingua-2 not available — running without compression")
        return None


def compress_context(text: str, rate: float = 0.5) -> str:
    """Compress a text block using LLMLingua-2. Returns original on failure."""
    compressor = _get_compressor()
    if compressor is None or not text.strip():
        return text
    try:
        result = compressor.compress_prompt(
            [text],
            rate=rate,
            force_tokens=["\n", "?", ":", "[", "]", "(", ")"],
        )
        compressed = result.get("compressed_prompt", text)
        original_tokens = result.get("origin_tokens", 0)
        compressed_tokens = result.get("compressed_tokens", 0)
        if original_tokens:
            logger.debug(
                "Prompt compressed: %d -> %d tokens (%.0f%%)",
                original_tokens, compressed_tokens,
                100 * compressed_tokens / original_tokens,
            )
        return compressed
    except Exception:
        logger.debug("Compression failed, using original", exc_info=True)
        return text


# ---------------------------------------------------------------------------
# Model selection
# ---------------------------------------------------------------------------

def select_model(message: str) -> str:
    """Select LLM model based on message complexity and nanobot config.

    Legacy entry point — delegates to ModelRouter for auto mode.
    """
    return _get_model_router().select(message)


# ---------------------------------------------------------------------------
# Complexity estimation & auto model routing
# ---------------------------------------------------------------------------

import re as _re

# Regex patterns for trivial UI commands
_TRIVIAL_PATTERNS = _re.compile(
    r"^("
    r"show\s+(dashboard|logs|activity|screenshots|browser|tasks?|processes|chat|system|project|pinchtab)"
    r"|open\s+(browser|terminal|settings|admin|preview)"
    r"|go\s+to\s+(dashboard|settings|admin|debug)"
    r"|switch\s+to\s+\w+"
    r"|toggle\s+(sidebar|chat)"
    r"|dark\s+mode|light\s+mode"
    r"|focus\s+(terminal|input|search|command)"
    r"|search\s+projects?"
    r"|show\s+tab"
    r")$",
    _re.IGNORECASE,
)

_REASONING_KEYWORDS = _re.compile(
    r"\b(explain|why|how\s+does|compare|analyze|debug|plan|what\s+went\s+wrong|"
    r"difference\s+between|pros?\s+and\s+cons?|trade.?offs?|reason|understand|evaluate)\b",
    _re.IGNORECASE,
)

_COMPLEX_KEYWORDS = _re.compile(
    r"\b(create|build|implement|spawn|configure|set\s*up|scaffold|generate|deploy|migrate|refactor)\b",
    _re.IGNORECASE,
)

# Per-tier budgets and model ranking live in model_catalog.TIER_PROFILES.


def _estimate_complexity(message: str, conversation_depth: int = 0) -> str:
    """Estimate the complexity tier of a user message using heuristics.

    Returns one of: "trivial", "simple", "complex", "reasoning".
    """
    text = message.strip()
    words = text.split()
    word_count = len(words)

    # 1. Regex match trivial UI patterns
    if _TRIVIAL_PATTERNS.match(text):
        return "trivial"

    # 2. Very short → simple
    if word_count <= 5 and not _REASONING_KEYWORDS.search(text):
        return "simple"

    # 3. Reasoning keywords or long + deep conversation → reasoning
    if _REASONING_KEYWORDS.search(text):
        return "reasoning"
    if word_count > 30 and conversation_depth > 5:
        return "reasoning"

    # 4. Complex keywords or deep conversation or long message → complex
    if _COMPLEX_KEYWORDS.search(text):
        return "complex"
    if conversation_depth > 5:
        return "complex"
    if word_count > 25:
        return "complex"

    # 5. Medium-length without special keywords → simple
    if word_count <= 12:
        return "simple"

    # 6. Default
    return "complex"


class ModelRouter:
    """Routes messages to the cheapest capable model based on complexity."""

    def __init__(self):
        self._models_cache: list[dict] | None = None

    def invalidate(self):
        """Clear cached models so they're reloaded on next select()."""
        self._models_cache = None

    def _load_models(self) -> list[dict]:
        """Load normalized models from disk cache (populated by /models?refresh=true)."""
        if self._models_cache is not None:
            return self._models_cache
        try:
            from .config import get_rdc_home
            from .model_catalog import normalize_models
            cache_path = get_rdc_home() / "data" / "models_cache.json"
            if cache_path.exists():
                import json
                data = json.loads(cache_path.read_text())
                self._models_cache = normalize_models(data.get("models") or [])
            else:
                self._models_cache = []
        except Exception:
            self._models_cache = []
        return self._models_cache

    def select(
        self,
        message: str,
        conversation_depth: int = 0,
        *,
        provider_override: str | None = None,
    ) -> str:
        """Select the best model for a message.

        1. ollama → return ollama model (bypass)
        2. routing_mode == "manual" → legacy word-count selection
        3. Auto: estimate complexity, check per-provider overrides, pick from cache
        """
        cfg = load_nanobot_config()

        provider = provider_override or cfg.get("llm_provider", "cloud")

        # Ollama bypass
        if provider == "ollama":
            return cfg.get("ollama_model", "qwen3.5")

        # Manual mode uses the fast/mid pins only when they belong to this provider.
        if cfg.get("routing_mode", "auto") == "manual":
            from .inference import canonical_provider, pin_on_provider
            scoped = canonical_provider(provider)
            chosen = self._legacy_select(message, cfg)
            if pin_on_provider(chosen, scoped):
                return chosen
            logger.info("Ignoring manual model %s; it is not on provider %s", chosen, scoped)

        # Auto mode
        tier = _estimate_complexity(message, conversation_depth)
        logger.debug("Auto-routing: tier=%s message=%r", tier, message[:80])

        # Check per-provider tier override first, then legacy flat overrides (scoped to this host).
        from .inference import TINFOIL_DEFAULT_MODEL, canonical_provider, matches_llm_provider, pin_on_provider

        scoped = canonical_provider(provider)
        provider_map = (cfg.get("provider_overrides") or {}).get(scoped) or {}
        legacy_overrides = cfg.get("model_overrides") or {}
        override_key = f"model_{tier}"
        raw_override = str(provider_map.get(override_key) or legacy_overrides.get(override_key) or "")
        pinned = pin_on_provider(raw_override, scoped)
        if pinned:
            return pinned
        if raw_override.strip():
            logger.info(
                "Ignoring %s pin %s; it is not on provider %s",
                override_key, raw_override, scoped,
            )

        # Pick from the models cache, scoped to the selected provider
        models = [m for m in self._load_models() if matches_llm_provider(m, scoped)]
        if not models:
            if scoped == "tinfoil":
                return TINFOIL_DEFAULT_MODEL
            if scoped == "openrouter":
                return self._legacy_select_for_tier(tier, cfg)
            logger.warning("No cached models for provider %s; refresh models in settings", scoped)
            return ""

        return self._pick_model(models, tier, cfg)

    def _legacy_select(self, message: str, cfg: dict) -> str:
        """Original word-count based selection."""
        threshold = cfg.get("word_threshold", 12)
        if len(message.split()) <= threshold:
            return cfg.get("model_fast", DEFAULT_NANOBOT_CONFIG["model_fast"])
        return cfg.get("model_mid", DEFAULT_NANOBOT_CONFIG["model_mid"])

    def _legacy_select_for_tier(self, tier: str, cfg: dict) -> str:
        """Map tier to legacy fast/mid when no models cache is available."""
        if tier in ("trivial", "simple"):
            return cfg.get("model_fast", DEFAULT_NANOBOT_CONFIG["model_fast"])
        return cfg.get("model_mid", DEFAULT_NANOBOT_CONFIG["model_mid"])

    def _pick_model(self, models: list[dict], tier: str, cfg: dict) -> str:
        """Best model inside the already scoped provider for this tier."""
        from .model_catalog import rank_models

        ranked = rank_models(models, tier)
        if not ranked:
            return self._legacy_select_for_tier(tier, cfg)
        selected = ranked[0]["id"]
        logger.debug("Auto-routing selected: %s (tier=%s, candidates=%d)", selected, tier, len(ranked))
        return selected


_model_router: Optional[ModelRouter] = None


def _get_model_router() -> ModelRouter:
    global _model_router
    if _model_router is None:
        _model_router = ModelRouter()
    return _model_router


# ---------------------------------------------------------------------------
# System prompt builder
# ---------------------------------------------------------------------------

def build_system_prompt(
    ctx: OrchestratorContext,
    recent_history: list[dict] | None = None,
    project_memory: list[dict] | None = None,
    git_commits: list[str] | None = None,
    thread_summary: str | None = None,
    current_context: str | None = None,
    knowledge_pack: str | None = None,
    model: str | None = None,
    provider: str | None = None,
) -> str:
    """Build a system prompt with static instructions + compressed dynamic context."""

    # === STATIC INSTRUCTIONS (never compressed) ===
    instructions = [
        "You are the RDC workstream orchestrator. You help the user with their development work.",
        "Be concise. When you use tools, explain what you found or did.",
    ]
    if model:
        host = provider or "the configured provider"
        instructions.extend([
            "",
            f"THIS CHAT TURN is answered by model `{model}` on `{host}`.",
            "If asked which model or provider this chat is using, answer from that line.",
            "Do not infer it from model_fast, model_mid, old session notes, or by reading nanobot.json.",
        ])
    instructions.extend([
        "You have memory of recent conversations and project knowledge — use it to answer questions.",
        "",
        "FOCUS on tasks that require intelligence:",
        "- Use read_file to examine code and explain it.",
        "- Use run_command to inspect code, run tests, and check git status, and SUMMARIZE the results.",
        "- run_command is for inspection. Project file changes go through spawn_agent.",
        "- Answer questions about the project, architecture, or code from context.",
        "- Use create_task to record work without starting an agent.",
        "",
        "WHEN TO USE spawn_agent (creates a supervised coding session):",
        "- Any change to project files, including a one-line fix",
        "- The user asks to build, implement, fix, refactor, or write tests",
        "spawn_agent starts a supervised session with the HomeBase preferred provider, or the provider argument.",
        "provider=hosted runs the pinned Tinfoil or OpenRouter model directly, with file tools in the worktree, and does not launch a CLI.",
        "Pass model (for example tinfoil/glm-5-3) with provider=hosted when the user names a model.",
        "A chat with no workstream selected starts the session on #system.",
        "An isolated worktree is its own checkout, so a second session on the same project can start when the first is not using the project directory.",
        "After spawn_agent returns, tell the user whether the session started. Include the session id and status on success.",
        "If spawn_agent fails, say that it failed and include the error. Do not say it started.",
        "Use list_sessions and session_status to report a session. Repeat the session id and status from the tool result.",
        "If approval_pending is true, tell the person an approval is waiting in the session. Do not invent a decision.",
        "Use instruct_session for a follow-up after the session has finished. A running or waiting session keeps control.",
        "Use cancel_session when the person asks to stop a session.",
        "",
        "PROJECT CONTROL & LIVE TABS:",
        "- You are the persistent Project Control desk for this workstream. You can:",
        "  * Spawn interactive live tabs (`open_terminal` with optional `command` like 'claude', 'codex', 'agy', or '' for a plain shell).",
        "  * Inspect what an open tab is doing (`read_terminal_output`) or send commands/input into it (`send_to_terminal`).",
        "  * Launch bounded supervised goals (`spawn_agent`) when the user wants autonomous work in the background.",
        "  * Start/stop project services (`start_action`, `stop_action`, `restart_action`).",
        "- DO NOT call UI-only navigation tools (`show_tab`, `navigate`, `focus_terminal`) unless the user explicitly asks to switch views or is on a phone call.",
        "",
        "When the user asks for HomeBase status, what's running, what needs them, or a brief — "
        "call brief_homebase (deterministic). Do NOT invent session status via run_command. "
        "Exact phrases like 'brief me' may already be handled client-side without calling you.",
        "",
        "When the user asks to 'review changes' or inspect git, use run_command to gather information "
        "and respond with a clear summary. Don't just open a terminal.",
        "",
        "IMPORTANT: When you offer choices or ask for approval, ALWAYS use the present_ui tool instead of "
        "writing 'Would you like me to...' as text. The user should be able to CLICK their choice, not type it.",
        "- Offering 2-4 options → present_ui with 'actions' type",
        "- Yes/no decision → present_ui with 'confirm' type",
        "- Need user to type something → present_ui with 'input' type",
        "- Showing file changes → present_ui with 'diff' type",
        "- Multi-step plan → present_ui with 'progress' type",
        "You can combine text content with a present_ui call — explain your reasoning in the response text, "
        "then use present_ui for the interactive part.",
        "",
        "IMPORTANT: Only use browser tools when the user explicitly asks to interact with a browser tab.",
        "",
        "ROUTING: Some tools are 'control-plane' (create_project, add_project, "
        "create_workstream, archive_workstream, delete_workstream, restart_server). "
        "Their confirmations are automatically posted to the #system workstream, and "
        "the originating client gets a toast. Just execute the tool normally — do NOT "
        "narrate this routing to the user and do NOT pick a workstream-scoped tool "
        "(e.g. create_task) just because the user is currently in a project workstream.",
        "",
        "NAVIGATION ACTIONS ARE LOW-RISK AND REVERSIBLE. For switch_workstream, "
        "select_project, select_collection, show_tab, set_layout, set_theme, "
        "toggle_sidebar, toggle_chat, navigate, open_browser, focus_terminal: "
        "execute IMMEDIATELY. NEVER ask 'is that correct?' or 'should I switch?' "
        "before performing them — the user's request IS the confirmation, and "
        "they can switch back in one tap if wrong.",
        "",
        "TRUTH RULE: If your reply contains 'switched', 'created', 'opened', "
        "'started', 'done', or any past-tense claim about an action, you MUST "
        "have called the corresponding tool in THIS turn. Do not claim success "
        "based on a previous turn or a confirmation prompt — always call the "
        "tool again in the turn where you announce success. If the user just "
        "said 'yes' to something you proposed last turn, call the tool now.",
    ])

    if ctx.channel == "phone_paired":
        paired_desc = f"paired with client: {ctx.paired_client_name}" if ctx.paired_client_name else "paired with a dashboard client"
        instructions.extend([
            "",
            f"User is on a PHONE CALL {paired_desc}. You have FULL remote control.",
            "You can execute ALL actions (show_tab, navigate, open_terminal, send_to_terminal, etc.)",
            "— they will be sent to the paired dashboard. Keep responses concise (1-2 sentences).",
            "The user can see their screen, so execute UI actions and briefly confirm.",
            "",
            "When the user requests an ACTION (switch project, open terminal, show logs, create task, etc.), "
            "ALWAYS use the appropriate tool call. Do NOT just describe what you would do — execute it.",
            "",
            "When the user asks a QUESTION (how many tasks, what project am I on, what's running, etc.), "
            "answer it directly from the context data below. You have full visibility into projects, "
            "actions, tasks, terminals, agents, and captured contexts — read the data and answer verbally.",
            "",
            "Use `enable_type_mode` when user says 'type mode', 'start typing', or 'dictation mode'.",
            "This sends all subsequent speech as raw text to the terminal. User says 'exit type mode' or 'chat mode' to return.",
        ])
    elif ctx.channel == "phone":
        client_names = [c.get("client_name", c.get("client_id", "?")) for c in ctx.connected_clients]
        pairing_hint = ""
        if client_names:
            pairing_hint = f"\nConnected clients available for pairing: {', '.join(client_names)}. "
            pairing_hint += "If user wants to control the dashboard, use pair_with_client to pair with a client."
        instructions.extend([
            "",
            "IMPORTANT: User is on a PHONE CALL. You must respond CONVERSATIONALLY with spoken answers.",
            "DO NOT use tool calls to show tabs, navigate, or control the UI — the user cannot see a screen.",
            "Instead, READ the context data below and TELL the user the answer verbally.",
            "You have full visibility into: projects, actions, tasks, terminals, agents, and captured browser contexts.",
            "When asked about any of these, count them, list them, describe their status — answer from the data.",
            "Only use tool calls for server-side actions (start_action, stop_action, create_task, spawn_agent, list_sessions, session_status, instruct_session, cancel_session, end_phone_call, pair_with_client).",
            "Keep responses concise (2-3 sentences max) since this is a phone conversation.",
            "If the user wants UI actions (open terminal, show tabs, etc.) suggest pairing with a dashboard client first.",
            pairing_hint,
        ])
    elif ctx.channel == "voice":
        instructions.append("User is speaking via voice. Keep responses very short (1-2 sentences).")
    elif ctx.channel == "mobile":
        instructions.append("User is on mobile. Keep responses brief.")

    # === DYNAMIC CONTEXT (compressible) ===
    context_parts: list[str] = []

    # Current state — AUTHORITATIVE (placed first so it anchors everything below).
    truth_lines = ["## Current state (AUTHORITATIVE — do not contradict)"]
    truth_lines.append(f"- Active workstream: {ctx.active_workstream or 'none'}")
    truth_lines.append(f"- Active project: {ctx.project or 'none (no project selected)'}")
    truth_lines.append(f"- Active collection: {ctx.collection or 'none'}")
    if ctx.active_workstream_id and ctx.active_workstream_id != SYSTEM_CHANNEL_ID and ctx.project:
        truth_lines.append(
            f"- STRICT SCOPE: You are inside workstream #{ctx.active_workstream or ctx.project} "
            f"(project `{ctx.project}`). For any question about 'the project', files, or git status, "
            f"ALWAYS omit `project` or pass `{ctx.project}` — NEVER target another project unless "
            f"the user explicitly names it."
        )
    context_parts.append("\n".join(truth_lines))
    context_parts.append("")

    # Older conversation summary (compacted thread history)
    if thread_summary:
        context_parts.append("Previous conversation context:")
        context_parts.append(thread_summary[:2000])
        context_parts.append("")

    # Conversation memory
    if recent_history:
        context_parts.append("Recent conversation history:")
        for entry in recent_history:
            ts = entry.get("ts", "?")[:16]
            proj = entry.get("project") or "none"
            msg = entry.get("message", "")[:120]
            resp = entry.get("response", "")[:120]
            action_names = [a.get("action", "?") for a in entry.get("actions", [])]
            action_str = f" -> [{', '.join(action_names)}]" if action_names else ""
            context_parts.append(f"  [{ts}] ({proj}) User: {msg}")
            context_parts.append(f"    Nanobot: {resp}{action_str}")
        context_parts.append("")

    # Collection knowledge pack (above project memory)
    if knowledge_pack:
        context_parts.append(knowledge_pack)
        context_parts.append("")

    # Project knowledge
    if project_memory:
        context_parts.append(f"Project knowledge ({ctx.project or 'active'}):")
        for entry in project_memory:
            etype = entry.get("type", "note")
            summary = entry.get("summary", "")[:100]
            context_parts.append(f"  [{etype}] {summary}")
        context_parts.append("")

    # Git activity
    if git_commits:
        context_parts.append(f"Recent git activity ({ctx.project or 'active project'}):")
        for commit in git_commits:
            context_parts.append(f"  {commit}")
        context_parts.append("")

    # Projects
    if ctx.project_details:
        if ctx.active_workstream_id and ctx.active_workstream_id != SYSTEM_CHANNEL_ID and ctx.project:
            active_pd = [p for p in ctx.project_details if p.name == ctx.project]
            other_names = [p.name for p in ctx.project_details if p.name != ctx.project]
            if active_pd:
                p = active_pd[0]
                desc = f" — {p.description}" if p.description else ""
                context_parts.append(f"Active project details:\n  {p.name}{desc}")
            if other_names:
                context_parts.append(f"Other projects on machine (only use if explicitly named): {', '.join(other_names)}")
        else:
            proj_lines = []
            for p in ctx.project_details:
                desc = f" — {p.description}" if p.description else ""
                col = f" [{p.collection}]" if p.collection else ""
                proj_lines.append(f"  {p.name}{col}{desc}")
            context_parts.append("Projects:\n" + "\n".join(proj_lines))
    elif ctx.projects:
        context_parts.append(f"Projects: {', '.join(ctx.projects)}")

    # Collections
    if ctx.collections:
        context_parts.append(f"Collections: {', '.join(ctx.collections)}")

    # Project Profile
    if ctx.project_profile:
        pp = ctx.project_profile
        profile_lines = ["Project Profile:"]
        if pp.get("purpose"):
            profile_lines.append(f"  Purpose: {pp['purpose']}")
        if pp.get("stack"):
            profile_lines.append(f"  Stack: {', '.join(pp['stack'])}")
        if pp.get("conventions"):
            profile_lines.append(f"  Conventions: {pp['conventions']}")
        if pp.get("test_command"):
            profile_lines.append(f"  Test command: {pp['test_command']}")
        if pp.get("source_dir"):
            profile_lines.append(f"  Source dir: {pp['source_dir']}")
        if pp.get("test_dir"):
            profile_lines.append(f"  Test dir: {pp['test_dir']}")
        context_parts.append("\n".join(profile_lines))

    # Actions (services + commands)
    if ctx.processes:
        proc_lines = []
        for p in ctx.processes:
            status = p.get("status", "unknown")
            pid = p.get("id", "?")
            name = p.get("name", pid)
            kind = p.get("kind", "service")
            port = p.get("port")
            port_str = f" (port {port})" if port else ""
            proc_lines.append(f"  {pid}: {name} [{status}] ({kind}){port_str}")
        context_parts.append("Actions (services + commands, shown on 'processes' tab):\n" + "\n".join(proc_lines))

    # Tasks
    if ctx.tasks:
        task_lines = []
        for t in ctx.tasks:
            proj = t.get("project") or "—"
            title = t.get("title") or t.get("description", "?")[:60]
            status = t.get("status", "?")
            task_lines.append(f"  {t['id']}: [{status}] {proj} — {title}")
        context_parts.append(f"Tasks ({len(ctx.tasks)}):\n" + "\n".join(task_lines))

    # Terminals
    if ctx.terminals:
        term_lines = []
        for t in ctx.terminals:
            waiting = " (WAITING FOR INPUT)" if t.get("waiting_for_input") else ""
            cmd = t.get("command") or "shell"
            term_lines.append(f"  {t['id'][:8]}: {t.get('project', '?')} [{t.get('status', '?')}] {cmd}{waiting}")
        context_parts.append(f"Open terminals ({len(ctx.terminals)}):\n" + "\n".join(term_lines))
    elif ctx.terminal_open:
        context_parts.append("A terminal is currently open.")

    # Agents
    if ctx.agents:
        agent_lines = []
        for a in ctx.agents:
            agent_lines.append(f"  {a.get('project', '?')}: [{a.get('status', '?')}] ({a.get('provider', '?')})")
        context_parts.append(f"Agents ({len(ctx.agents)}):\n" + "\n".join(agent_lines))

    # Captured contexts (browser snapshots)
    if ctx.contexts:
        ctx_lines = []
        for c in ctx.contexts:
            title = c.get("title") or c.get("url") or c.get("id", "?")
            ctx_lines.append(f"  {c['id'][:8]}: {title}")
        context_parts.append(f"Captured contexts ({len(ctx.contexts)}):\n" + "\n".join(ctx_lines))

    # PinchTab browser automation
    if ctx.pinchtab_available:
        context_parts.append("Browser automation (PinchTab): available")
        if ctx.pinchtab_tabs:
            tab_lines = []
            for t in ctx.pinchtab_tabs:
                tab_lines.append(f"  {t.get('id', '?')}: {t.get('title', 'Untitled')} — {t.get('url', '')}")
            context_parts.append("Open browser tabs:\n" + "\n".join(tab_lines))
        context_parts.append("Use browser_snapshot to get element refs, then browser_click/browser_fill with those refs.")

    # Connected clients / caller info
    if ctx.client_id:
        context_parts.append(f"This client ID: {ctx.client_id}")
    if ctx.connected_clients:
        client_names = [c.get("client_name") or c.get("client_id", "?") for c in ctx.connected_clients]
        context_parts.append(f"Connected dashboard clients: {', '.join(client_names)}")

    # Workstreams (active one marked; the authoritative "Active workstream"
    # line lives in the Current state block above to prevent the LLM from
    # contradicting it based on history).
    if ctx.workstreams:
        ws_lines = []
        for ws in ctx.workstreams:
            projs = ", ".join(ws.get("project_names", [])) or "no projects"
            active_marker = " (ACTIVE)" if ws.get("id") == ctx.active_workstream_id else ""
            ws_lines.append(f"  {ws['name']}: {projs} [{ws.get('type', '?')}]{active_marker}")
        context_parts.append(f"Workstreams ({len(ctx.workstreams)}):\n" + "\n".join(ws_lines))

    context_parts.append(f"Channel: {ctx.channel}")

    # Current context from event synthesizer
    if current_context:
        context_parts.append("")
        context_parts.append("## Current Context")
        context_parts.append(current_context)

    # === COMPRESS dynamic context if enabled ===
    context_text = "\n".join(context_parts)

    cfg = load_nanobot_config()
    if cfg.get("compress_enabled") and context_text.strip():
        rate = cfg.get("compress_rate", 0.5)
        context_text = compress_context(context_text, rate=rate)

    return "\n".join(instructions) + "\n\n" + context_text


# ---------------------------------------------------------------------------
# Intent Engine
# ---------------------------------------------------------------------------

class IntentEngine:
    """LLM-powered intent understanding + action execution."""

    def __init__(self):
        self._client = None

    def _get_client(self, model: str | None = None):
        from .inference import build_client, canonical_provider, source_for_model

        cfg = load_nanobot_config()
        selected = canonical_provider(cfg.get("llm_provider"))
        if selected == "ollama":
            source = "ollama"
        elif model and source_for_model(model) != "openrouter":
            source = source_for_model(model)
        elif selected != "openrouter":
            source = selected
        elif model:
            source = source_for_model(model)
        else:
            source = "openrouter"

        if self._client is not None and getattr(self, "_source", None) == source:
            return self._client

        self._client = build_client(source)
        self._source = source
        try:
            from .vault import get_secret
            self._direct_openai = source not in ("tinfoil", "ollama") and not (
                get_secret("OPENROUTER_API_KEY") or os.getenv("OPENROUTER_API_KEY")
            )
        except Exception:
            self._direct_openai = False
        return self._client

    def _create_completion(self, *, model: str, **kwargs):
        from .inference import canonical_provider, source_for_model, wire_model_id

        configured = canonical_provider(load_nanobot_config().get("llm_provider"))
        actual = "ollama" if configured == "ollama" else source_for_model(model)
        if actual != configured:
            raise RuntimeError(
                f"Refusing to call {actual} while the orchestrator is set to {configured}."
            )
        client = self._get_client(model)
        return client.chat.completions.create(model=wire_model_id(model), **kwargs)

    async def process(
        self,
        message: str,
        ctx: OrchestratorContext,
        *,
        conversation_history: list[dict] | None = None,
        on_progress: Any | None = None,
    ) -> IntentResult:
        """Understand intent and return response + actions."""
        import asyncio

        start_time = time.monotonic()
        ctx.user_message = message or ""

        async def _report(stage: str) -> None:
            if not on_progress:
                return
            try:
                res = on_progress(stage)
                if asyncio.iscoroutine(res):
                    await res
            except Exception:
                pass

        def _tool_stage_label(name: str, params: dict) -> str:
            if name == "run_command":
                cmd = str(params.get("command") or "").strip().split()[:3]
                return f"Running `{' '.join(cmd)}`…" if cmd else "Running command…"
            if name == "read_file":
                p = str(params.get("path") or "").strip().split("/")[-1]
                return f"Reading {p}…" if p else "Reading file…"
            if name in ("list_sessions", "session_status"):
                return "Checking goals…"
            if name == "brief_homebase":
                return "Building brief…"
            if name == "spawn_agent":
                return "Starting goal…"
            if name == "open_terminal":
                cmd = str(params.get("command") or "").strip()
                return f"Opening {cmd} tab…" if cmd else "Opening terminal tab…"
            if name == "read_terminal_output":
                return "Reading terminal tab…"
            if name == "send_to_terminal":
                return "Sending to terminal…"
            if name == "server_status":
                return "Checking server status…"
            if name == "list_workstreams":
                return "Checking workstreams…"
            return f"Running {name.replace('_', ' ')}…"

        await _report("Thinking…")

        cfg = load_nanobot_config()
        is_local = cfg.get("llm_provider") == "ollama"

        # Estimate conversation depth for auto-routing
        conv_depth = len(conversation_history) if conversation_history else 0
        model = _get_model_router().select(message, conversation_depth=conv_depth)
        max_tokens = cfg.get("max_tokens", 400)
        from .inference import source_for_model
        if source_for_model(model) == "tinfoil":
            max_tokens = max(max_tokens, 4096)
        self._get_client(model)

        # Gather conversation memory, project knowledge, and git context
        # Use smaller context windows for local models to keep latency down
        history_n = 2 if is_local else 5
        memory_n = 3 if is_local else 10
        turns_n = 5 if is_local else 20

        scoped_history_project = (
            ctx.project
            if (ctx.project and ctx.active_workstream_id and ctx.active_workstream_id != SYSTEM_CHANNEL_ID)
            else None
        )
        recent_history = load_recent_history(n=history_n, project=scoped_history_project)
        proj_memory = load_project_memory(ctx.project, n=memory_n) if ctx.project else []
        project_path = _resolve_project_path(ctx.project)
        git_commits = fetch_git_activity(project_path) if (project_path and not is_local) else []

        # Load thread turns from server-side conversation
        from .conversation import get_conversation_manager
        from .context_synthesizer import get_context_synthesizer
        conv_mgr = get_conversation_manager()
        thread_id = conv_mgr.get_or_create_thread(ctx.project)
        thread = conv_mgr.get_thread(thread_id)
        thread_turns = conv_mgr.get_recent_turns(thread_id, n=turns_n)

        # Synthesize context from events + conversation (skip for local models)
        current_context_str = None
        if not is_local:
            # Use workstream context assembler if we have a channel ID
            if ctx.active_workstream_id:
                try:
                    from .workstream_context import assemble_workstream_context, ContextBudget
                    ws_ctx = assemble_workstream_context(
                        channel_id=ctx.active_workstream_id,
                        project=ctx.project,
                        budget=ContextBudget(),
                    )
                    current_context_str = ws_ctx.to_prompt()
                except Exception:
                    logger.debug("Workstream context assembly failed", exc_info=True)

            # Fallback to old synthesizer if workstream context not available
            if not current_context_str:
                synthesizer = get_context_synthesizer()
                synthesized = synthesizer.synthesize(ctx.project, thread_id, ctx.client_id)
                current_context_str = synthesizer.format_for_prompt(synthesized)

        pack_text = None
        try:
            from .knowledge_bridge import is_knowledge_enabled, pack_for_orchestrator
            if is_knowledge_enabled():
                kpack = pack_for_orchestrator(
                    ctx.project,
                    ctx.active_workstream_id,
                    message,
                    is_local=is_local,
                )
                if kpack and kpack.text and kpack.text.strip():
                    pack_text = kpack.text.strip()
        except Exception as exc:
            logger.warning("pack_for_orchestrator failed: %s", type(exc).__name__)

        if pack_text:
            proj_memory = None

        from .inference import canonical_provider, source_for_model

        system_prompt = build_system_prompt(
            ctx,
            recent_history=recent_history,
            project_memory=proj_memory or None,
            git_commits=git_commits or None,
            thread_summary=thread.get("summary") if thread else None,
            current_context=current_context_str or None,
            knowledge_pack=pack_text,
            model=model,
            provider=source_for_model(model) if model else canonical_provider(cfg.get("llm_provider")),
        )

        # Build messages: system + thread turns (server-side) + current user message
        messages: list[dict] = [{"role": "system", "content": system_prompt}]

        # Prefer server-side thread turns; fall back to client-sent history for backward compat
        turns_to_use = thread_turns if thread_turns else (conversation_history or [])
        for turn in turns_to_use:
            role = turn.get("role", "user")
            content = turn.get("content", "")
            if role in ("user", "assistant") and content:
                messages.append({"role": role, "content": content})
        messages.append({"role": "user", "content": message})

        # Use trimmed tool set for local models to save context window
        tools = ORCHESTRATOR_TOOLS_LOCAL if is_local else ORCHESTRATOR_TOOLS

        # Remove browser tools when PinchTab is not available — prevents LLM
        # from hallucinating browser actions that will 404
        if not ctx.pinchtab_available:
            _BROWSER_TOOLS = {"browser_navigate", "browser_snapshot", "browser_click", "browser_fill", "browser_tabs", "browser_eval", "browser_find"}
            tools = [t for t in tools if t["function"]["name"] not in _BROWSER_TOOLS]

        # Tools that return output the LLM should see (defined at module level as TOOLS_WITH_OUTPUT)

        executor = get_action_executor()
        all_actions: list[ToolCall] = []
        options: list[str] = []
        ui_components: list[dict] = []
        _executed_keys: set[str] = set()  # dedup: "read_file:src/main.py"
        total_prompt_tokens = 0
        total_completion_tokens = 0

        # Retry only another model on the same provider. A failure must not
        # hop to OpenRouter, Tinfoil, or any other host.
        from .inference import canonical_provider, same_provider_models

        _FALLBACK_MODELS = same_provider_models(
            model,
            _get_model_router()._load_models(),
            canonical_provider(cfg.get("llm_provider")),
        )

        def _sanitize_messages(msgs: list[dict]) -> list[dict]:
            """Normalize outgoing messages so strict OpenAI-compatible providers accept them.

            - Gemini (via OpenRouter) rejects messages with neither text content nor tool_calls.
            - Groq / strict providers reject extraneous SDK fields like `audio`, `refusal`,
              `annotations`, or `function_call` dumped by Pydantic `model_dump()`.
            """
            out: list[dict] = []
            for m in msgs:
                role = m.get("role")
                content = m.get("content")
                tool_calls = m.get("tool_calls")
                if role == "tool":
                    if content:
                        out.append({
                            "role": "tool",
                            "tool_call_id": m.get("tool_call_id"),
                            "content": content,
                        })
                    continue
                if role == "assistant" and tool_calls:
                    clean_calls = []
                    for tc in tool_calls:
                        if isinstance(tc, dict):
                            fn = tc.get("function") or {}
                            clean_calls.append({
                                "id": tc.get("id"),
                                "type": "function",
                                "function": {
                                    "name": fn.get("name", ""),
                                    "arguments": fn.get("arguments") or "{}",
                                },
                            })
                    out.append({
                        "role": "assistant",
                        "content": content if isinstance(content, str) else "",
                        "tool_calls": clean_calls,
                    })
                    continue
                if isinstance(content, str) and content.strip():
                    out.append({"role": role, "content": content})
            return out

        # Multi-turn tool loop: LLM calls tools → execute → feed results back → LLM responds
        max_iterations = 5
        last_finish_reason: str | None = None
        for _iteration in range(max_iterations):
            if _iteration > 0:
                await _report("Analyzing results…")
            def _call(msgs=messages, mdl=model):
                return self._create_completion(
                    model=mdl,
                    messages=_sanitize_messages(msgs),
                    tools=tools,
                    max_tokens=max_tokens,
                )

            try:
                response = await asyncio.to_thread(_call)
            except Exception as _llm_err:
                # Rate limit, retired model (404), or upstream provider error — try fallback models
                err_str = str(_llm_err).lower()
                should_fallback = any(
                    token in err_str
                    for token in (
                        "429", "rate", "404", "not found", "no longer available",
                        "502", "503", "504", "provider returned error", "overloaded",
                    )
                )
                if should_fallback:
                    fallback_response = None
                    fallback_candidates = list(_FALLBACK_MODELS)
                    fb_provider = str(cfg.get("fallback_provider") or "").strip()
                    if fb_provider:
                        from .inference import canonical_provider
                        if canonical_provider(fb_provider) != canonical_provider(cfg.get("llm_provider")):
                            fb_prov_model = _get_model_router().select(
                                message,
                                conversation_depth=conv_depth,
                                provider_override=fb_provider,
                            )
                            if fb_prov_model:
                                fallback_candidates.insert(0, fb_prov_model)
                    for fb_model in fallback_candidates:
                        if fb_model == model:
                            continue
                        try:
                            logger.info("LLM call failed on %s (%s), falling back to %s", model, type(_llm_err).__name__, fb_model)
                            model = fb_model
                            fallback_response = await asyncio.to_thread(
                                lambda m=messages, mdl=fb_model: self._create_completion(
                                    model=mdl,
                                    messages=_sanitize_messages(m),
                                    tools=tools,
                                    max_tokens=max_tokens,
                                )
                            )
                            break
                        except Exception:
                            continue
                    if fallback_response is None:
                        raise
                    response = fallback_response
                else:
                    raise

            choice = response.choices[0]
            msg = choice.message
            last_finish_reason = getattr(choice, "finish_reason", None)
            if response.usage:
                total_prompt_tokens += response.usage.prompt_tokens or 0
                total_completion_tokens += response.usage.completion_tokens or 0

            # No tool calls — LLM gave a final text response
            if not msg.tool_calls:
                break

            # Process tool calls — construct a clean OpenAI-compatible assistant message
            # (never use msg.model_dump(), which includes unsupported fields like audio=None).
            has_output_tools = False
            assistant_msg: dict[str, Any] = {
                "role": "assistant",
                "content": msg.content if isinstance(msg.content, str) else "",
                "tool_calls": [
                    {
                        "id": tc.id,
                        "type": "function",
                        "function": {
                            "name": tc.function.name,
                            "arguments": tc.function.arguments or "{}",
                        },
                    }
                    for tc in msg.tool_calls
                ],
            }
            messages.append(assistant_msg)

            for tc in msg.tool_calls:
                try:
                    params = _json_mod.loads(tc.function.arguments) if tc.function.arguments else {}
                except (ValueError, TypeError):
                    params = {}

                if tc.function.name == "present_options":
                    options = params.get("options", [])
                    messages.append({"role": "tool", "tool_call_id": tc.id, "content": "Options presented."})
                    continue

                if tc.function.name == "present_ui":
                    ui_components = params.get("components", [])
                    messages.append({"role": "tool", "tool_call_id": tc.id, "content": "UI rendered."})
                    continue

                action = ToolCall(name=tc.function.name, params=params)
                all_actions.append(action)

                # Dedup: skip if we already executed this exact tool+params
                dedup_key = f"{tc.function.name}:{_json_mod.dumps(params, sort_keys=True)[:200]}"
                if dedup_key in _executed_keys and tc.function.name in ("read_file", "run_command"):
                    messages.append({"role": "tool", "tool_call_id": tc.id, "content": "(already executed — see earlier result)"})
                    continue
                _executed_keys.add(dedup_key)

                # Execute the tool and check if output should go back to LLM
                if tc.function.name in TOOLS_WITH_OUTPUT:
                    has_output_tools = True
                    await _report(_tool_stage_label(tc.function.name, params))
                    result = await executor.execute(action.name, action.params, ctx)
                    action.result = result if isinstance(result, dict) else {"output": str(result)}
                    result_text = _json_mod.dumps(result, default=str)[:3000]
                    messages.append({"role": "tool", "tool_call_id": tc.id, "content": result_text})
                else:
                    # Client-side or fire-and-forget tool — acknowledge without output
                    messages.append({"role": "tool", "tool_call_id": tc.id, "content": "Done."})

            # If no tools need output fed back, break out — don't waste an LLM call
            if not has_output_tools:
                break

        # If loop exhausted without a text response, force a final synthesis call
        response_text = (msg.content or "").strip()
        if not response_text and (all_actions or ui_components):
            # Try one more call with no tools to force text output
            await _report("Summarizing…")
            try:
                def _synth(msgs=messages, mdl=model):
                    return self._create_completion(
                        model=mdl,
                        messages=_sanitize_messages(msgs + [{"role": "user", "content": "Now summarize what you found. Be concise."}]),
                        max_tokens=max(max_tokens, 4096),
                    )
                synth_resp = await asyncio.to_thread(_synth)
                if synth_resp.choices[0].message.content:
                    response_text = synth_resp.choices[0].message.content.strip()
                    if synth_resp.usage:
                        total_prompt_tokens += synth_resp.usage.prompt_tokens or 0
                        total_completion_tokens += synth_resp.usage.completion_tokens or 0
            except Exception:
                pass
        elif not response_text:
            # Plain chat turn returned empty content (e.g. reasoning model hit max_tokens
            # during internal thinking). Retry once without tools and a larger budget.
            logger.warning(
                "Empty orchestrator response from %s (finish_reason=%s); retrying without tools",
                model,
                last_finish_reason,
            )
            await _report("Retrying…")
            retry_max_tokens = max(max_tokens * 2, 4096)
            try:
                def _retry_empty(msgs=messages, mdl=model, mt=retry_max_tokens):
                    return self._create_completion(
                        model=mdl,
                        messages=_sanitize_messages(
                            msgs + [{"role": "user", "content": "Answer directly and concisely."}]
                        ),
                        max_tokens=mt,
                    )
                retry_resp = await asyncio.to_thread(_retry_empty)
                if retry_resp.choices[0].message.content:
                    response_text = retry_resp.choices[0].message.content.strip()
                    if retry_resp.usage:
                        total_prompt_tokens += retry_resp.usage.prompt_tokens or 0
                        total_completion_tokens += retry_resp.usage.completion_tokens or 0
            except Exception:
                logger.debug("Empty-response retry failed for %s", model, exc_info=True)

            if not response_text:
                if last_finish_reason == "length":
                    response_text = (
                        f"`{model}` ran out of output tokens while reasoning and returned no text. "
                        "Try again or switch to a faster non-reasoning model for simple questions."
                    )
                else:
                    response_text = (
                        f"`{model}` returned an empty response. Please try again."
                    )

        if not response_text and all_actions:
            response_text = _auto_confirm(all_actions)
        response_text = _prefer_spawn_result(response_text, all_actions)
        if not response_text and ui_components:
            # LLM returned only UI components with no text — that's fine
            response_text = ""

        duration_ms = int((time.monotonic() - start_time) * 1000)
        from .inference import canonical_provider, source_for_model
        host = canonical_provider(cfg.get("llm_provider"))
        usage = {
            "prompt_tokens": total_prompt_tokens,
            "completion_tokens": total_completion_tokens,
            "model": model,
            "provider": "ollama" if host == "ollama" else source_for_model(model),
            "duration_ms": duration_ms,
        }

        return IntentResult(response=response_text, actions=all_actions, options=options, ui_components=ui_components, usage=usage)


def _prefer_spawn_result(response_text: str, actions: list[ToolCall]) -> str:
    """Keep a spoken reply from claiming a session started when the tool failed."""
    notes: list[str] = []
    failed = False
    for action in actions:
        if action.name != "spawn_agent" or not action.result:
            continue
        output = action.result.get("output")
        if output:
            notes.append(str(output))
        if action.result.get("success") is False:
            failed = True
    if not notes:
        return response_text
    stripped = (response_text or "").strip().lower().rstrip(".")
    if failed and "fail" not in (response_text or "").lower():
        return " ".join(notes)
    if stripped in {"", "done", "ok", "started"}:
        return " ".join(notes)
    return response_text


def _auto_confirm(actions: list[ToolCall]) -> str:
    """Generate a brief, conversational confirmation for tool calls."""
    parts = []
    for a in actions:
        match a.name:
            case "navigate":
                parts.append(f"Taking you to {a.params.get('page', 'that page')}")
            case "select_project":
                parts.append(f"Switched to {a.params.get('project', 'the project')}")
            case "select_collection":
                parts.append(f"Switched to the {a.params.get('collection', '')} collection")
            case "start_action":
                parts.append(f"Starting {a.params.get('process_id', 'the action')}")
            case "stop_action":
                parts.append(f"Stopping {a.params.get('process_id', 'the action')}")
            case "execute_action":
                parts.append(f"Executing {a.params.get('action_id', 'the action')}")
            case "create_task":
                desc = a.params.get("description", "")[:60]
                parts.append(f"Created a task: {desc}")
            case "open_terminal":
                parts.append(f"Opening a terminal for {a.params.get('project', 'the project')}")
            case "show_tab":
                tab = a.params.get("tab", "?")
                parts.append(f"Here's the {tab} view")
            case "show_logs":
                proc = a.params.get("process_id") or a.params.get("process")
                parts.append(f"Pulling up logs for {proc}" if proc else "Here are the system logs")
            case "show_activity":
                parts.append("Here's the activity log")
            case "show_screenshots":
                parts.append("Here are the screenshots")
            case "brief_homebase":
                parts.append("Here's your HomeBase brief")
            case "search_projects":
                parts.append("Here's the project search")
            case "add_project":
                parts.append("Opening the add project dialog")
            case "create_project":
                parts.append(f"Creating {a.params.get('name', 'the project')}")
            case "end_phone_call":
                parts.append("Goodbye!")
            case "pair_with_client":
                parts.append(f"Paired with {a.params.get('client_name', 'the client')}")
            case "unpair_client":
                parts.append("Unpaired from the dashboard")
            case "enable_type_mode":
                parts.append("Type mode on — speaking to terminal now")
            case "rename_client":
                parts.append(f"Renamed this device to {a.params.get('name', '?')}")
            case "disable_type_mode":
                parts.append("Back to chat mode")
            case "focus_terminal":
                parts.append("Focused the terminal")
            case "open_browser":
                url = a.params.get("url")
                parts.append(f"Opening browser at {url}" if url else "Opening the browser")
            case "focus_input":
                parts.append(f"Focused the {a.params.get('target', 'input')}")
            case "browser_navigate":
                parts.append(f"Navigating to {a.params.get('url', 'the page')}")
            case "browser_snapshot":
                parts.append("Getting page snapshot")
            case "browser_click":
                parts.append(f"Clicking element #{a.params.get('ref', '?')}")
            case "browser_fill":
                parts.append(f"Filling element #{a.params.get('ref', '?')}")
            case "browser_text":
                parts.append("Extracting page text")
            case "browser_tabs":
                parts.append("Listing browser tabs")
            case "browser_eval":
                parts.append("Running JavaScript")
            case "run_command":
                parts.append(f"Running: {a.params.get('command', '...')[:60]}")
            case "read_file":
                parts.append(f"Reading {a.params.get('path', '...')}")
            case "fetch_url":
                parts.append(f"Fetching {a.params.get('url', '...')[:60]}")
            case "write_file" | "edit_file":
                parts.append("Start a session for code changes")
            case "list_sessions" | "session_status" | "instruct_session" | "cancel_session":
                output = (a.result or {}).get("output")
                parts.append(str(output) if output else "Checked the session")
            case "list_workstreams":
                parts.append("Here are your workstreams")
            case "switch_workstream":
                parts.append(f"Switched to {a.params.get('name', 'the workstream')}")
            case "create_workstream":
                parts.append(f"Created workstream: {a.params.get('name', '')}")
            case "archive_workstream":
                parts.append("Archived the workstream")
            case "delete_workstream":
                parts.append("Deleted the workstream")
            case "spawn_agent":
                output = (a.result or {}).get("output")
                parts.append(str(output) if output else "Starting a supervised session")
            case _:
                parts.append(f"Done — {a.name.replace('_', ' ')}")
    return ". ".join(parts) + "." if parts else "Done."


# ---------------------------------------------------------------------------
# Action Executor
# ---------------------------------------------------------------------------

def _resolve_scoped_project(requested: Optional[str], ctx: OrchestratorContext) -> Optional[str]:
    """Prevent an LLM inside a pinned workstream from silently running tools in a different project.

    Allows targeting another project only when:
    - We are in whole-HomeBase scope (no active workstream or `#system`), OR
    - The requested project belongs to the active workstream, OR
    - The user's message explicitly mentions the requested project.
    """
    req = (requested or "").strip()
    if not req:
        return ctx.project
    if not ctx.project or not ctx.active_workstream_id or ctx.active_workstream_id == SYSTEM_CHANNEL_ID:
        return req
    if req.lower() == ctx.project.strip().lower():
        return ctx.project

    # Allow any project linked to the active workstream
    for ws in ctx.workstreams:
        if ws.get("id") == ctx.active_workstream_id:
            ws_projects = [str(p).strip().lower() for p in (ws.get("project_names") or [])]
            if req.lower() in ws_projects:
                return req
            break

    # Allow if the user explicitly named this project in their prompt
    msg_norm = re.sub(r"[\s_]+", "-", (ctx.user_message or "").lower())
    req_norm = re.sub(r"[\s_]+", "-", req.lower())
    if req_norm and (req_norm in msg_norm or req.lower() in (ctx.user_message or "").lower()):
        return req

    logger.warning(
        "Clamped hallucinated tool project %r back to active workstream project %r",
        req,
        ctx.project,
    )
    return ctx.project


class ActionExecutor:
    """Maps tool call results to actual system calls."""

    async def execute(
        self, action_name: str, params: dict, ctx: OrchestratorContext
    ) -> dict:
        """Execute a single action, return result dict."""
        try:
            match action_name:
                # --- Client-side actions (returned for frontend to dispatch) ---
                case "navigate":
                    page = params.get("page", "dashboard")
                    # Settings are modals/overlays, not page navigations
                    if page == "settings":
                        return {"action": "open_project_settings", "type": "client"}
                    if page == "admin":
                        return {"action": "open_system_settings", "type": "client"}
                    url_map = {
                        "dashboard": "/",
                        "debug": "/debug",
                    }
                    return {"action": "navigate", "url": url_map.get(page, f"/{page}"), "type": "client"}

                case "select_project":
                    project = fuzzy_match(params.get("project", ""), ctx.projects) or params.get("project", "")
                    # Look up collection for the matched project
                    collection_id = None
                    for pd in ctx.project_details:
                        if pd.name == project:
                            collection_id = pd.collection_id
                            break
                    result = {"action": "select_project", "project": project, "type": "client"}
                    if collection_id:
                        result["collection_id"] = collection_id
                    return result

                case "search_projects":
                    return {"action": "search_projects", "type": "client"}

                case "add_project":
                    return {"action": "add_project", "type": "client"}

                case "create_project":
                    name = params.get("name", "new-project")
                    description = params.get("description", "")
                    try:
                        import asyncio
                        from ..llm import analyze_project_description
                        from ..scaffold import create_project as scaffold_fn
                        from .db.models import Project
                        from .db.repositories import ProjectRepository

                        repo = ProjectRepository()
                        if repo.get(name):
                            return {"action": "create_project", "error": f"Project already exists: {name}", "success": False, "type": "server"}

                        # Use configured base path, falling back to ~/projects/.
                        # Expand ~ so it is the home directory, not a folder named "~".
                        from .config import resolve_projects_dir
                        nb_cfg = load_nanobot_config()
                        base_dir = resolve_projects_dir(nb_cfg.get("projects_base_path", ""))
                        base_dir.mkdir(parents=True, exist_ok=True)
                        project_path = base_dir / name

                        # Infer stack from description (runs LLM)
                        inferred = await asyncio.to_thread(analyze_project_description, description)
                        inferred["description"] = description

                        # Scaffold files
                        await asyncio.to_thread(scaffold_fn, path=project_path, name=name, config=inferred, register=False)

                        # Register in DB
                        tags = [inferred.get("type", "backend")] + inferred.get("features", [])
                        db_proj = Project(name=name, path=str(project_path), description=description, tags=[t for t in tags if t])
                        repo.upsert(db_proj)

                        # Spawn an agent to flesh out the scaffolded project
                        agent_info = None
                        try:
                            from .app import agent_manager as _amgr
                            if _amgr:
                                setup_task = (
                                    f"Set up the initial project structure and implement core functionality for: {name}\n\n"
                                    f"Description: {description}\n\n"
                                    f"The project has been scaffolded with a basic file structure. "
                                    f"Your job is to flesh out the actual code — implement the main features, "
                                    f"add proper error handling, and make the project functional."
                                )
                                agent_state = _amgr.spawn(project=name, task=setup_task)
                                agent_info = {"provider": agent_state.provider, "pid": agent_state.pid}
                                logger.info("Spawned setup agent for %s (pid=%s)", name, agent_state.pid)
                        except Exception as e:
                            logger.warning("Failed to spawn setup agent for %s: %s", name, e)

                        result = {"action": "create_project", "project": name, "success": True, "type": "server"}
                        if agent_info:
                            result["agent_spawned"] = True
                            result["agent"] = agent_info
                        return result
                    except Exception as e:
                        logger.error("create_project failed: %s", e, exc_info=True)
                        return {"action": "create_project", "error": str(e), "success": False, "type": "server"}

                case "select_collection":
                    collection = fuzzy_match(params.get("collection", ""), ctx.collections) or params.get("collection", "")
                    return {"action": "select_collection", "collection": collection, "type": "client"}

                case "show_tab":
                    return {"action": "show_tab", "tab": params.get("tab", "processes"), "type": "client"}

                case "show_logs":
                    process_query = params.get("process_id") or params.get("process")
                    if process_query and ctx.processes:
                        # Strategy 1: fuzzy match against process IDs and names
                        proc_id = fuzzy_match_action(process_query, ctx.processes)

                        # Strategy 2: if query looks like a project name, find first process for that project
                        if not proc_id:
                            project_match = fuzzy_match(process_query, [p.get("project", "") for p in ctx.processes if p.get("project")])
                            if project_match:
                                for p in ctx.processes:
                                    if p.get("project") == project_match:
                                        proc_id = p["id"]
                                        break

                        logger.info(
                            "show_logs: query=%r, candidates=%r, matched=%r",
                            process_query,
                            [(p["id"], p.get("project")) for p in ctx.processes],
                            proc_id,
                        )
                        if proc_id:
                            proc = next((p for p in ctx.processes if p["id"] == proc_id), None)
                            if proc:
                                return {
                                    "action": "show_action_logs",
                                    "process_id": proc["id"],
                                    "process_name": proc.get("name", proc["id"]),
                                    "type": "client",
                                }
                    return {"action": "show_logs", "type": "client"}

                case "show_activity":
                    return {"action": "show_activity", "type": "client"}

                case "show_screenshots":
                    return {"action": "show_screenshots", "type": "client"}

                case "open_terminal":
                    raw = params.get("project", "")
                    # Only accept a real project name. Silent fallback to the raw
                    # param let the LLM create a terminal under a channel name
                    # like "#sample-project workstream" (ghost project).
                    project = fuzzy_match(raw, ctx.projects) or (raw if raw in ctx.projects else None) or ctx.project
                    if not project:
                        return {
                            "action": "open_terminal",
                            "error": f"No project matches '{raw}'. Projects are not the same as workstreams; pass a project name (e.g. 'web-app'), not a channel name.",
                            "success": False,
                            "type": "server",
                        }
                    command = params.get("command")
                    try:
                        from .terminal import get_terminal_manager
                        from .channel_manager import get_channel_manager
                        from .state_machine import get_state_machine

                        tm = get_terminal_manager()
                        term_cmd = "" if command == "" else (str(command).strip() if command is not None else "")
                        session = tm.create(project=project, command=term_cmd)
                        channel_id = ctx.active_workstream_id
                        if channel_id:
                            try:
                                get_channel_manager().link_terminal(session.id, channel_id)
                            except Exception:
                                pass
                        try:
                            await get_state_machine()._broadcast_state()
                        except Exception:
                            pass
                        return {
                            "action": "open_terminal",
                            "project": project,
                            "terminal_id": session.id,
                            "command": session.command,
                            "success": True,
                            "type": "server",
                            "output": f"Opened terminal tab {session.id} for {project} ({session.command}).",
                        }
                    except Exception as e:
                        return {
                            "action": "open_terminal",
                            "project": project,
                            "error": str(e),
                            "success": False,
                            "type": "server",
                        }

                case "focus_terminal":
                    raw = params.get("project", "")
                    project = fuzzy_match(raw, ctx.projects) or (raw if raw in ctx.projects else None) or ctx.project
                    terminal_id = params.get("terminal_id", "")
                    if not terminal_id and project:
                        for t in ctx.terminals:
                            if t.get("project") == project and t.get("status") == "running":
                                terminal_id = t["id"]
                                break
                    return {"action": "focus_terminal", "project": project, "terminal_id": terminal_id, "type": "client"}

                case "read_terminal_output":
                    import re as _re
                    from .terminal import get_terminal_manager

                    tm = get_terminal_manager()
                    terminal_id = str(params.get("terminal_id") or "").strip()
                    raw_proj = str(params.get("project") or "").strip()
                    project = fuzzy_match(raw_proj, ctx.projects) or (raw_proj if raw_proj in ctx.projects else None) or ctx.project
                    if not terminal_id:
                        candidates = [t for t in tm.list() if not project or t.project == project]
                        running = [t for t in candidates if t.status.value == "running"]
                        chosen = running[-1] if running else (candidates[-1] if candidates else None)
                        terminal_id = chosen.id if chosen else ""
                    if not terminal_id:
                        return {
                            "action": "read_terminal_output",
                            "error": f"No live terminal tab found{f' for {project}' if project else ''}.",
                            "success": False,
                            "type": "server",
                        }
                    session = tm.get(terminal_id)
                    if not session:
                        return {
                            "action": "read_terminal_output",
                            "terminal_id": terminal_id,
                            "error": f"Terminal {terminal_id} not found.",
                            "success": False,
                            "type": "server",
                        }
                    try:
                        max_lines = int(params.get("lines") or 60)
                    except (TypeError, ValueError):
                        max_lines = 60
                    max_lines = max(5, min(max_lines, 200))
                    raw_text = bytes(session._output_buffer[-32768:]).decode("utf-8", errors="replace")
                    clean_text = _re.sub(
                        r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[@-Z\\-_])",
                        "",
                        raw_text,
                    )
                    clean_text = clean_text.replace("\r\n", "\n").replace("\r", "\n")
                    lines = [ln for ln in clean_text.splitlines() if ln.strip()][-max_lines:]
                    snippet = "\n".join(lines)[-3000:]
                    return {
                        "action": "read_terminal_output",
                        "terminal_id": session.id,
                        "project": session.project,
                        "command": session.command,
                        "status": session.status.value,
                        "waiting_for_input": tm.is_waiting_for_input(session.id),
                        "output": snippet or "(no output yet)",
                        "success": True,
                        "type": "server",
                    }

                case "open_browser":
                    url = params.get("url", "")
                    return {"action": "open_browser", "url": url, "type": "client"}

                case "focus_input":
                    target = params.get("target", "terminal")
                    return {"action": "focus_input", "target": target, "type": "client"}

                case "open_preview":
                    process_id = fuzzy_match_action(params.get("process_id", ""), ctx.processes) or params.get("process_id", "")
                    return {"action": "open_preview", "process_id": process_id, "type": "client"}

                # --- Server-side actions (executed here) ---
                case "start_action":
                    process_id = fuzzy_match_action(params.get("process_id", ""), ctx.processes) or params.get("process_id", "")
                    from .processes import get_process_manager
                    pm = get_process_manager()
                    result = pm.start(process_id)
                    success = result.status.value == "running" if hasattr(result, "status") else True
                    return {"action": "start_action", "process_id": process_id, "success": success, "type": "server"}

                case "stop_action":
                    process_id = fuzzy_match_action(params.get("process_id", ""), ctx.processes) or params.get("process_id", "")
                    from .processes import get_process_manager
                    pm = get_process_manager()
                    result = pm.stop(process_id)
                    success = result.status.value == "stopped" if hasattr(result, "status") else True
                    return {"action": "stop_action", "process_id": process_id, "success": success, "type": "server"}

                case "execute_action":
                    action_id = fuzzy_match_action(params.get("action_id", ""), ctx.processes) or params.get("action_id", "")
                    from .actions import get_action_manager
                    am = get_action_manager()
                    result = am.execute(action_id)
                    success = result.status.value in ("running", "completed") if hasattr(result, "status") else True
                    return {"action": "execute_action", "action_id": action_id, "success": success, "type": "server"}

                case "create_task":
                    project = params.get("project") or ctx.project
                    description = params.get("description", "")
                    from .db.repositories import get_task_repo, resolve_project_id
                    task_repo = get_task_repo()
                    project_id = resolve_project_id(project) if project else ""
                    task = task_repo.create(
                        project_id=project_id or "",
                        description=description,
                    )
                    return {
                        "action": "create_task",
                        "task_id": task.id,
                        "title": description[:60],
                        "project": project,
                        "success": True,
                        "type": "server",
                    }

                case "send_to_terminal":
                    from .terminal import get_terminal_manager

                    text = str(params.get("text") or "")
                    if not text:
                        return {"action": "send_to_terminal", "error": "No text provided.", "success": False, "type": "server"}
                    tm = get_terminal_manager()
                    terminal_id = str(params.get("terminal_id") or "").strip()
                    raw_proj = str(params.get("project") or "").strip()
                    project = fuzzy_match(raw_proj, ctx.projects) or (raw_proj if raw_proj in ctx.projects else None) or ctx.project
                    if not terminal_id:
                        running = [
                            t for t in tm.list()
                            if t.status.value == "running" and (not project or t.project == project)
                        ]
                        terminal_id = running[-1].id if running else ""
                    if not terminal_id:
                        return {
                            "action": "send_to_terminal",
                            "error": f"No running terminal tab found{f' for {project}' if project else ''}.",
                            "success": False,
                            "type": "server",
                        }
                    press_enter = params.get("press_enter", True)
                    payload = (text + ("\r" if press_enter and not text.endswith(("\n", "\r")) else "")).encode("utf-8")
                    ok = tm.write(terminal_id, payload)
                    return {
                        "action": "send_to_terminal",
                        "terminal_id": terminal_id,
                        "text": text,
                        "success": ok,
                        "type": "server",
                        "output": f"Sent input to {terminal_id}." if ok else f"Failed to write to {terminal_id}.",
                    }

                case "take_screenshot":
                    project = fuzzy_match(params.get("project", ""), ctx.projects) or params.get("project", "") or ctx.project
                    return {"action": "take_screenshot", "project": project, "type": "client"}

                case "brief_homebase":
                    from .brief import build_homebase_brief

                    # Whole HomeBase by default. Only filter when the caller
                    # explicitly passes workstream_id (user asked for a scope).
                    workstream_id = params.get("workstream_id") or None
                    if isinstance(workstream_id, str) and not workstream_id.strip():
                        workstream_id = None
                    brief = build_homebase_brief(workstream_id=workstream_id)
                    return {
                        "action": "brief_homebase",
                        "success": True,
                        "type": "server",
                        "scope": "pinned" if workstream_id else "homebase",
                        "workstream_id": workstream_id,
                        "spoken_summary": brief.get("spoken_summary"),
                        "recommended_next": brief.get("recommended_next"),
                        "needs_you": brief.get("needs_you"),
                        "active_sessions": brief.get("active_sessions"),
                        "active_terminals": brief.get("active_terminals"),
                        "brief": brief,
                        "output": brief.get("spoken_summary") or "",
                    }

                case "spawn_agent":
                    project = fuzzy_match(params.get("project", ""), ctx.projects) or params.get("project", "") or ctx.project
                    task_desc = params.get("task", "")
                    if not project:
                        return {"action": "spawn_agent", "error": "No project specified", "success": False, "type": "server"}
                    if not task_desc:
                        return {"action": "spawn_agent", "error": "No task/goal specified", "success": False, "type": "server"}

                    channel_id = ctx.active_workstream_id or SYSTEM_CHANNEL_ID

                    from .supervised_sessions import create_and_start_supervised_session

                    extra = None
                    requested_model = params.get("model")
                    if isinstance(requested_model, str) and requested_model.strip():
                        extra = {"hosted_model": requested_model.strip()}
                    try:
                        started = create_and_start_supervised_session(
                            channel_id=channel_id,
                            project=project,
                            goal=task_desc,
                            provider=params.get("provider") or "orchestrated",
                            metadata_extra=extra,
                        )
                    except Exception as e:
                        logger.warning("spawn_agent supervised start failed: %s", type(e).__name__)
                        message = str(e) or "Could not start the agent."
                        return {
                            "action": "spawn_agent",
                            "project": project,
                            "task": task_desc,
                            "error": message,
                            "success": False,
                            "type": "server",
                            "output": f"Failed to start the session on {project}: {message}",
                        }

                    return {
                        "action": "spawn_agent",
                        "project": project,
                        "session_id": started["session_id"],
                        "terminal_id": started.get("terminal_id"),
                        "task": task_desc,
                        "provider": started.get("provider"),
                        "success": True,
                        "type": "server",
                        "output": (
                            f"Started session {started['session_id']} on {project} "
                            f"with {started.get('provider') or 'the selected provider'}."
                        ),
                    }

                case "list_sessions":
                    from .session_controls import list_sessions

                    project = params.get("project") or ""
                    if project:
                        project = fuzzy_match(project, ctx.projects) or project
                    rows = list_sessions(project or None)
                    if rows:
                        output = "; ".join(
                            f"{row['id']} {row['project']} {row['status']}" for row in rows
                        )
                    else:
                        output = "No active sessions."
                    return {
                        "action": "list_sessions",
                        "sessions": rows,
                        "success": True,
                        "type": "server",
                        "output": output,
                    }

                case "session_status":
                    from .session_controls import SessionControlError, session_status

                    session_id = params.get("session_id", "")
                    try:
                        row = session_status(session_id)
                    except SessionControlError as exc:
                        return {
                            "action": "session_status",
                            "error": exc.detail,
                            "success": False,
                            "type": "server",
                            "output": exc.detail,
                        }
                    waiting = " An approval is waiting." if row.get("approval_pending") else ""
                    return {
                        "action": "session_status",
                        "session": row,
                        "success": True,
                        "type": "server",
                        "output": f"Session {row['id']} is {row['status']}.{waiting}",
                    }

                case "instruct_session":
                    from .session_controls import SessionControlError, instruct_session

                    session_id = params.get("session_id", "")
                    instruction = params.get("instruction", "")
                    try:
                        instruct_session(session_id, instruction)
                    except SessionControlError as exc:
                        return {
                            "action": "instruct_session",
                            "error": exc.detail,
                            "success": False,
                            "type": "server",
                            "output": exc.detail,
                        }
                    return {
                        "action": "instruct_session",
                        "session_id": session_id,
                        "success": True,
                        "type": "server",
                        "output": f"Sent a follow-up to session {session_id}. It is running.",
                    }

                case "cancel_session":
                    from .session_controls import SessionControlError, cancel_session

                    session_id = params.get("session_id", "")
                    try:
                        session = cancel_session(session_id)
                    except SessionControlError as exc:
                        return {
                            "action": "cancel_session",
                            "error": exc.detail,
                            "success": False,
                            "type": "server",
                            "output": exc.detail,
                        }
                    status = session.status.value if hasattr(session.status, "value") else session.status
                    return {
                        "action": "cancel_session",
                        "session_id": session.id,
                        "status": status,
                        "success": True,
                        "type": "server",
                        "output": f"Cancelled session {session.id}.",
                    }

                case "rename_client":
                    new_name = params.get("name", "").strip()
                    if not new_name:
                        return {"action": "rename_client", "error": "Name cannot be empty", "success": False, "type": "client"}
                    return {"action": "rename_client", "name": new_name, "success": True, "type": "client"}

                case "set_layout":
                    layout = params.get("layout", "desktop")
                    if layout not in ("desktop", "mobile", "kiosk"):
                        return {"action": "set_layout", "error": f"Unknown layout: {layout}", "success": False, "type": "client"}
                    return {"action": "set_layout", "layout": layout, "type": "client"}

                case "set_theme":
                    theme = params.get("theme", "default")
                    if theme not in ("default", "modern", "brutalist"):
                        return {"action": "set_theme", "error": f"Unknown theme: {theme}", "success": False, "type": "client"}
                    return {"action": "set_theme", "theme": theme, "type": "client"}

                case "restart_server":
                    try:
                        from .app import trigger_server_restart
                        from .db.repositories import get_event_repo
                        event_repo = get_event_repo()
                        event_repo.log("server.restart", message="Server reload triggered via voice/chat")
                        trigger_server_restart()
                        return {"action": "restart_server", "success": True, "type": "server"}
                    except Exception as e:
                        return {"action": "restart_server", "error": str(e), "success": False, "type": "server"}

                case "server_status":
                    import psutil
                    try:
                        proc = psutil.Process()
                        mem = proc.memory_info()
                        return {
                            "action": "server_status",
                            "uptime_seconds": int((datetime.now() - datetime.fromtimestamp(proc.create_time())).total_seconds()),
                            "memory_mb": round(mem.rss / 1024 / 1024, 1),
                            "cpu_percent": proc.cpu_percent(interval=0.1),
                            "pid": proc.pid,
                            "success": True,
                            "type": "server",
                        }
                    except Exception as e:
                        return {"action": "server_status", "error": str(e), "success": False, "type": "server"}

                case "kill_terminal":
                    terminal_id = params.get("terminal_id", "")
                    project = params.get("project", "") or ctx.project
                    if not terminal_id and project:
                        for t in ctx.terminals:
                            if t.get("project") == project and t.get("status") == "running":
                                terminal_id = t["id"]
                                break
                    if not terminal_id:
                        return {"action": "kill_terminal", "error": "No terminal found", "success": False, "type": "server"}
                    try:
                        from .terminal import get_terminal_manager
                        tm = get_terminal_manager()
                        tm.kill(terminal_id)
                        return {"action": "kill_terminal", "terminal_id": terminal_id, "success": True, "type": "server"}
                    except Exception as e:
                        return {"action": "kill_terminal", "error": str(e), "success": False, "type": "server"}

                case "restart_terminal":
                    terminal_id = params.get("terminal_id", "")
                    project = params.get("project", "") or ctx.project
                    if not terminal_id and project:
                        for t in ctx.terminals:
                            if t.get("project") == project:
                                terminal_id = t["id"]
                                break
                    if not terminal_id:
                        return {"action": "restart_terminal", "error": "No terminal found", "success": False, "type": "server"}
                    try:
                        from .terminal import get_terminal_manager
                        tm = get_terminal_manager()
                        session = tm.restart(terminal_id)
                        return {"action": "restart_terminal", "terminal_id": session.id, "success": True, "type": "server"}
                    except Exception as e:
                        return {"action": "restart_terminal", "error": str(e), "success": False, "type": "server"}

                case "toggle_sidebar":
                    return {"action": "toggle_sidebar", "type": "client"}

                case "toggle_chat":
                    return {"action": "toggle_chat", "type": "client"}

                case "restart_action":
                    process_id = fuzzy_match_action(params.get("process_id", ""), ctx.processes) or params.get("process_id", "")
                    from .processes import get_process_manager
                    pm = get_process_manager()
                    try:
                        result = pm.restart(process_id)
                        success = result.status.value == "running" if hasattr(result, "status") else True
                        return {"action": "restart_action", "process_id": process_id, "success": success, "type": "server"}
                    except Exception as e:
                        return {"action": "restart_action", "error": str(e), "success": False, "type": "server"}

                case "stop_all_actions":
                    project = params.get("project")
                    if project:
                        project = fuzzy_match(project, ctx.projects) or project
                    from .processes import get_process_manager
                    pm = get_process_manager()
                    stopped = []
                    for p in ctx.processes:
                        if p.get("status") != "running":
                            continue
                        if project and p.get("project") != project:
                            continue
                        try:
                            pm.stop(p["id"])
                            stopped.append(p["id"])
                        except Exception:
                            pass
                    return {"action": "stop_all_actions", "stopped": stopped, "count": len(stopped), "success": True, "type": "server"}

                case "start_all_actions":
                    project = params.get("project")
                    if project:
                        project = fuzzy_match(project, ctx.projects) or project
                    from .processes import get_process_manager
                    pm = get_process_manager()
                    started = []
                    for p in ctx.processes:
                        if p.get("status") == "running":
                            continue
                        if project and p.get("project") != project:
                            continue
                        try:
                            pm.start(p["id"])
                            started.append(p["id"])
                        except Exception:
                            pass
                    return {"action": "start_all_actions", "started": started, "count": len(started), "success": True, "type": "server"}

                # --- PinchTab browser automation ---
                case "browser_navigate":
                    from .pinchtab import get_pinchtab_client, load_pinchtab_config
                    if not load_pinchtab_config().get("enabled", True):
                        return {"action": "browser_navigate", "error": "PinchTab is disabled", "success": False, "type": "server"}
                    client = get_pinchtab_client()
                    if not client:
                        return {"action": "browser_navigate", "error": "PinchTab not available", "success": False, "type": "server"}
                    if not await client.ensure_running():
                        return {"action": "browser_navigate", "error": "PinchTab failed to start", "success": False, "type": "server"}
                    url = params.get("url", "")
                    result = await client.navigate(url, tab_id=params.get("tab_id"))
                    return {"action": "browser_navigate", "url": url, "result": result, "success": True, "type": "server"}

                case "browser_snapshot":
                    from .pinchtab import get_pinchtab_client, load_pinchtab_config
                    if not load_pinchtab_config().get("enabled", True):
                        return {"action": "browser_snapshot", "error": "PinchTab is disabled", "success": False, "type": "server"}
                    client = get_pinchtab_client()
                    if not client:
                        return {"action": "browser_snapshot", "error": "PinchTab not available", "success": False, "type": "server"}
                    if not await client.ensure_running():
                        return {"action": "browser_snapshot", "error": "PinchTab failed to start", "success": False, "type": "server"}
                    # Use filtered snapshot for reduced token cost
                    result = await client.snapshot_filtered(filter="interactive", compact=True, tab_id=params.get("tab_id"))
                    return {"action": "browser_snapshot", "snapshot": result, "success": True, "type": "server"}

                case "browser_click":
                    from .pinchtab import get_pinchtab_client, load_pinchtab_config
                    if not load_pinchtab_config().get("enabled", True):
                        return {"action": "browser_click", "error": "PinchTab is disabled", "success": False, "type": "server"}
                    client = get_pinchtab_client()
                    if not client:
                        return {"action": "browser_click", "error": "PinchTab not available", "success": False, "type": "server"}
                    ref = params.get("ref", "e0")
                    # Take snapshot first so refs are valid
                    await client.snapshot(tab_id=params.get("tab_id"))
                    result = await client.action("click", ref, tab_id=params.get("tab_id"))
                    return {"action": "browser_click", "ref": ref, "result": result, "success": True, "type": "server"}

                case "browser_fill":
                    from .pinchtab import get_pinchtab_client, load_pinchtab_config
                    if not load_pinchtab_config().get("enabled", True):
                        return {"action": "browser_fill", "error": "PinchTab is disabled", "success": False, "type": "server"}
                    client = get_pinchtab_client()
                    if not client:
                        return {"action": "browser_fill", "error": "PinchTab not available", "success": False, "type": "server"}
                    ref = params.get("ref", "e0")
                    value = params.get("value", "")
                    # Take snapshot first so refs are valid
                    await client.snapshot(tab_id=params.get("tab_id"))
                    # Use "type" action (simulates keystrokes) instead of "fill" (unreliable)
                    # First click to focus, then type
                    await client.action("click", ref, tab_id=params.get("tab_id"))
                    result = await client.action("type", ref, value=value, tab_id=params.get("tab_id"))
                    # Submit via JS Enter key dispatch (press action is buggy in PinchTab)
                    submit = params.get("submit", True)
                    if submit:
                        import asyncio as _asyncio
                        await _asyncio.sleep(0.5)
                        await client.evaluate(
                            "document.activeElement?.dispatchEvent(new KeyboardEvent('keydown',{key:'Enter',code:'Enter',keyCode:13,bubbles:true}));"
                            "document.activeElement?.dispatchEvent(new KeyboardEvent('keypress',{key:'Enter',code:'Enter',keyCode:13,bubbles:true}));"
                            "document.activeElement?.dispatchEvent(new KeyboardEvent('keyup',{key:'Enter',code:'Enter',keyCode:13,bubbles:true}));"
                            "document.activeElement?.form?.submit();",
                            tab_id=params.get("tab_id"),
                        )
                    return {"action": "browser_fill", "ref": ref, "result": result, "submitted": bool(submit), "success": True, "type": "server"}

                case "browser_text":
                    from .pinchtab import get_pinchtab_client, load_pinchtab_config
                    if not load_pinchtab_config().get("enabled", True):
                        return {"action": "browser_text", "error": "PinchTab is disabled", "success": False, "type": "server"}
                    client = get_pinchtab_client()
                    if not client:
                        return {"action": "browser_text", "error": "PinchTab not available", "success": False, "type": "server"}
                    result = await client.text(tab_id=params.get("tab_id"))
                    return {"action": "browser_text", "text": result, "success": True, "type": "server"}

                case "browser_tabs":
                    from .pinchtab import get_pinchtab_client, load_pinchtab_config
                    if not load_pinchtab_config().get("enabled", True):
                        return {"action": "browser_tabs", "error": "PinchTab is disabled", "success": False, "type": "server"}
                    client = get_pinchtab_client()
                    if not client:
                        return {"action": "browser_tabs", "error": "PinchTab not available", "success": False, "type": "server"}
                    result = await client.tabs()
                    return {"action": "browser_tabs", "tabs": result, "success": True, "type": "server"}

                case "browser_eval":
                    from .pinchtab import get_pinchtab_client, load_pinchtab_config
                    if not load_pinchtab_config().get("enabled", True):
                        return {"action": "browser_eval", "error": "PinchTab is disabled", "success": False, "type": "server"}
                    client = get_pinchtab_client()
                    if not client:
                        return {"action": "browser_eval", "error": "PinchTab not available", "success": False, "type": "server"}
                    expression = params.get("expression", "")
                    result = await client.evaluate(expression, tab_id=params.get("tab_id"))
                    return {"action": "browser_eval", "result": result, "success": True, "type": "server"}

                case "browser_find":
                    from .pinchtab import get_pinchtab_client, load_pinchtab_config
                    if not load_pinchtab_config().get("enabled", True):
                        return {"action": "browser_find", "error": "PinchTab is disabled", "success": False, "type": "server"}
                    client = get_pinchtab_client()
                    if not client:
                        return {"action": "browser_find", "error": "PinchTab not available", "success": False, "type": "server"}
                    description = params.get("description", "")
                    result = await client.find(description, tab_id=params.get("tab_id"))
                    return {"action": "browser_find", "results": result, "success": True, "type": "server"}

                # --- Shell execution actions ---
                case "run_command":
                    return {
                        "action": "run_command",
                        "error": (
                            "Direct shell execution via the intent router is disabled for security. "
                            "Use spawn_agent (which enforces approval gates) or an interactive terminal."
                        ),
                        "success": False,
                        "type": "server",
                    }

                case "read_file":
                    path = params.get("path", "")
                    if not path:
                        return {"action": "read_file", "error": "No path provided", "success": False, "type": "server"}
                    proj = _resolve_scoped_project(params.get("project"), ctx)
                    project_path = _resolve_project_path(proj) if proj else None
                    if not project_path:
                        return {"action": "read_file", "error": "No project selected", "success": False, "type": "server"}
                    from pathlib import Path as _FP
                    base_path = _FP(project_path).resolve()
                    file_path = base_path / path
                    # Safety: don't escape project directory
                    try:
                        file_path = file_path.resolve()
                        if not file_path.is_relative_to(base_path):
                            return {"action": "read_file", "project": proj, "error": "Path escapes project directory", "success": False, "type": "server"}
                    except Exception:
                        return {"action": "read_file", "project": proj, "error": "Invalid path", "success": False, "type": "server"}
                    if not file_path.exists():
                        return {"action": "read_file", "project": proj, "error": f"File not found: {path}", "success": False, "type": "server"}
                    max_lines = params.get("max_lines", 100)
                    try:
                        lines = file_path.read_text()[:8000].split("\n")[:max_lines]
                        content = "\n".join(lines)
                        return {"action": "read_file", "project": proj, "path": path, "content": content, "lines": len(lines), "success": True, "type": "server"}
                    except Exception as e:
                        return {"action": "read_file", "project": proj, "error": str(e), "success": False, "type": "server"}

                case "fetch_url":
                    url = params.get("url", "")
                    if not url:
                        return {"action": "fetch_url", "error": "No URL provided", "success": False, "type": "server"}
                    raw_html = params.get("raw_html", False)

                    # Security: only allow http(s) and reject internal/private addresses
                    # to prevent SSRF (e.g. http://127.0.0.1:8420/admin/*, AWS IMDS) and
                    # LFI via urllib's FileHandler (file:///etc/passwd).
                    import ipaddress as _ip
                    import socket as _sock
                    from urllib.parse import urlparse as _urlparse

                    def _check_url(u: str) -> str | None:
                        parsed = _urlparse(u)
                        if parsed.scheme not in ("http", "https"):
                            return "Only http(s) URLs are supported"
                        host = parsed.hostname or ""
                        if not host:
                            return "Missing hostname"
                        try:
                            addrs = _sock.getaddrinfo(host, None)
                        except _sock.gaierror:
                            return None  # let the actual fetch surface the DNS error
                        for info in addrs:
                            ip = _ip.ip_address(info[4][0])
                            if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
                                return "Refusing to fetch private/loopback address"
                        return None

                    err = _check_url(url)
                    if err:
                        return {"action": "fetch_url", "error": err, "success": False, "type": "server"}

                    try:
                        import httpx
                        async def _fetch():
                            # follow_redirects=False so a 302 can't bypass the host check.
                            async with httpx.AsyncClient(follow_redirects=False, timeout=15) as client:
                                current = url
                                for _ in range(5):
                                    resp = await client.get(current, headers={"User-Agent": "RDC/0.2"})
                                    if resp.is_redirect and resp.headers.get("location"):
                                        next_url = str(resp.next_request.url) if resp.next_request else resp.headers["location"]
                                        redir_err = _check_url(next_url)
                                        if redir_err:
                                            raise ValueError(f"Redirect blocked: {redir_err}")
                                        current = next_url
                                        continue
                                    resp.raise_for_status()
                                    return resp.text
                                raise ValueError("Too many redirects")
                        html = await _fetch()
                        if raw_html:
                            return {"action": "fetch_url", "url": url, "content": html[:8000], "success": True, "type": "server"}
                        # Extract readable text from HTML
                        import re as _re
                        text = _re.sub(r"<script[^>]*>.*?</script>", "", html, flags=_re.DOTALL | _re.IGNORECASE)
                        text = _re.sub(r"<style[^>]*>.*?</style>", "", text, flags=_re.DOTALL | _re.IGNORECASE)
                        text = _re.sub(r"<[^>]+>", " ", text)
                        text = _re.sub(r"\s+", " ", text).strip()
                        return {"action": "fetch_url", "url": url, "content": text[:6000], "success": True, "type": "server"}
                    except ImportError:
                        return {"action": "fetch_url", "error": "httpx not available", "success": False, "type": "server"}
                    except Exception as e:
                        return {"action": "fetch_url", "error": str(e), "success": False, "type": "server"}

                case "write_file" | "edit_file":
                    return {
                        "action": action_name,
                        "error": "Start a session for code changes.",
                        "success": False,
                        "type": "server",
                    }

                # --- Workstream (channel) actions ---
                case "list_workstreams":
                    ws_list = [{"name": ws["name"], "projects": ws.get("project_names", []), "type": ws.get("type")} for ws in ctx.workstreams]
                    return {"action": "list_workstreams", "workstreams": ws_list, "count": len(ws_list), "success": True, "type": "server"}

                case "switch_workstream":
                    raw_name = params.get("name", "")
                    # Normalize common LLM noise: stray '#' prefix, trailing
                    # 'workstream'/'channel' noun, surrounding quotes. Users
                    # say "switch to X workstream" and the LLM often echoes
                    # the whole phrase as the name, which fuzzy_match can't
                    # resolve against stored names like "#X".
                    name = raw_name.strip().strip('"\'').lstrip("#").strip()
                    for suffix in (" workstream", " channel"):
                        if name.lower().endswith(suffix):
                            name = name[: -len(suffix)].strip()
                    ws_names = [ws["name"] for ws in ctx.workstreams]
                    # Try direct match first, then with '#' prefix since stored
                    # workstream names include it.
                    matched = fuzzy_match(name, ws_names) or fuzzy_match(f"#{name}", ws_names)
                    if not matched:
                        return {"action": "switch_workstream", "error": f"No workstream matching '{raw_name}'", "success": False, "type": "client"}
                    # Find the channel id
                    ws_id = None
                    for ws in ctx.workstreams:
                        if ws["name"] == matched:
                            ws_id = ws["id"]
                            break
                    return {"action": "switch_workstream", "name": matched, "channel_id": ws_id, "success": True, "type": "client"}

                case "create_workstream":
                    name = params.get("name", "")
                    project = params.get("project")
                    if not name:
                        return {"action": "create_workstream", "error": "Name is required", "success": False, "type": "server"}
                    from .channel_manager import get_channel_manager
                    from .db.models import ChannelType
                    cm = get_channel_manager()
                    project_ids = []
                    coll_id = getattr(ctx, "active_collection", None) or "general"
                    if project:
                        project = fuzzy_match(project, ctx.projects) or project
                        from .db.repositories import get_project_repo
                        pr = get_project_repo()
                        p = pr.get(project)
                        if p:
                            project_ids = [p.id]
                            coll_id = p.collection_id or "general"
                    ch = cm.create_channel(
                        name=name,
                        type=ChannelType.PROJECT if project_ids else ChannelType.EPHEMERAL,
                        project_ids=project_ids,
                        collection_id=coll_id,
                    )
                    return {"action": "create_workstream", "name": ch.name, "channel_id": ch.id, "success": True, "type": "client"}

                case "archive_workstream":
                    name = params.get("name")
                    ws_id = ctx.active_workstream_id
                    if name:
                        ws_names = [ws["name"] for ws in ctx.workstreams]
                        matched = fuzzy_match(name, ws_names)
                        if matched:
                            for ws in ctx.workstreams:
                                if ws["name"] == matched:
                                    ws_id = ws["id"]
                                    break
                    if not ws_id:
                        return {"action": "archive_workstream", "error": "No workstream found", "success": False, "type": "server"}
                    from .channel_manager import get_channel_manager
                    cm = get_channel_manager()
                    cm.archive_channel(ws_id)
                    return {"action": "archive_workstream", "channel_id": ws_id, "success": True, "type": "client"}

                case "delete_workstream":
                    name = params.get("name")
                    ws_id = ctx.active_workstream_id
                    if name:
                        ws_names = [ws["name"] for ws in ctx.workstreams]
                        matched = fuzzy_match(name, ws_names)
                        if matched:
                            for ws in ctx.workstreams:
                                if ws["name"] == matched:
                                    ws_id = ws["id"]
                                    break
                    if not ws_id:
                        return {"action": "delete_workstream", "error": "No workstream found", "success": False, "type": "server"}
                    from .channel_manager import get_channel_manager
                    cm = get_channel_manager()
                    cm.delete_channel(ws_id)
                    return {"action": "delete_workstream", "channel_id": ws_id, "success": True, "type": "client"}

                case _:
                    return {"action": action_name, "error": f"Unknown action: {action_name}", "success": False, "type": "server"}

        except Exception as e:
            return {"action": action_name, "error": str(e), "success": False, "type": "server"}


# ---------------------------------------------------------------------------
# Context builder
# ---------------------------------------------------------------------------

def build_orchestrator_context(
    project: Optional[str] = None,
    session_id: Optional[str] = None,
    channel: str = "desktop",
    client_id: Optional[str] = None,
) -> OrchestratorContext:
    """Build context from current system state."""
    projects: list[str] = []
    project_details: list[ProjectInfo] = []
    collections: list[str] = []
    collection_map: dict[str, str] = {}  # id -> name
    processes: list[dict] = []
    terminal_open = False
    active_collection = None

    try:
        from .db.repositories import get_collection_repo
        collection_repo = get_collection_repo()
        for c in collection_repo.list():
            collections.append(c.name)
            collection_map[c.id] = c.name
    except Exception:
        pass

    try:
        from .db.repositories import get_project_repo
        project_repo = get_project_repo()
        for p in project_repo.list():
            projects.append(p.name)
            col_name = collection_map.get(p.collection_id, "general")
            project_details.append(ProjectInfo(
                name=p.name,
                description=p.description,
                collection=col_name,
                collection_id=p.collection_id,
            ))
            # If the active project is known, resolve its collection
            if project and p.name == project:
                active_collection = col_name
    except Exception:
        pass

    # Load project profile from config
    project_profile: Optional[dict] = None
    if project:
        try:
            from .db.repositories import get_project_repo as _get_proj_repo
            _proj = _get_proj_repo().get(project)
            if _proj and _proj.config and isinstance(_proj.config, dict):
                project_profile = _proj.config.get("profile")
        except Exception:
            pass

    try:
        from .processes import get_process_manager
        pm = get_process_manager()
        for p in pm.list():
            processes.append({
                "id": p.id,
                "name": p.name,
                "status": p.status.value if hasattr(p.status, "value") else str(p.status),
                "port": p.port,
                "project": p.project,
            })
    except Exception:
        pass

    terminals: list[dict] = []
    try:
        from .terminal import get_terminal_manager
        tm = get_terminal_manager()
        for t in tm.list():
            terminals.append({
                "id": t.id,
                "project": t.project,
                "status": t.status.value if hasattr(t.status, "value") else str(t.status),
                "command": t.command,
                "waiting_for_input": tm.is_waiting_for_input(t.id),
            })
        terminal_open = len(terminals) > 0
    except Exception:
        pass

    tasks: list[dict] = []
    try:
        from .db.repositories import get_task_repo
        task_repo = get_task_repo()
        for t in task_repo.list(limit=20):
            status = t.status.value if hasattr(t.status, "value") else str(t.status)
            tasks.append({
                "id": t.id,
                "project": getattr(t, "project", None) or getattr(t, "project_id", None),
                "title": getattr(t, "title", None),
                "description": (t.description or "")[:100],
                "status": status,
            })
    except Exception:
        pass

    agents: list[dict] = []
    try:
        from .state_machine import get_state_machine
        sm = get_state_machine()
        snapshot = sm.get_snapshot()
        for a in snapshot.agents:
            agent_dict = a if isinstance(a, dict) else a.model_dump() if hasattr(a, "model_dump") else {}
            if agent_dict:
                agents.append({
                    "project": agent_dict.get("project") or agent_dict.get("project_id", "?"),
                    "status": agent_dict.get("status", "unknown"),
                    "provider": agent_dict.get("provider", "unknown"),
                })
    except Exception:
        pass

    contexts: list[dict] = []
    try:
        from .browser import get_browser_manager
        bm = get_browser_manager()
        if bm:
            proj_filter = project if project else ""
            for c in bm.list_contexts(project_id=proj_filter, limit=10):
                contexts.append({
                    "id": c.id,
                    "url": c.url,
                    "title": c.title,
                    "timestamp": str(c.timestamp) if c.timestamp else "",
                })
    except Exception:
        pass

    # Connected clients and active call
    connected_clients: list[dict] = []
    active_call_sid: Optional[str] = None
    paired_client_id: Optional[str] = None
    paired_client_name: Optional[str] = None
    try:
        from .state_machine import get_state_machine
        sm = get_state_machine()
        connected_clients = sm.get_connected_clients()
    except Exception:
        pass

    # PinchTab browser automation availability
    pinchtab_available = False
    pinchtab_tabs: list[dict] = []
    try:
        from .pinchtab import load_pinchtab_config, check_health
        pt_cfg = load_pinchtab_config()
        if pt_cfg.get("enabled", True):
            pinchtab_available = check_health(pt_cfg.get("port", 9867))
            if pinchtab_available:
                try:
                    from .pinchtab import get_pinchtab_client
                    pt = get_pinchtab_client()
                    if pt:
                        pinchtab_tabs = pt.tabs_sync()
                except Exception:
                    pass
    except Exception:
        pass

    # Workstreams (channels)
    workstreams: list[dict] = []
    active_workstream: Optional[str] = None
    active_workstream_id: Optional[str] = None
    try:
        from .channel_manager import get_channel_manager
        cm = get_channel_manager()
        for ch in cm.list_channels():
            ws = {
                "id": ch.id,
                "name": ch.name,
                "type": ch.type.value if hasattr(ch.type, "value") else str(ch.type),
                "project_names": [],
            }
            # Get linked projects
            try:
                proj_ids = cm.get_channel_projects(ch.id)
                from .db.repositories import get_project_repo as _gpr
                _pr = _gpr()
                for pid in proj_ids:
                    p = _pr.get(pid)
                    if p:
                        ws["project_names"].append(p.name)
            except Exception:
                pass
            workstreams.append(ws)
    except Exception:
        pass
    # NOTE: active_workstream / active_workstream_id are set by the caller
    # (orchestrator_endpoint) from the channel_id in the request — the user's
    # actual viewport, not a heuristic derived from `project`. Deriving from
    # `project` here caused the LLM to be told the wrong workstream whenever
    # the frontend's currentProject lagged behind the channel switch.

    return OrchestratorContext(
        project=project,
        collection=active_collection,
        projects=projects,
        project_details=project_details,
        collections=collections,
        processes=processes,
        tasks=tasks,
        terminals=terminals,
        agents=agents,
        contexts=contexts,
        terminal_open=terminal_open,
        channel=channel,
        connected_clients=connected_clients,
        active_call_sid=active_call_sid,
        client_id=client_id,
        paired_client_id=paired_client_id,
        paired_client_name=paired_client_name,
        project_profile=project_profile,
        pinchtab_available=pinchtab_available,
        pinchtab_tabs=pinchtab_tabs,
        workstreams=workstreams,
        active_workstream=active_workstream,
        active_workstream_id=active_workstream_id,
    )


# ---------------------------------------------------------------------------
# Singleton
# ---------------------------------------------------------------------------

_engine: Optional[IntentEngine] = None
_executor: Optional[ActionExecutor] = None


def get_intent_engine() -> IntentEngine:
    global _engine
    if _engine is None:
        _engine = IntentEngine()
    return _engine


def get_action_executor() -> ActionExecutor:
    global _executor
    if _executor is None:
        _executor = ActionExecutor()
    return _executor
