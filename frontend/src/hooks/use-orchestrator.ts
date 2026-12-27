import { useCallback } from "react"
import { GET, POST } from "@/lib/api"
import { getClientId, setClientName } from "@/lib/client-id"
import { useProjectStore } from "@/stores/project-store"
import { useUIStore } from "@/stores/ui-store"
import { useStateStore } from "@/stores/state-store"
import { useChannelStore } from "@/stores/channel-store"
import { useTerminalStore } from "@/stores/terminal-store"
import { useVoiceActionStore } from "@/stores/voice-action-store"
import { briefWorkstreamFilter, orchestratorWorkstreamId, useChatScopeStore } from "@/stores/chat-scope-store"
import type { TabId } from "@/types"

interface OrchestratorAction {
  action: string
  success?: boolean
  error?: string
  project?: string
  collection?: string
  collection_id?: string
  tab?: string
  url?: string
  process_id?: string
  process_name?: string
  title?: string
  session_id?: string
  terminal_id?: string
  [key: string]: unknown
}

interface OrchestratorResult {
  response?: string
  actions?: OrchestratorAction[]
  executed?: OrchestratorAction[]
  options?: unknown
  usage?: Record<string, unknown>
  async?: boolean
}

// ---------------------------------------------------------------------------
// Declarative command table — each entry defines trigger phrases + execution
// ---------------------------------------------------------------------------

interface CommandContext {
  currentProject: string | null
  selectProject: (p: string | null) => void
  loadProjects: () => void
  setTab: (tab: string) => void
  setLayout: (layout: string) => void
  setTheme: (theme: string) => void
  toggleSidebar: () => void
  toggleChat: () => void
  toast: (msg: string, level: "info" | "success" | "warning" | "error") => void
  onOpenTerminal?: (project: string, terminalId?: string) => void
  onCreateTask?: () => void
  onOpenBrowser?: () => void
  onOpenActivity?: () => void
  onOpenMenu?: () => void
  onEditProject?: () => void
  onSystemSettings?: () => void
}

interface Command {
  id: string
  triggers: string[]
  hasSlot?: boolean // true if trigger is a prefix and the rest is a slot value
  execute: (rest: string, ctx: CommandContext) => OrchestratorResult | null
}

const TAB_ALIASES: Record<string, string> = {
  tasks: "tasks", task: "tasks",
  processes: "processes", process: "processes", procs: "processes", actions: "processes", action: "processes",
  activity: "activity", activities: "activity", events: "activity",
  workers: "workers", worker: "workers",
  browser: "browser", preview: "browser",
  system: "system", settings: "system",
  chat: "chat", conversation: "chat",
  pinchtab: "pinchtab",
  attachments: "attachments", attachment: "attachments", contexts: "attachments", context: "attachments",
  project: "project",
}

const LAYOUT_ALIASES: Record<string, string> = {
  desktop: "desktop", kiosk: "kiosk", mobile: "mobile",
  "kiosk mode": "kiosk", "mobile mode": "mobile", "desktop mode": "desktop",
}

const THEME_ALIASES: Record<string, string> = {
  default: "default", modern: "modern", brutalist: "brutalist",
  dark: "default", "dark mode": "default",
}

/** Exact phrases handled by GET /homebase/brief without an LLM call. */
const BRIEF_TRIGGERS = new Set([
  "brief me",
  "status",
  "what's running",
  "whats running",
  "what is running",
  "what needs me",
  "what needs attention",
  "homebase brief",
  "home base brief",
])

function normalizeCommandText(input: string): string {
  return input
    .toLowerCase()
    .trim()
    .replace(/\s+/g, " ")
    .replace(/[.!?,;:]+$/, "")
    .trim()
}

