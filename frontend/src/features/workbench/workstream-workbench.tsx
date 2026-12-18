import { useState, useRef, useCallback } from "react"
import {
  Bot,
  Compass,
  FileText,
  Pause,
  Play,
  Plus,
  RefreshCw,
  RotateCw,
  Target,
  TerminalSquare,
  X,
} from "lucide-react"
import { stripAnsi } from "@/lib/utils"
import { useStateStore, type Terminal } from "@/stores/state-store"
import { useChannelStore, type Channel } from "@/stores/channel-store"
import { useProjectStore } from "@/stores/project-store"
import { useTerminalStore } from "@/stores/terminal-store"
import { useTerminalPresetsStore } from "@/stores/terminal-presets-store"
import { useLogsStore } from "@/stores/logs-store"
import { useUIStore } from "@/stores/ui-store"
import { useMountEffect } from "@/hooks/use-mount-effect"
import { MobileChannelPanel } from "@/features/channels/mobile-channel-panel"
import { SessionsCard } from "@/features/sessions/sessions-card"
import { SessionViewer } from "@/features/sessions/session-viewer"
import { TerminalView } from "@/features/terminal/terminal-view"

const CLI_AGENT_PATTERNS: Array<{ match: RegExp; label: string; isAgent: boolean }> = [
  { match: /\bclaude\b/i, label: "claude", isAgent: true },
  { match: /\bcodex\b/i, label: "codex", isAgent: true },
  { match: /\bagy\b/i, label: "agy", isAgent: true },
  { match: /\bcursor[- ]?agent\b|\bagent\b/i, label: "cursor", isAgent: true },
  { match: /\bgemini\b/i, label: "gemini", isAgent: true },
  { match: /\baider\b/i, label: "aider", isAgent: true },
  { match: /(?:^|\/)(?:zsh|bash|sh|fish)\b/i, label: "shell", isAgent: false },
]

export function describeTerminalTab(terminal: Terminal): { label: string; isAgent: boolean } {
  const cmd = (terminal.command || "").trim()
  for (const pat of CLI_AGENT_PATTERNS) {
    if (pat.match.test(cmd)) {
      return { label: pat.label, isAgent: pat.isAgent }
    }
  }
  if (!cmd) return { label: "shell", isAgent: false }
  const firstToken = cmd.split(/\s+/)[0].split("/").pop() || "shell"
  return { label: firstToken.slice(0, 14), isAgent: false }
}

export function filterWorkstreamTerminals(
  terminals: Terminal[],
  activeChannel: Channel | undefined,
  activeChannelId: string | null,
  terminalChannels: Record<string, string[]>,
  currentProject: string | null,
): Terminal[] {
  const channelTerminalIds = new Set<string>()
  if (activeChannelId && terminalChannels) {
    for (const [tid, chIds] of Object.entries(terminalChannels)) {
      if (chIds.includes(activeChannelId)) channelTerminalIds.add(tid)
    }
  }

  // System / HomeBase or project-less channels: show linked terminals + all running if none linked?
  // Keep HomeBase focused: show terminals explicitly linked to HomeBase (or all live tabs if viewing HomeBase)
  if (activeChannel && activeChannel.type === "system") {
    return terminals
  }

  if (activeChannel && !activeChannel.project_names?.length) {
    return terminals.filter((t) => channelTerminalIds.has(t.id))
  }

  const allowedProjects = new Set<string>(activeChannel?.project_names ?? [])
  if (currentProject && allowedProjects.size === 0) {
    allowedProjects.add(currentProject)
  }

  const projectFiltered =
    allowedProjects.size > 0
      ? terminals.filter((t) => allowedProjects.has(t.project))
      : terminals

  if (channelTerminalIds.size === 0) return projectFiltered

  const seen = new Set(projectFiltered.map((t) => t.id))
  const extra = terminals.filter((t) => channelTerminalIds.has(t.id) && !seen.has(t.id))
  return [...projectFiltered, ...extra]
}