async function fetchHomebaseBrief(scopeWorkstreamId?: string | null): Promise<OrchestratorResult> {
  const filter = scopeWorkstreamId === undefined ? briefWorkstreamFilter() : scopeWorkstreamId
  const collectionId = !filter && useChannelStore.getState().activeChannelId === "ch-system"
    ? useProjectStore.getState().currentCollection
    : null
  const params = new URLSearchParams()
  if (filter) params.set("workstream_id", filter)
  else if (collectionId) params.set("collection_id", collectionId)
  const qs = params.toString() ? `?${params.toString()}` : ""
  try {
    const brief = await GET<{
      spoken_summary?: string
      recommended_next?: { summary?: string; action?: string }
      needs_you?: unknown[]
      active_sessions?: unknown[]
      active_terminals?: unknown[]
      scope?: string
    }>(`/homebase/brief${qs}`)
    const scopeLabel = filter ? " (workstream)" : collectionId ? " (client collection)" : " (all of HomeBase)"
    return {
      response: (brief.spoken_summary || "HomeBase brief unavailable.") + (brief.spoken_summary ? "" : scopeLabel),
      actions: [
        {
          action: "brief_homebase",
          success: true,
          scope: filter ? "workstream" : collectionId ? "collection" : "homebase",
          workstream_id: filter || undefined,
          collection_id: collectionId || undefined,
          recommended_next: brief.recommended_next,
          needs_you: brief.needs_you,
          active_sessions: brief.active_sessions,
          active_terminals: brief.active_terminals,
        },
      ],
    }
  } catch (err) {
    const message = err instanceof Error ? err.message : "Failed to load HomeBase brief"
    return { response: message, actions: [{ action: "brief_homebase", success: false, error: message }] }
  }
}