export function buildTerminalTabLabels(terminals: Terminal[]): Map<string, { label: string; isAgent: boolean }> {
  const counts = new Map<string, number>()
  const baseList = terminals.map((t) => {
    const desc = describeTerminalTab(t)
    counts.set(desc.label, (counts.get(desc.label) || 0) + 1)
    return { id: t.id, ...desc }
  })

  const seen = new Map<string, number>()
  const result = new Map<string, { label: string; isAgent: boolean }>()
  for (const item of baseList) {
    const total = counts.get(item.label) || 1
    if (total === 1) {
      result.set(item.id, { label: item.label, isAgent: item.isAgent })
    } else {
      const idx = (seen.get(item.label) || 0) + 1
      seen.set(item.label, idx)
      result.set(item.id, { label: `${item.label} ${idx}`, isAgent: item.isAgent })
    }
  }
  return result
}

export function WorkstreamWorkbench({
  onTerminalSendReady,
  onOpenBrowser,
  onEditProject,
  onSystemSettings,
}: {
  onTerminalSendReady?: (send: (data: string) => void) => void
  onOpenBrowser?: () => void
  onEditProject?: () => void
  onSystemSettings?: () => void
} = {}) {
  const terminals = useStateStore((s) => s.terminals)
  const terminalChannels = useStateStore((s) => s.terminalChannels)
  const channels = useChannelStore((s) => s.channels)
  const activeChannelId = useChannelStore((s) => s.activeChannelId)
  const orchestratorStatus = useChannelStore((s) => s.orchestratorStatus)
  const projects = useProjectStore((s) => s.projects)
  const currentProject = useProjectStore((s) => s.currentProject)

  const workbenchTab = useUIStore((s) => s.workbenchTab)
  const setWorkbenchTab = useUIStore((s) => s.setWorkbenchTab)
  const openTerminalTab = useUIStore((s) => s.openTerminalTab)
  const viewingSessionId = useUIStore((s) => s.viewingSessionId)
  const setViewingSessionId = useUIStore((s) => s.setViewingSessionId)
  const closeSessionViewer = useUIStore((s) => s.closeSessionViewer)
  const needsAttentionCount = useUIStore((s) => s.needsAttentionCount)
  const toast = useUIStore((s) => s.toast)

  const spawnTerminal = useTerminalStore((s) => s.spawnTerminal)
  const killTerminal = useTerminalStore((s) => s.killTerminal)
  const restartTerminal = useTerminalStore((s) => s.restartTerminal)
  const setActiveTerminalId = useTerminalStore((s) => s.setActiveTerminalId)

  const presets = useTerminalPresetsStore((s) => s.presets)
  const loadPresets = useTerminalPresetsStore((s) => s.load)

  const logPanes = useLogsStore((s) => s.panes)
  const setActiveLogPane = useLogsStore((s) => s.setActivePane)
  const closeLogPane = useLogsStore((s) => s.closePane)
  const toggleLogPause = useLogsStore((s) => s.togglePause)
  const refreshLogPane = useLogsStore((s) => s.refreshPane)

  const [launcherPos, setLauncherPos] = useState<{ top: number; left: number } | null>(null)
  const launcherOpen = launcherPos !== null
  const [spawning, setSpawning] = useState(false)
  const [selectedLaunchProject, setSelectedLaunchProject] = useState<string>("")
  const workbenchBodyRef = useRef<HTMLDivElement | null>(null)
  const redrawRef = useRef<(() => void) | null>(null)
  const handleRedrawReady = useCallback((fn: () => void) => {
    redrawRef.current = fn
  }, [])

  useMountEffect(() => {
    void loadPresets()
  })

  const activeChannel = channels.find((c) => c.id === activeChannelId)
  const isHomebase = !activeChannelId || activeChannelId === "ch-system" || activeChannel?.type === "system"

  const workstreamTerminals = filterWorkstreamTerminals(
    terminals,
    activeChannel,
    activeChannelId,
    terminalChannels,
    currentProject,
  )
  const tabLabels = buildTerminalTabLabels(workstreamTerminals)

  // Default target project for launching a new terminal tab
  const channelProjects = activeChannel?.project_names ?? []
  const defaultLaunchProject =
    (selectedLaunchProject && projects.some((p) => p.name === selectedLaunchProject) ? selectedLaunchProject : "") ||
    (currentProject && (!channelProjects.length || channelProjects.includes(currentProject)) ? currentProject : "") ||
    channelProjects[0] ||
    projects[0]?.name ||
    ""

  // Derived active tab — automatically falls back to "control" if a terminal or log pane was closed
  const requestedTermId = workbenchTab.startsWith("term:") ? workbenchTab.slice(5) : null
  const activeTerminal = requestedTermId
    ? workstreamTerminals.find((t) => t.id === requestedTermId) ??
      terminals.find((t) => t.id === requestedTermId) ??
      null
    : null
  const requestedLogId = workbenchTab.startsWith("log:") ? workbenchTab.slice(4) : null
  const activeLogPane = requestedLogId
    ? logPanes.find((p) => p.id === requestedLogId) ?? null
    : null
  const resolvedTab =
    (requestedTermId && !activeTerminal) || (requestedLogId && !activeLogPane)
      ? "control"
      : workbenchTab

  const isControlWorking = Boolean(
    activeChannelId && orchestratorStatus[activeChannelId]?.status === "working",
  )

  const cliPresets = presets.filter((p) => p.command && p.command.trim() !== "")

  const handleLaunchTerminal = useCallback(
    async (command: string, projectOverride?: string) => {
      const targetProject = projectOverride || defaultLaunchProject
      if (!targetProject) {
        toast("Create or select a project first", "warning")
        return
      }
      setLauncherPos(null)
      setSpawning(true)
      try {
        // Estimate cols/rows from the live workbench container so the PTY boots at
        // the exact pane width (preventing 120-col initial banners/boxes from wrapping).
        let dims = useTerminalStore.getState().viewportDims || undefined
        if (!dims && workbenchBodyRef.current) {
          const rect = workbenchBodyRef.current.getBoundingClientRect()
          if (rect.width > 120 && rect.height > 80) {
            // Menlo 13px ≈ 7.83px × 15.6px; subtract 16px for xterm scrollbar
            dims = {
              cols: Math.max(40, Math.floor((rect.width - 16) / 7.85)),
              rows: Math.max(12, Math.floor(rect.height / 15.8)),
            }
          }
        }
        const session = await spawnTerminal(targetProject, command, activeChannelId || undefined, dims)
        if (session?.id) {
          setActiveTerminalId(session.id)
          openTerminalTab(session.id)
        } else {
          toast("Failed to start terminal tab", "error")
        }
      } finally {
        setSpawning(false)
      }
    },
    [defaultLaunchProject, activeChannelId, spawnTerminal, setActiveTerminalId, openTerminalTab, toast],
  )

  const handleCloseTerminalTab = useCallback(
    async (termId: string) => {
      const idx = workstreamTerminals.findIndex((t) => t.id === termId)
      await killTerminal(termId)
      if (resolvedTab === `term:${termId}`) {
        const neighbor = workstreamTerminals[idx - 1] || workstreamTerminals[idx + 1]
        if (neighbor && neighbor.id !== termId) {
          setActiveTerminalId(neighbor.id)
          openTerminalTab(neighbor.id)
        } else {
          setWorkbenchTab("control")
        }
      }
    },
    [workstreamTerminals, killTerminal, resolvedTab, setActiveTerminalId, openTerminalTab, setWorkbenchTab],
  )

  const handleRestartActiveTerminal = useCallback(async () => {
    if (!activeTerminal) return
    const next = await restartTerminal(activeTerminal.id)
    if (next?.id) {
      setActiveTerminalId(next.id)
      openTerminalTab(next.id)
      toast("Terminal restarted", "info")
    }
  }, [activeTerminal, restartTerminal, setActiveTerminalId, openTerminalTab, toast])

  const waitingTerminals = workstreamTerminals.filter((t) => t.waiting_for_input)

  return (
    <div className="flex-1 flex flex-col min-w-0 min-h-0 bg-gray-900 overflow-hidden">
      {/* Unified Workbench Tab Bar */}
      <div className="h-10 bg-gray-900/95 border-b border-gray-800 px-2 flex items-center gap-1 flex-shrink-0">
        <div className="flex items-center gap-1 overflow-x-auto no-scrollbar min-w-0">
          {/* Pinned Tab 0: Persistent Project Control */}
          <button
            type="button"
            onClick={() => setWorkbenchTab("control")}
            className={`relative flex items-center gap-1.5 px-2.5 h-8 rounded-md text-xs font-medium transition-colors whitespace-nowrap flex-shrink-0 ${
              resolvedTab === "control"
                ? "bg-gray-800 text-white shadow-sm ring-1 ring-gray-700/80"
                : "text-gray-400 hover:text-gray-200 hover:bg-gray-800/50"
            }`}
            title="Persistent Project Control desk (⌘1)"
          >
            <Compass className="w-3.5 h-3.5 text-blue-400" />
            <span>Control</span>
            {isControlWorking && (
              <span className="w-1.5 h-1.5 rounded-full bg-blue-400 animate-pulse" />
            )}
          </button>

          {/* Pinned Tab 1: Bounded Goals */}
          <button
            type="button"
            onClick={() => setWorkbenchTab("goals")}
            className={`relative flex items-center gap-1.5 px-2.5 h-8 rounded-md text-xs font-medium transition-colors whitespace-nowrap flex-shrink-0 ${
              resolvedTab === "goals"
                ? "bg-gray-800 text-white shadow-sm ring-1 ring-gray-700/80"
                : "text-gray-400 hover:text-gray-200 hover:bg-gray-800/50"
            }`}
            title="Bounded Goals & Reviews (⌘2)"
          >
            <Target className="w-3.5 h-3.5 text-emerald-400" />
            <span>Goals</span>
            {needsAttentionCount > 0 && (
              <span className="px-1.5 py-0.2 rounded-full text-[10px] font-semibold bg-amber-500/20 text-amber-300 border border-amber-500/40 leading-tight">
                {needsAttentionCount}
              </span>
            )}
          </button>

          {/* Divider before dynamic live terminal / log tabs */}
          {(workstreamTerminals.length > 0 || logPanes.length > 0) && (
            <div className="h-4 w-px bg-gray-800 mx-0.5 flex-shrink-0" />
          )}

          {/* Dynamic Live Terminal Tabs */}
          {workstreamTerminals.map((term) => {
            const tabKey = `term:${term.id}`
            const isActive = resolvedTab === tabKey
            const meta = tabLabels.get(term.id) ?? describeTerminalTab(term)
            const dotClass = term.status === "error" ? "bg-red-500" : term.waiting_for_input
              ? "bg-amber-400 animate-pulse"
              : term.status === "running"
                ? "bg-emerald-400"
                : "bg-gray-500"
            const showProjectTag = isHomebase || channelProjects.length > 1

            return (
              <div
                key={term.id}
                className={`group flex items-center gap-1.5 pl-2.5 pr-1 h-8 rounded-md text-xs font-medium transition-colors whitespace-nowrap flex-shrink-0 ${
                  isActive
                    ? "bg-gray-800 text-white shadow-sm ring-1 ring-gray-700/80"
                    : "text-gray-400 hover:text-gray-200 hover:bg-gray-800/50"
                }`}
              >
                <button
                  type="button"
                  onClick={() => {
                    setActiveTerminalId(term.id)
                    openTerminalTab(term.id)
                  }}
                  className="flex items-center gap-1.5 h-full min-w-0"
                  title={`${term.project} · ${term.command || "shell"}${term.waiting_for_input ? " (waiting for input)" : ""}`}
                >
                  <span className={`w-1.5 h-1.5 rounded-full flex-shrink-0 ${dotClass}`} />
                  {meta.isAgent ? (
                    <Bot className="w-3.5 h-3.5 text-purple-400 flex-shrink-0" />
                  ) : (
                    <TerminalSquare className="w-3.5 h-3.5 text-gray-400 flex-shrink-0" />
                  )}
                  <span className="truncate max-w-[120px]">{meta.label}{term.status === "error" && " · Error"}</span>
                  {showProjectTag && (
                    <span className="text-[10px] text-gray-500 truncate max-w-[80px]">
                      {term.project}
                    </span>
                  )}
                </button>
                <button
                  type="button"
                  onClick={(e) => {
                    e.stopPropagation()
                    void handleCloseTerminalTab(term.id)
                  }}
                  className={`p-1 rounded hover:bg-gray-700 text-gray-500 hover:text-red-300 transition-opacity ${
                    isActive ? "opacity-80 hover:opacity-100" : "opacity-0 group-hover:opacity-100"
                  }`}
                  title="Close & kill terminal tab"
                  aria-label={`Close ${meta.label} tab`}
                >
                  <X className="w-3 h-3" />
                </button>
              </div>
            )
          })}

          {/* Dynamic Live Log Tabs (opened from Actions/Services or System Logs) */}
          {logPanes.map((pane) => {
            const tabKey = `log:${pane.id}`
            const isActive = resolvedTab === tabKey
            return (
              <div
                key={pane.id}
                className={`group flex items-center gap-1.5 pl-2.5 pr-1 h-8 rounded-md text-xs font-medium transition-colors whitespace-nowrap flex-shrink-0 ${
                  isActive
                    ? "bg-gray-800 text-white shadow-sm ring-1 ring-gray-700/80"
                    : "text-gray-400 hover:text-gray-200 hover:bg-gray-800/50"
                }`}
              >
                <button
                  type="button"
                  onClick={() => {
                    setActiveLogPane(pane.id)
                    setWorkbenchTab(tabKey)
                  }}
                  className="flex items-center gap-1.5 h-full min-w-0"
                  title={`${pane.title} logs${pane.paused ? " (paused)" : ""}`}
                >
                  <span
                    className={`w-1.5 h-1.5 rounded-full flex-shrink-0 ${
                      pane.paused ? "bg-amber-400" : "bg-sky-400"
                    }`}
                  />
                  <FileText className="w-3.5 h-3.5 text-sky-400 flex-shrink-0" />
                  <span className="truncate max-w-[140px]">{pane.title}</span>
                </button>
                <button
                  type="button"
                  onClick={(e) => {
                    e.stopPropagation()
                    const idx = logPanes.findIndex((p) => p.id === pane.id)
                    closeLogPane(pane.id)
                    if (resolvedTab === tabKey) {
                      const neighbor = logPanes[idx - 1] || logPanes[idx + 1]
                      if (neighbor && neighbor.id !== pane.id) {
                        setActiveLogPane(neighbor.id)
                        setWorkbenchTab(`log:${neighbor.id}`)
                      } else {
                        setWorkbenchTab("control")
                      }
                    }
                  }}
                  className={`p-1 rounded hover:bg-gray-700 text-gray-500 hover:text-red-300 transition-opacity ${
                    isActive ? "opacity-80 hover:opacity-100" : "opacity-0 group-hover:opacity-100"
                  }`}
                  title="Close log tab"
                  aria-label={`Close ${pane.title} log tab`}
                >
                  <X className="w-3 h-3" />
                </button>
              </div>
            )
          })}
        </div>

        {/* + New Tab Launcher (outside scroll strip, fixed popover so overflow never clips it) */}
        <div className="flex-shrink-0">
          <button
            type="button"
            onClick={(e) => {
              if (launcherOpen) {
                setLauncherPos(null)
                return
              }
              const rect = e.currentTarget.getBoundingClientRect()
              const menuWidth = 240
              const left = Math.max(8, Math.min(rect.left, window.innerWidth - menuWidth - 8))
              setLauncherPos({ top: rect.bottom + 6, left })
            }}
            disabled={spawning}
            className={`flex items-center gap-1 px-2 h-8 rounded-md text-xs font-medium transition-colors ${
              launcherOpen
                ? "bg-blue-600/20 text-blue-300 ring-1 ring-blue-500/40"
                : "text-gray-400 hover:text-white hover:bg-gray-800/70"
            } disabled:opacity-50`}
            title="Open new Shell, Claude, Codex, or Goal tab (⌘T for Shell)"
            aria-label="New tab"
          >
            <Plus className="w-3.5 h-3.5" />
          </button>

          {launcherPos && (
            <>
              <div
                className="fixed inset-0 z-40"
                onClick={() => setLauncherPos(null)}
              />
              <div
                style={{ top: launcherPos.top, left: launcherPos.left }}
                className="fixed w-60 rounded-lg border border-gray-700 bg-gray-900 shadow-2xl z-50 py-1.5"
              >
                {/* Optional project selector when on HomeBase or multi-project workstream */}
                {(isHomebase || channelProjects.length > 1) && projects.length > 0 && (
                  <div className="px-2.5 pb-1.5 mb-1 border-b border-gray-800">
                    <label className="block text-[10px] uppercase tracking-wider text-gray-500 mb-1">
                      Project
                    </label>
                    <select
                      value={defaultLaunchProject}
                      onChange={(e) => setSelectedLaunchProject(e.target.value)}
                      className="w-full bg-gray-800 border border-gray-700 rounded px-2 py-1 text-xs text-gray-200 focus:outline-none focus:border-blue-500"
                    >
                      {(channelProjects.length > 1 ? channelProjects : projects.map((p) => p.name)).map((pName) => (
                        <option key={pName} value={pName}>
                          {pName}
                        </option>
                      ))}
                    </select>
                  </div>
                )}

                <div className="px-2.5 py-1 text-[10px] uppercase tracking-wider text-gray-500">
                  Interactive Tabs
                </div>
                <button
                  type="button"
                  onClick={() => void handleLaunchTerminal("")}
                  className="w-full flex items-center gap-2.5 px-3 py-1.5 text-left text-xs text-gray-200 hover:bg-gray-800 transition-colors"
                >
                  <TerminalSquare className="w-3.5 h-3.5 text-gray-400 flex-shrink-0" />
                  <div className="min-w-0 flex-1">
                    <div className="font-medium">New Shell</div>
                    <div className="text-[10px] text-gray-500 truncate">Plain login shell (⌘T)</div>
                  </div>
                </button>

                {cliPresets.map((preset) => (
                  <button
                    key={preset.id}
                    type="button"
                    onClick={() => void handleLaunchTerminal(preset.command)}
                    className="w-full flex items-center gap-2.5 px-3 py-1.5 text-left text-xs text-gray-200 hover:bg-gray-800 transition-colors"
                  >
                    <Bot className="w-3.5 h-3.5 text-purple-400 flex-shrink-0" />
                    <div className="min-w-0 flex-1">
                      <div className="font-medium truncate">{preset.label}</div>
                      <div className="text-[10px] text-gray-500 font-mono truncate">{preset.command}</div>
                    </div>
                  </button>
                ))}

                <div className="my-1 border-t border-gray-800" />
                <button
                  type="button"
                  onClick={() => {
                    setLauncherPos(null)
                    setViewingSessionId(null)
                    setWorkbenchTab("goals")
                  }}
                  className="w-full flex items-center gap-2.5 px-3 py-1.5 text-left text-xs text-gray-200 hover:bg-gray-800 transition-colors"
                >
                  <Target className="w-3.5 h-3.5 text-emerald-400 flex-shrink-0" />
                  <div className="min-w-0 flex-1">
                    <div className="font-medium">New Goal</div>
                    <div className="text-[10px] text-gray-500 truncate">Supervised background run</div>
                  </div>
                </button>
              </div>
            </>
          )}
        </div>

        <div className="flex-1" />

        {/* Right-aligned live log controls when viewing a log tab */}
        {activeLogPane && (
          <div className="flex items-center gap-1 pl-2 border-l border-gray-800 flex-shrink-0">
            <button
              type="button"
              onClick={() => toggleLogPause(activeLogPane.id)}
              className={`flex items-center gap-1 px-2 py-1 rounded text-[11px] font-medium transition-colors ${
                activeLogPane.paused
                  ? "bg-amber-500/15 text-amber-300 hover:bg-amber-500/25"
                  : "text-gray-400 hover:text-gray-200 hover:bg-gray-800"
              }`}
              title={activeLogPane.paused ? "Resume log stream" : "Pause log stream"}
            >
              {activeLogPane.paused ? <Play className="w-3 h-3" /> : <Pause className="w-3 h-3" />}
              <span>{activeLogPane.paused ? "Resume" : "Pause"}</span>
            </button>
            {activeLogPane.type === "task-output" && (
              <button
                type="button"
                onClick={() => refreshLogPane(activeLogPane.id)}
                className="p-1.5 rounded hover:bg-gray-800 text-gray-400 hover:text-gray-200 transition-colors"
                title="Refresh output"
              >
                <RefreshCw className="w-3.5 h-3.5" />
              </button>
            )}
            <button
              type="button"
              onClick={() => {
                closeLogPane(activeLogPane.id)
                setWorkbenchTab("control")
              }}
              className="p-1.5 rounded hover:bg-gray-800 text-gray-400 hover:text-red-400 transition-colors"
              title="Close log tab"
            >
              <X className="w-3.5 h-3.5" />
            </button>
          </div>
        )}

        {/* Right-aligned live terminal controls when viewing a terminal tab */}
        {activeTerminal && (
          <div className="flex items-center gap-1.5 pl-2 border-l border-gray-800 flex-shrink-0">
            <span className="hidden lg:inline text-[11px] text-gray-500 font-mono truncate max-w-[160px]">
              {activeTerminal.project}
            </span>
            <button
              type="button"
              onClick={() => redrawRef.current?.()}
              className="flex items-center gap-1 px-2 py-1 rounded text-[11px] font-medium text-gray-400 hover:text-gray-200 hover:bg-gray-800 transition-colors"
              title="Re-fit and repaint terminal display (does not restart the process)"
            >
              <RefreshCw className="w-3 h-3" />
              <span>Redraw</span>
            </button>
            {activeTerminal.status !== "running" && (
              <button
                type="button"
                onClick={() => void handleRestartActiveTerminal()}
                className="flex items-center gap-1 px-2 py-1 rounded text-[11px] font-medium bg-amber-500/15 text-amber-300 hover:bg-amber-500/25 transition-colors"
                title="Restart exited terminal"
              >
                <RotateCw className="w-3 h-3" />
                <span>Restart</span>
              </button>
            )}
          </div>
        )}
      </div>

      {/* Tab Content Body */}
      <div ref={workbenchBodyRef} className="flex-1 flex flex-col min-h-0 overflow-hidden">
        {resolvedTab === "control" && (
          <div className="flex-1 flex flex-col min-h-0 overflow-hidden">
            {/* Compact quick-launch / active-tabs awareness bar inside Control */}
            <div className="flex items-center gap-1.5 px-3 py-1.5 border-b border-gray-800/70 bg-gray-950/40 overflow-x-auto no-scrollbar flex-shrink-0">
              {waitingTerminals.length > 0 && (
                <button
                  type="button"
                  onClick={() => {
                    const first = waitingTerminals[0]
                    setActiveTerminalId(first.id)
                    openTerminalTab(first.id)
                  }}
                  className="flex items-center gap-1.5 px-2 py-0.5 rounded-full text-[11px] font-medium bg-amber-500/15 text-amber-300 border border-amber-500/40 hover:bg-amber-500/25 whitespace-nowrap flex-shrink-0"
                >
                  <span className="w-1.5 h-1.5 rounded-full bg-amber-400 animate-pulse" />
                  <span>
                    {waitingTerminals.length === 1
                      ? `${tabLabels.get(waitingTerminals[0].id)?.label || "Tab"} needs input`
                      : `${waitingTerminals.length} tabs need input`}
                  </span>
                </button>
              )}

              <button
                type="button"
                onClick={() => void handleLaunchTerminal("")}
                disabled={spawning || !defaultLaunchProject}
                className="flex items-center gap-1 px-2 py-0.5 rounded-full text-[11px] bg-gray-800/90 hover:bg-gray-700 text-gray-300 border border-gray-700/80 whitespace-nowrap flex-shrink-0 disabled:opacity-40"
              >
                <TerminalSquare className="w-3 h-3 text-gray-400" />
                <span>+ Shell</span>
              </button>

              {cliPresets.slice(0, 3).map((preset) => (
                <button
                  key={preset.id}
                  type="button"
                  onClick={() => void handleLaunchTerminal(preset.command)}
                  disabled={spawning || !defaultLaunchProject}
                  className="flex items-center gap-1 px-2 py-0.5 rounded-full text-[11px] bg-gray-800/90 hover:bg-gray-700 text-gray-300 border border-gray-700/80 whitespace-nowrap flex-shrink-0 disabled:opacity-40"
                  title={`Open ${preset.label} tab in ${defaultLaunchProject || "project"}`}
                >
                  <Bot className="w-3 h-3 text-purple-400" />
                  <span>+ {preset.label}</span>
                </button>
              ))}

              <button
                type="button"
                onClick={() => {
                  setViewingSessionId(null)
                  setWorkbenchTab("goals")
                }}
                className="flex items-center gap-1 px-2 py-0.5 rounded-full text-[11px] bg-gray-800/90 hover:bg-gray-700 text-gray-300 border border-gray-700/80 whitespace-nowrap flex-shrink-0"
              >
                <Target className="w-3 h-3 text-emerald-400" />
                <span>Goals</span>
              </button>
            </div>

            {/* Full-height persistent Project Control conversation stream */}
            <MobileChannelPanel
              inline
              hideHeader
              hideActions
              channelType="desktop"
              onOpenTerminal={(proj, tid) => {
                if (tid) {
                  setActiveTerminalId(tid)
                  openTerminalTab(tid)
                } else {
                  void handleLaunchTerminal("", proj || undefined)
                }
              }}
              onCreateTask={() => {
                setViewingSessionId(null)
                setWorkbenchTab("goals")
              }}
              onOpenBrowser={onOpenBrowser}
              onEditProject={onEditProject}
              onSystemSettings={onSystemSettings}
            />
          </div>
        )}

        {resolvedTab === "goals" && (
          <div className="flex-1 flex flex-col min-h-0 overflow-hidden">
            {viewingSessionId ? (
              <div className="flex-1 min-h-0 p-4">
                <SessionViewer
                  key={viewingSessionId}
                  sessionId={viewingSessionId}
                  onClose={closeSessionViewer}
                />
              </div>
            ) : (
              <div className="flex-1 overflow-y-auto min-h-0 p-4">
                <SessionsCard
                  onOpenTerminal={(tid) => {
                    setActiveTerminalId(tid)
                    openTerminalTab(tid)
                  }}
                />
              </div>
            )}
          </div>
        )}

        {activeTerminal && resolvedTab === `term:${activeTerminal.id}` && (
          <div className="flex-1 flex flex-col min-h-0 bg-[#1e1e2e] overflow-hidden">
            <TerminalView
              key={activeTerminal.id}
              sessionId={activeTerminal.id}
              project={activeTerminal.project}
              onSendReady={onTerminalSendReady}
              onRedrawReady={handleRedrawReady}
              className="flex-1 min-h-0"
            />
          </div>
        )}

        {activeLogPane && resolvedTab === `log:${activeLogPane.id}` && (
          <div className="flex-1 flex flex-col min-h-0 bg-[#11131a] overflow-hidden">
            <pre className="flex-1 overflow-auto p-3 text-xs font-mono text-gray-200 whitespace-pre-wrap break-words leading-relaxed select-text">
              {activeLogPane.content
                ? stripAnsi(activeLogPane.content)
                : "Waiting for log output…"}
            </pre>
          </div>
        )}
      </div>
    </div>
  )
}