const COMMANDS: Command[] = [
  {
    id: "open_terminal",
    triggers: ["open terminal for", "open terminal", "new terminal for", "new terminal"],
    hasSlot: true,
    execute: (rest, ctx) => {
      const project = rest || ctx.currentProject
      if (!project) return { response: "Select a project first.", actions: [] }
      ctx.onOpenTerminal?.(project)
      return { response: `Opening terminal for ${project}`, actions: [] }
    },
  },
  {
    id: "close_terminal",
    triggers: ["close terminal", "hide terminal"],
    execute: (_rest, _ctx) => {
      return { response: "Closing terminal", actions: [] }
    },
  },
  {
    id: "switch_workstream",
    // Triggers come BEFORE the generic select_project so "switch to X" flips
    // the workstream (which also syncs the linked project) rather than
    // silently setting currentProject to a bogus value. Falls through to the
    // LLM if no workstream matches — never mutates state on a miss.
    // "go to" is intentionally excluded — it's owned by show_tab. The
    // fallback parser below catches "go to <channel-name>" when the slot
    // actually matches a known channel.
    triggers: [
      "switch to workstream", "change to workstream", "open workstream",
      "switch to", "change to",
    ],
    hasSlot: true,
    execute: (rest, _ctx) => {
      if (!rest) return null
      // Strip quotes, leading '#', trailing/leading 'workstream'/'channel'.
      let name = rest.trim().replace(/^["']|["']$/g, "").replace(/^#/, "").trim()
      name = name.replace(/\s+(workstream|channel)$/i, "")
                 .replace(/^(workstream|channel)\s+/i, "")
                 .trim()
      if (!name) return null

      const channels = useChannelStore.getState().channels
      const lower = name.toLowerCase()
      // Prefer exact match against stored name (with or without '#'), then
      // substring match. Ignore archived channels.
      const active = channels.filter((c) => !c.archived_at)
      let match = active.find(
        (c) => c.name.toLowerCase() === `#${lower}` || c.name.toLowerCase() === lower,
      )
      if (!match) {
        const candidates = active.filter((c) => c.name.toLowerCase().includes(lower))
        if (candidates.length === 1) match = candidates[0]
      }
      if (!match) return null // fall through to the LLM (no ghost mutation)

      useChannelStore.getState().selectChannel(match.id)
      return { response: `Switched to ${match.name}`, actions: [] }
    },
  },
  {
    id: "select_project",
    // Kept for legacy phrasing ("select project X", "select X"). The broader
    // "switch to" / "change to" triggers moved to switch_workstream above.
    triggers: ["change project to", "select project", "project"],
    hasSlot: true,
    execute: (rest, ctx) => {
      if (!rest) return null
      ctx.selectProject(rest)
      return { response: `Switched to ${rest}`, actions: [] }
    },
  },
  {
    id: "show_tab",
    triggers: ["show", "view", "go to", "open tab", "switch tab to"],
    hasSlot: true,
    execute: (rest, ctx) => {
      const tab = TAB_ALIASES[rest.toLowerCase()]
      if (!tab) return null // Falls through to server LLM for natural language
      ctx.setTab(tab)
      return { response: `Showing ${tab}`, actions: [] }
    },
  },
  {
    id: "refresh",
    triggers: ["refresh", "reload", "sync"],
    execute: (_rest, ctx) => {
      ctx.loadProjects()
      return { response: "Refreshing...", actions: [] }
    },
  },
  {
    id: "create_task",
    triggers: ["create task", "new task", "add task"],
    execute: (_rest, ctx) => {
      ctx.onCreateTask?.()
      return { response: "Opening task creator", actions: [] }
    },
  },
  {
    id: "open_browser",
    triggers: ["open browser", "start browser"],
    execute: (_rest, ctx) => {
      ctx.onOpenBrowser?.()
      return { response: "Opening browser", actions: [] }
    },
  },
  {
    id: "open_activity",
    triggers: ["show activity", "show activities", "open activity", "activity", "activities"],
    execute: (_rest, ctx) => {
      ctx.onOpenActivity?.()
      return { response: "Opening activity", actions: [] }
    },
  },
  {
    id: "open_menu",
    triggers: ["open menu", "menu"],
    execute: (_rest, ctx) => {
      ctx.onOpenMenu?.()
      return { response: "Opening menu", actions: [] }
    },
  },
  {
    id: "rename_client",
    triggers: ["rename me to", "call me", "my name is", "rename device to", "rename to"],
    hasSlot: true,
    execute: (rest, ctx) => {
      if (!rest) return null
      const name = rest.trim()
      setClientName(name)
      const clientId = getClientId()
      // Re-register with server so it sees the new name
      const stateStore = useStateStore.getState()
      stateStore.sendEvent("register", { client_id: clientId, client_name: name })
      ctx.toast(`Device renamed to "${name}"`, "success")
      return { response: `Done! This device is now "${name}".`, actions: [] }
    },
  },
  {
    id: "set_layout",
    triggers: ["layout", "set layout", "switch layout", "change layout", "use layout"],
    hasSlot: true,
    execute: (rest, ctx) => {
      const layout = LAYOUT_ALIASES[rest.toLowerCase()]
      if (!layout) return null
      ctx.setLayout(layout)
      ctx.toast(`Layout: ${layout}`, "success")
      return { response: `Switched to ${layout} layout`, actions: [] }
    },
  },
  {
    id: "set_theme",
    triggers: ["theme", "set theme", "switch theme", "change theme", "use theme"],
    hasSlot: true,
    execute: (rest, ctx) => {
      const theme = THEME_ALIASES[rest.toLowerCase()]
      if (!theme) return null
      ctx.setTheme(theme)
      ctx.toast(`Theme: ${theme}`, "success")
      return { response: `Switched to ${theme} theme`, actions: [] }
    },
  },
  {
    id: "toggle_sidebar",
    triggers: ["toggle sidebar", "hide sidebar", "show sidebar", "sidebar"],
    execute: (_rest, ctx) => {
      ctx.toggleSidebar()
      return { response: "Toggling sidebar", actions: [] }
    },
  },
  {
    id: "toggle_chat",
    triggers: ["toggle chat", "hide chat", "show chat"],
    execute: (_rest, ctx) => {
      ctx.toggleChat()
      return { response: "Toggling chat", actions: [] }
    },
  },
  {
    id: "open_project_settings",
    triggers: ["project settings", "open project settings", "edit project"],
    execute: (_rest, ctx) => {
      ctx.onEditProject?.()
      return { response: "Opening project settings", actions: [] }
    },
  },
  {
    id: "open_system_settings",
    triggers: ["system settings", "open system settings", "admin settings"],
    execute: (_rest, ctx) => {
      ctx.onSystemSettings?.()
      return { response: "Opening system settings", actions: [] }
    },
  },
  {
    id: "pin_workstream",
    triggers: ["pin workstream", "pin this workstream", "pin here", "pin this", "focus workstream", "stay here"],
    execute: (_rest, ctx) => {
      const ok = useChatScopeStore.getState().pinActive()
      if (!ok) {
        return { response: "Select a workstream first, then say pin here.", actions: [] }
      }
      const id = useChatScopeStore.getState().pinnedWorkstreamId
      const ch = useChannelStore.getState().channels.find((c) => c.id === id)
      const name = ch?.name?.replace(/^#/, "") || "workstream"
      ctx.toast(`Pinned: ${name}`, "success")
      return { response: `Pinned chat scope to ${name}. Brief me and follow-ups prefer this workstream until you unpin.`, actions: [] }
    },
  },
  {
    id: "unpin_workstream",
    triggers: [
      "unpin", "unpin workstream", "unpin here", "homebase scope", "global scope",
      "all of homebase", "back to homebase", "home base", "scope homebase",
    ],
    execute: (_rest, ctx) => {
      useChatScopeStore.getState().setHomebase()
      ctx.toast("Scope: HomeBase (all)", "success")
      return { response: "Chat scope is HomeBase — whole machine. Say pin here to focus a workstream.", actions: [] }
    },
  },
  {
    id: "cancel_voice_action",
    triggers: ["cancel", "never mind", "nevermind", "abort"],
    execute: (_rest, ctx) => {
      const store = useVoiceActionStore.getState()
      if (store.pending) {
        const label = store.pending.label
        store.cancel()
        ctx.toast(`Cancelled: ${label}`, "info")
        return { response: `Cancelled: ${label}`, actions: [] }
      }
      return { response: "Nothing pending to cancel.", actions: [] }
    },
  },
  {
    id: "approve_waiting",
    triggers: ["approve", "approve it", "yes approve", "go ahead", "yes go ahead"],
    execute: (_rest, ctx) => {
      const waiting = useStateStore.getState().terminals.filter((t) => t.waiting_for_input)
      if (waiting.length === 0) {
        ctx.toast("No agent waiting for approval", "info")
        return { response: "No agent is currently waiting for approval.", actions: [] }
      }
      if (waiting.length > 1) {
        ctx.toast(`${waiting.length} agents waiting — tap the one to approve`, "warning")
        return {
          response: `${waiting.length} agents are waiting for input (${waiting.map((t) => t.project).join(", ")}). Tap the one you want to approve.`,
          actions: [],
        }
      }
      const target = waiting[0]
      const label = `Approving ${target.project} (${target.command || target.id})`
      useVoiceActionStore.getState().schedule(label, async () => {
        try {
          await POST(`/terminals/${encodeURIComponent(target.id)}/input`, { text: "y\r" })
          ctx.toast(`Approved ${target.project}`, "success")
        } catch {
          ctx.toast("Approval failed", "error")
        }
      })
      return { response: `${label} (2s to cancel)`, actions: [] }
    },
  },
  {
    id: "reject_waiting",
    triggers: ["reject", "reject it", "deny", "no reject"],
    execute: (_rest, ctx) => {
      const waiting = useStateStore.getState().terminals.filter((t) => t.waiting_for_input)
      if (waiting.length === 0) {
        ctx.toast("No agent waiting for approval", "info")
        return { response: "No agent is currently waiting for approval.", actions: [] }
      }
      if (waiting.length > 1) {
        ctx.toast(`${waiting.length} agents waiting — tap the one to reject`, "warning")
        return {
          response: `${waiting.length} agents are waiting for input. Tap the one you want to reject.`,
          actions: [],
        }
      }
      const target = waiting[0]
      void POST(`/terminals/${encodeURIComponent(target.id)}/input`, { text: "n\r" })
        .then(() => ctx.toast(`Rejected ${target.project}`, "warning"))
        .catch(() => ctx.toast("Reject failed", "error"))
      return { response: `Rejected ${target.project}`, actions: [] }
    },
  },
  {
    id: "focus_agent_terminal",
    triggers: ["switch to claude", "open claude", "show claude", "switch to codex", "open codex", "show codex", "switch to cursor", "open cursor", "next tab"],
    execute: (_rest, ctx) => {
      const terms = useStateStore.getState().terminals
      if (terms.length === 0) {
        ctx.toast("No running terminals", "info")
        return { response: "No running terminals.", actions: [] }
      }
      const scoped = ctx.currentProject
        ? terms.filter((t) => t.project === ctx.currentProject)
        : terms
      const pool = scoped.length > 0 ? scoped : terms
      const activeId = useTerminalStore.getState().activeTerminalId
      const idx = pool.findIndex((t) => t.id === activeId)
      const next = pool[(idx + 1) % pool.length]
      useTerminalStore.getState().setActiveTerminalId(next.id)
      ctx.onOpenTerminal?.(next.project, next.id)
      ctx.toast(`Switched to ${next.project}`, "info")
      return { response: `Switched to ${next.project} terminal`, actions: [] }
    },
  },
  {
    id: "help",
    triggers: ["help", "what can you do", "commands"],
    execute: (_rest, ctx) => {
      ctx.toast(
        "Commands: approve, reject, cancel, brief me, pin here, unpin, next tab, open terminal, new task, menu",
        "info",
      )
      return { response: "Showing available commands", actions: [] }
    },
  },
]

function escapeRegExp(s: string): string {
  return s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")
}

function matchCommand(input: string): { command: Command; rest: string } | null {
  // Strip trailing sentence punctuation that voice transcription adds
  // ("Switch to Demo Project." → "switch to demo project"); commands match phrases,
  // not sentences.
  const normalized = input
    .toLowerCase()
    .trim()
    .replace(/\s+/g, " ")
    .replace(/[.!?,;:]+$/, "")
    .trim()
  for (const cmd of COMMANDS) {
    for (const trigger of cmd.triggers) {
      if (normalized === trigger) {
        return { command: cmd, rest: "" }
      }
      if (cmd.hasSlot && normalized.startsWith(trigger + " ")) {
        // Slot value: also strip any internal trailing punctuation so
        // "switch to demo project," resolves cleanly.
        const rest = normalized.slice(trigger.length + 1).trim().replace(/[.!?,;:]+$/, "").trim()
        if (rest) return { command: cmd, rest }
      }
    }
  }
  return null
}

/**
 * Hook that sends messages to the orchestrator and executes returned client-side actions.
 *
 * Conversation history lives server-side (per-project threads). The client sends
 * a `client_id` so the server can track which device sent each message.
 *
 * Accepts optional callbacks for actions that require the parent component
 * to do something (e.g. open a terminal overlay, open preview).
 */
export function useOrchestrator(opts: {
  channel: "desktop" | "mobile"
  /** Wait for the real reply. Voice uses this so it does not speak the async placeholder. */
  sync?: boolean
  onOpenTerminal?: (project: string, terminalId?: string) => void
  onOpenPreview?: (sessionId: string) => void
  onCreateTask?: () => void
  onOpenBrowser?: () => void
  onOpenActivity?: () => void
  onOpenMenu?: () => void
  onEditProject?: () => void
  onSystemSettings?: () => void
} = { channel: "desktop" }) {
  const selectProject = useProjectStore((s) => s.selectProject)
  const selectCollection = useProjectStore((s) => s.selectCollection)
  const loadProjects = useProjectStore((s) => s.loadProjects)
  const currentProject = useProjectStore((s) => s.currentProject)
  const setTab = useUIStore((s) => s.setTab)
  const setLayout = useUIStore((s) => s.setLayout)
  const setTheme = useUIStore((s) => s.setTheme)
  const toggleSidebar = useUIStore((s) => s.toggleSidebar)
  const toggleChat = useUIStore((s) => s.toggleChat)
  const toast = useUIStore((s) => s.toast)
  const sendEvent = useStateStore((s) => s.sendEvent)

  const executeAction = useCallback((action: OrchestratorAction) => {
    if (action.success === false && action.error) {
      toast(`Failed: ${action.error}`, "error")
      return
    }

    switch (action.action) {
      case "select_project":
        if (action.collection_id) selectCollection(action.collection_id)
        if (action.project) selectProject(action.project)
        break

      case "select_collection":
        if (action.collection) selectCollection(action.collection)
        break

      case "open_terminal": {
        if (action.project) selectProject(action.project)
        const proj = action.project || currentProject || ""
        const tid = typeof action.terminal_id === "string" && action.terminal_id ? action.terminal_id : undefined
        if (tid) {
          useTerminalStore.getState().setActiveTerminalId(tid)
          useUIStore.getState().openTerminalTab(tid)
        }
        if (opts.onOpenTerminal) {
          if (proj || tid) opts.onOpenTerminal(proj, tid)
        }
        break
      }

      case "show_tab":
        if (action.tab) setTab(action.tab as TabId)
        break

      case "navigate":
        if (action.url) window.location.href = action.url
        break

      case "start_action":
        if (action.success) toast(`Started: ${action.process_id || action.process_name || "action"}`, "success")
        break

      case "stop_action":
        if (action.success) toast(`Stopped: ${action.process_id || action.process_name || "action"}`, "success")
        break

      case "create_task":
        if (action.success) toast(`Created task: ${action.title || "task"}`, "success")
        break

      case "create_project":
        if (action.success && action.project) {
          toast(`Created project: ${action.project}`, "success")
          selectProject(action.project)
          loadProjects()
        }
        break

      case "start_preview":
        if (action.success && action.session_id) {
          opts.onOpenPreview?.(action.session_id)
        }
        break

      case "search_projects":
        break

      case "show_activity":
        opts.onOpenActivity?.()
        break

      case "open_browser":
        opts.onOpenBrowser?.()
        break

      case "open_project_settings":
        opts.onEditProject?.()
        break

      case "open_system_settings":
        opts.onSystemSettings?.()
        break

      case "focus_terminal": {
        if (action.project) selectProject(action.project)
        const proj = action.project || currentProject || ""
        const tid = typeof action.terminal_id === "string" && action.terminal_id ? action.terminal_id : undefined
        if (tid) {
          useTerminalStore.getState().setActiveTerminalId(tid)
          useUIStore.getState().openTerminalTab(tid)
        }
        if (opts.onOpenTerminal && (proj || tid)) {
          opts.onOpenTerminal(proj, tid)
        }
        break
      }

      case "send_to_terminal":
        // Server-side PTY write already succeeded; only open/focus if client-side fallback
        if (action.type !== "server" && action.text && typeof action.text === "string" && currentProject) {
          const tid = typeof action.terminal_id === "string" && action.terminal_id ? action.terminal_id : undefined
          opts.onOpenTerminal?.(currentProject, tid)
        }
        break

      case "show_logs":
      case "show_action_logs":
        toast(`Logs: ${action.process_name || action.process_id || "system"}`, "info")
        break

      case "rename_client":
        if (action.name && typeof action.name === "string") {
          setClientName(action.name)
          // Re-register with server so it sees the new name
          sendEvent("register", { client_id: getClientId(), client_name: action.name })
          toast(`Device renamed to "${action.name}"`, "success")
        }
        break

      case "set_layout":
        if (action.layout && typeof action.layout === "string") {
          setLayout(action.layout)
          toast(`Layout: ${action.layout}`, "success")
        }
        break

      case "set_theme":
        if (action.theme && typeof action.theme === "string") {
          setTheme(action.theme)
          toast(`Theme: ${action.theme}`, "success")
        }
        break

      case "toggle_sidebar":
        toggleSidebar()
        break

      case "toggle_chat":
        toggleChat()
        break

      case "restart_server":
        if (action.success) toast("Server restarting...", "info")
        break

      case "server_status":
        if (action.success) {
          toast(`Server: ${action.uptime_seconds}s uptime, ${action.memory_mb}MB RAM`, "info")
        }
        break

      case "kill_terminal":
        if (action.success) toast(`Terminal killed: ${action.terminal_id || ""}`, "success")
        break

      case "restart_terminal":
        if (action.success) toast(`Terminal restarted: ${action.terminal_id || ""}`, "success")
        break

      case "restart_action":
        if (action.success) toast(`Restarted: ${action.process_id || "action"}`, "success")
        break

      case "stop_all_actions":
        if (action.success) toast(`Stopped ${action.count || 0} actions`, "success")
        break

      case "start_all_actions":
        if (action.success) toast(`Started ${action.count || 0} actions`, "success")
        break

      // Workstream actions
      case "switch_workstream":
        if (action.channel_id && typeof action.channel_id === "string") {
          useChannelStore.getState().selectChannel(action.channel_id)
          const ch = useChannelStore.getState().channels.find((c) => c.id === action.channel_id)
          if (ch?.project_names?.[0]) selectProject(ch.project_names[0])
        }
        break

      case "create_workstream":
        if (action.success) {
          useChannelStore.getState().loadChannels()
          toast(`Created workstream: ${action.name || ""}`, "success")
        }
        break

      case "archive_workstream":
        if (action.success) {
          useChannelStore.getState().loadChannels()
          toast("Workstream archived", "success")
        }
        break

      case "delete_workstream":
        if (action.success) {
          useChannelStore.getState().loadChannels()
          toast("Workstream deleted", "success")
        }
        break

      case "list_workstreams":
        break

      default:
        break
    }

    // Report executed action to server via WS
    sendEvent("client_action", {
      action: action.action,
      project: currentProject ?? undefined,
      status: action.success === false ? "error" : "ok",
    })
  }, [selectProject, selectCollection, loadProjects, currentProject, setTab, setLayout, setTheme, toggleSidebar, toggleChat, toast, opts, sendEvent])

  // Try to handle a command locally via declarative command table (instant, no server call)
  const tryLocalCommand = useCallback((text: string): OrchestratorResult | null => {
    const match = matchCommand(text)
    if (match) {
      const ctx: CommandContext = {
        currentProject,
        selectProject,
        loadProjects,
        setTab: (tab) => setTab(tab as TabId),
        setLayout,
        setTheme,
        toggleSidebar,
        toggleChat,
        toast,
        onOpenTerminal: opts.onOpenTerminal,
        onCreateTask: opts.onCreateTask,
        onOpenBrowser: opts.onOpenBrowser,
        onOpenActivity: opts.onOpenActivity,
        onOpenMenu: opts.onOpenMenu,
        onEditProject: opts.onEditProject,
        onSystemSettings: opts.onSystemSettings,
      }
      return match.command.execute(match.rest, ctx)
    }

    // Fallback: voice phrasing the strict command table missed.  If the
    // message contains a navigation verb AND exactly one known workstream
    // name appears as a whole word, switch to it. Catches things like:
    //   "use web-app"
    //   "let's go to api-service please"
    //   "I want to switch over to the demo-project workstream"
    // Without this, voice falls through to the LLM which often asks for
    // confirmation and then hallucinates success.
    const lower = text.toLowerCase()
    const hasNavVerb = /\b(switch|change|go|open|use|select|move|jump|take me|bring me)\b/.test(lower)
    if (!hasNavVerb) return null
    const channels = useChannelStore.getState().channels.filter((c) => !c.archived_at)
    const matches: typeof channels = []
    for (const ch of channels) {
      const bare = ch.name.replace(/^#/, "").toLowerCase()
      if (!bare) continue
      // Whole-word/identifier match: avoid "general" matching inside "generally".
      const re = new RegExp(`(?:^|[^a-z0-9-])${escapeRegExp(bare)}(?![a-z0-9-])`, "i")
      if (re.test(lower)) matches.push(ch)
    }
    if (matches.length !== 1) return null // ambiguous or none — let the LLM decide
    useChannelStore.getState().selectChannel(matches[0].id)
    return { response: `Switched to ${matches[0].name}`, actions: [] }
  }, [currentProject, selectProject, setTab, setLayout, setTheme, toggleSidebar, toggleChat, loadProjects, toast, opts])

  const send = useCallback(async (message: string, project?: string): Promise<OrchestratorResult | null> => {
    // Deterministic HomeBase brief — no LLM (hike demo / Away mode)
    if (BRIEF_TRIGGERS.has(normalizeCommandText(message))) {
      sendEvent("client_action", {
        action: "brief_homebase",
        project: currentProject ?? undefined,
        status: "ok",
      })
      return fetchHomebaseBrief()
    }

    // Try local command parsing first for instant execution
    const localResult = tryLocalCommand(message)
    if (localResult) {
      // Report local command execution
      sendEvent("client_action", {
        action: "command_local",
        project: currentProject ?? undefined,
        status: "ok",
      })
      return localResult
    }

    // Fall back to server orchestrator — server owns conversation history
    const proj = project || (currentProject ?? undefined)

    try {
      const scopeChannelId = orchestratorWorkstreamId(useChannelStore.getState().activeChannelId)
      const result = await POST<OrchestratorResult>("/orchestrator", {
        message,
        channel: opts.channel,
        project: proj,
        client_id: getClientId(),
        channel_id: scopeChannelId || undefined,
        mode: opts.sync || !scopeChannelId ? "sync" : "async",
      })

      // Server returns executed actions in the flattened {action, tab, ...} format
      // that executeAction expects. result.actions has {name, params} format (raw tool calls).
      const executedActions = (result?.executed || result?.actions || []) as OrchestratorAction[]
      for (const action of executedActions) {
        // Normalize: executed items use "action" key, raw tool calls use "name" + "params"
        const raw = action as OrchestratorAction & { name?: string; params?: Record<string, unknown> }
        if (!action.action && raw.name) {
          action.action = raw.name
          if (raw.params) Object.assign(action, raw.params)
        }
        executeAction(action)
      }
      return result ?? null
    } catch {
      toast("Failed to send", "error")
      return null
    }
  }, [opts.channel, opts.sync, currentProject, executeAction, toast, tryLocalCommand, sendEvent])

  const clearHistory = useCallback(async () => {
    const proj = currentProject ?? undefined
    try {
      await POST("/conversation/clear", { project: proj })
    } catch {
      // Ignore — server may not have a thread yet
    }
  }, [currentProject])

  return { send, executeAction, clearHistory }
}
