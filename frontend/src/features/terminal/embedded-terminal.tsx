import { TerminalSelect } from "@/features/terminal/terminal-select"
import type { SelectionReader } from "@/features/terminal/read-terminal-log"
import { useState, useCallback, useRef } from "react"
import { stripAnsi } from "@/lib/utils"
import { useStateStore } from "@/stores/state-store"
import { useProjectStore } from "@/stores/project-store"
import { useTerminalStore } from "@/stores/terminal-store"
import { useChannelStore } from "@/stores/channel-store"
import { useUIStore } from "@/stores/ui-store"
import { useLogsStore } from "@/stores/logs-store"
import { useTerminalPresetsStore } from "@/stores/terminal-presets-store"
import { useMountEffect } from "@/hooks/use-mount-effect"
import { TerminalLogView, TerminalViewToggle } from "./terminal-log-view"
import { TerminalView, TerminalToolbar } from "./terminal-view"

import { buildTerminalTabLabels, filterWorkstreamTerminals } from "@/features/workbench/workstream-workbench"

export function EmbeddedTerminal({ onOpenContext }: { onOpenContext: () => void }) {
  const currentProject = useProjectStore((s) => s.currentProject)
  const terminals = useStateStore((s) => s.terminals)
  const terminalStore = useTerminalStore()
  const activeTerminalId = useTerminalStore((s) => s.activeTerminalId)
  const scopedTerminalIds = useTerminalStore((s) => s.scopedTerminalIds)
  const setActiveTerminalId = useTerminalStore((s) => s.setActiveTerminalId)
  const rememberTerminalForScope = useTerminalStore((s) => s.rememberTerminalForScope)
  const mode = useTerminalStore((s) => s.mode)
  const setMode = useTerminalStore((s) => s.setMode)
  const toast = useUIStore((s) => s.toast)
  const selectionRef = useRef<SelectionReader | null>(null)
  const readLogRef = useRef<(() => string) | null>(null)
  const [showLog, setShowLog] = useState(false)
  const [connected, setConnected] = useState(false)
  const redrawRef = useRef<(() => void) | null>(null)

  const setTerminalFocused = useTerminalStore((s) => s.setTerminalFocused)

  const handleRedrawReady = useCallback((redraw: () => void) => {
    redrawRef.current = redraw
  }, [])

  // Log panes from logsStore (shown as tabs alongside terminal tabs)
  const logPanes = useLogsStore((s) => s.panes)
  const activePaneId = useLogsStore((s) => s.activePaneId)
  const logsOpen = useLogsStore((s) => s.isOpen)
  const setActivePane = useLogsStore((s) => s.setActivePane)
  const closePane = useLogsStore((s) => s.closePane)
  const togglePause = useLogsStore((s) => s.togglePause)
  const refreshPane = useLogsStore((s) => s.refreshPane)
  const presets = useTerminalPresetsStore((s) => s.presets)
  const loadPresets = useTerminalPresetsStore((s) => s.load)

  // Channel-first terminal filtering: show terminals linked to active channel,
  // fall back to project-based filtering if no channel is active
  const activeChannelId = useChannelStore((s) => s.activeChannelId)
  const terminalChannels = useStateStore((s) => s.terminalChannels)

  // Terminal filtering: show terminals for the active workstream
  const activeChannel = useChannelStore((s) => s.channels.find((c) => c.id === s.activeChannelId))
  const scopeKey = activeChannelId
    ? `channel:${activeChannelId}`
    : currentProject
      ? `project:${currentProject}`
      : "global"

  const projectTerminals = filterWorkstreamTerminals(terminals, activeChannel, activeChannelId, terminalChannels, currentProject)
  const tabLabels = buildTerminalTabLabels(projectTerminals)

  // Active tab: either a terminal id or a log pane id
  const [activeTab, setActiveTab] = useState<string | null>(null)

  useMountEffect(() => {
    loadPresets()
  })

  const [prevLogsOpen, setPrevLogsOpen] = useState(logsOpen)
  const [prevActivePaneId, setPrevActivePaneId] = useState(activePaneId)
  if (logsOpen !== prevLogsOpen || activePaneId !== prevActivePaneId) {
    setPrevLogsOpen(logsOpen)
    setPrevActivePaneId(activePaneId)
    if (logsOpen && activePaneId) {
      setActiveTab(`log:${activePaneId}`)
    }
  }

  const scopedTerminalId = scopedTerminalIds[scopeKey] || null

  // Auto-select: if activeTerminalId is set and valid, use it.
  // Otherwise fall back to first terminal.
  const resolvedTerminalId =
    projectTerminals.find((t) => t.id === scopedTerminalId)?.id ||
    projectTerminals.find((t) => t.id === activeTerminalId)?.id ||
    projectTerminals[0]?.id ||
    null

  // Determine what's actually shown
  const isLogTab = activeTab?.startsWith("log:")
  const activeLogPaneId = isLogTab ? activeTab!.slice(4) : null
  const activeLogPane = activeLogPaneId
    ? logPanes.find((p) => p.id === activeLogPaneId)
    : null
  const showingTerminalId = isLogTab ? null : (activeTab || resolvedTerminalId)
  const showingTerminal = showingTerminalId
    ? projectTerminals.find((t) => t.id === showingTerminalId)
    : null

  const handleSpawn = useCallback(
    async (command?: string) => {
      if (!currentProject) {
        toast("Select a project first", "warning")
        return
      }
      const session = await terminalStore.spawnTerminal(currentProject, command, activeChannelId || undefined)
      if (session) {
        toast("Terminal started", "success")
        setMode("embedded")
        setActiveTerminalId(session.id)
        rememberTerminalForScope(scopeKey, session.id)
        setActiveTab(null)
      } else {
        toast("Failed to start terminal", "error")
      }
    },
    [currentProject, activeChannelId, terminalStore, toast, setMode, setActiveTerminalId, rememberTerminalForScope, scopeKey]
  )

  const handleRestart = async () => {
    if (!showingTerminalId) return
    const session = await terminalStore.restartTerminal(showingTerminalId)
    if (session) toast("Terminal restarted", "success")
    else toast("Failed to restart", "error")
  }

  const handleKill = async () => {
    if (!showingTerminalId) return
    if (
      !window.confirm(
        "Close and kill this terminal? Any running session will be terminated.",
      )
    ) {
      return
    }
    await terminalStore.killTerminal(showingTerminalId)
    setMode("embedded")
    // Switch to next terminal if available
    const remaining = projectTerminals.filter((t) => t.id !== showingTerminalId)
    if (remaining.length > 0) {
      setActiveTerminalId(remaining[0].id)
      rememberTerminalForScope(scopeKey, remaining[0].id)
      setActiveTab(null)
    } else {
      rememberTerminalForScope(scopeKey, null)
    }
    toast("Terminal killed", "success")
  }

  // No project selected and no terminals anywhere
  if (!currentProject && projectTerminals.length === 0 && logPanes.length === 0) {
    return (
      <div className="flex-1 flex items-center justify-center bg-gray-900 rounded-lg min-h-0">
        <p className="text-gray-500 text-sm">Select a project to open a terminal</p>
      </div>
    )
  }

  // No terminals and no log panes — show new session prompt
  if (projectTerminals.length === 0 && logPanes.length === 0) {
    return (
      <div className="flex-1 flex items-center justify-center bg-gray-900 rounded-lg min-h-0">
        <div className="text-center space-y-3">
          <p className="text-gray-400 text-sm">No active terminal for {currentProject}</p>
          <AgentLauncher presets={presets} onSelect={handleSpawn} />
        </div>
      </div>
    )
  }

  // Minimized
  if (mode === "minimized" && !isLogTab) {
    return (
      <div className="flex-1 flex items-center justify-center bg-gray-900 rounded-lg min-h-0">
        <div className="text-center space-y-2">
          <p className="text-gray-500 text-sm">Terminal minimized</p>
          <button
            className="px-3 py-1.5 text-xs rounded bg-gray-600 hover:bg-gray-500 text-white"
            onClick={() => setMode("embedded")}
          >
            Restore
          </button>
        </div>
      </div>
    )
  }

  const isWaiting = showingTerminal?.waiting_for_input
  const isTerminalStopped = showingTerminal && (showingTerminal.status === "stopped" || showingTerminal.status === "error")

  const terminalContent = showingTerminalId ? (
    <>
      <TerminalToolbar
        project={showingTerminal?.project || currentProject || ""}
        sessionId={showingTerminalId}
        connected={connected}
        onRestart={handleRestart}
        onDisconnect={() => setMode("minimized")}
        onKill={handleKill}
        onOpenContext={onOpenContext}
        onReset={showLog ? undefined : () => redrawRef.current?.()}
        mode={mode}
        onModeChange={setMode}
      >
        <TerminalViewToggle showLog={showLog} onChange={setShowLog} />
        {!showLog && <TerminalSelect key={showingTerminalId} reader={selectionRef}
          className="btn-touch min-h-11 rounded-lg bg-gray-700 px-3 text-sm text-gray-200"
        />}
      </TerminalToolbar>
      {isWaiting && (
        <div className="px-3 py-1 bg-yellow-900/60 flex items-center gap-2 flex-shrink-0">
          <span className="w-2 h-2 rounded-full bg-yellow-400 animate-pulse" />
          <span className="text-xs text-yellow-300">Waiting for input</span>
        </div>
      )}
      <div
        className={showLog ? "hidden" : "flex-1 min-h-0 relative"}
        onPointerDown={() => setTerminalFocused(true)}
      >
        {/* Always render TerminalView to show buffered output */}
        <TerminalView
          selectionRef={selectionRef}
          readLogRef={readLogRef}
          key={showingTerminalId}
          sessionId={showingTerminalId}
          project={showingTerminal?.project || currentProject || ""}
          touchInput={!isTerminalStopped}
          onDisconnect={() => setConnected(false)}
          onSendReady={() => setConnected(true)}
          onRedrawReady={handleRedrawReady}
        />
        {/* Overlay for stopped terminals */}
        {isTerminalStopped && (
          <div className="absolute bottom-0 left-0 right-0 flex items-center justify-center gap-3 py-3 bg-gradient-to-t from-gray-900 via-gray-900/95 to-transparent">
            <span className="text-gray-400 text-sm">Session ended</span>
            <button
              className="px-3 py-1.5 text-sm rounded bg-blue-600 hover:bg-blue-700 text-white"
              onClick={handleRestart}
            >
              Restart
            </button>
            <button
              className="px-3 py-1.5 text-sm rounded bg-gray-700 hover:bg-gray-600 text-gray-300"
              onClick={handleKill}
            >
              Remove
            </button>
          </div>
        )}
      </div>
      {showLog && <TerminalLogView readLogRef={readLogRef} key={showingTerminalId} sessionId={showingTerminalId} />}
    </>
  ) : null

  const logContent = activeLogPane ? (
    <div className="flex-1 min-h-0 flex flex-col">
      <div className="flex items-center gap-2 px-3 py-1.5 bg-gray-700/50 flex-shrink-0">
        <span className="text-xs text-gray-400 flex-1 truncate">{activeLogPane.title}</span>
        <button
          className={`px-1.5 py-0.5 text-[10px] rounded ${
            activeLogPane.paused ? "bg-yellow-600 text-white" : "bg-gray-600 text-gray-300"
          }`}
          onClick={() => togglePause(activeLogPane.id)}
        >
          {activeLogPane.paused ? ">" : "||"}
        </button>
        <button
          className="px-1.5 py-0.5 text-[10px] rounded bg-gray-600 text-gray-300 hover:bg-gray-500"
          onClick={() => refreshPane(activeLogPane.id)}
        >
          refresh
        </button>
      </div>
      <LogContent pane={activeLogPane} />
    </div>
  ) : null

  // Tab bar showing terminal tabs + log tabs
  // The launcher button is outside the scroll area so its dropdown isn't clipped
  const tabBar = (projectTerminals.length > 0 || logPanes.length > 0) ? (
    <div className="flex items-center bg-gray-800 flex-shrink-0">
      <div className="flex items-center px-2 py-1 gap-0.5 overflow-x-auto flex-1 min-w-0">
        {projectTerminals.map((t) => {
          const isActive = !isLogTab && (showingTerminalId === t.id)
          const isStopped = t.status === "stopped" || t.status === "error"
          const dotColor = t.status === "error" ? "bg-red-500" : t.waiting_for_input
            ? "bg-yellow-400 animate-pulse"
            : isStopped
              ? "bg-gray-500"
              : "bg-green-400"
          const label = tabLabels.get(t.id)?.label || "Terminal"
          return (
            <button
              key={t.id}
              className={`flex items-center gap-1.5 px-2.5 py-1 text-xs rounded whitespace-nowrap ${
                isActive ? "bg-gray-700 text-white" : isStopped ? "text-gray-500 hover:text-gray-300" : "text-gray-400 hover:text-gray-200"
              }`}
              onClick={() => {
                setActiveTerminalId(t.id)
                rememberTerminalForScope(scopeKey, t.id)
                setActiveTab(null)
              }}
            >
              <span className={`w-1.5 h-1.5 rounded-full flex-shrink-0 ${dotColor}`} />
              {label}
              {isStopped && <span className="text-[10px] text-gray-400">({t.status})</span>}
            </button>
          )
        })}
        {logPanes.map((pane) => {
          const isActive = activeTab === `log:${pane.id}`
          return (
            <button
              key={pane.id}
              className={`flex items-center gap-1.5 px-2.5 py-1 text-xs rounded whitespace-nowrap ${
                isActive ? "bg-gray-700 text-white" : "text-gray-400 hover:text-gray-200"
              }`}
              onClick={() => {
                setActiveTab(`log:${pane.id}`)
                setActivePane(pane.id)
              }}
            >
              <span className={`w-1.5 h-1.5 rounded-full flex-shrink-0 ${
                pane.type === "process-log" ? "bg-green-400"
                  : pane.type === "system-log" ? "bg-yellow-400"
                  : "bg-blue-400"
              }`} />
              {pane.title}
              {pane.paused && <span className="text-yellow-400 text-[10px]">||</span>}
              <span
                className="ml-0.5 text-gray-500 hover:text-red-400"
                onClick={(e) => {
                  e.stopPropagation()
                  closePane(pane.id)
                  if (activeTab === `log:${pane.id}`) setActiveTab(null)
                }}
              >
                x
              </span>
            </button>
          )
        })}
      </div>
      <AgentLauncherButton presets={presets} onSelect={handleSpawn} />
    </div>
  ) : null

  // Keep TerminalView in a stable, keyed React position across embedded/
  // fullscreen toggles so xterm + its WebSocket aren't remounted (which
  // would otherwise wipe scrollback and reconnect the PTY).
  const isFullscreen = mode === "fullscreen" && !isLogTab

  return (
    <>
      {isFullscreen && (
        <div key="fullscreen-placeholder" className="flex-1 flex items-center justify-center bg-gray-900 rounded-lg min-h-0">
          <p className="text-gray-500 text-sm">Terminal in fullscreen mode</p>
        </div>
      )}
      <div
        key="terminal-body"
        className={isFullscreen
          ? "fixed inset-0 h-app z-[100] bg-gray-900 flex flex-col"
          : "flex-1 flex flex-col min-h-0 rounded-lg overflow-hidden"}
      >
        {isFullscreen ? null : tabBar}
        {isLogTab ? logContent : terminalContent}
      </div>
    </>
  )
}

// --- Agent Launcher (empty state — larger buttons) ---

function AgentLauncher({
  onSelect,
}: {
  presets?: { id: string; label: string; command: string; icon: string; description: string }[]
  onSelect: (command?: string) => void
}) {
  const openGoals = () => {
    const ui = useUIStore.getState()
    if (ui.layout === "desktop") {
      ui.setWorkspaceMode("goals")
    } else {
      ui.setSessionsHubOpen(true)
    }
  }

  return (
    <div className="flex flex-wrap gap-2.5 justify-center">
      <button
        className="flex items-center gap-2 px-4 py-2 text-sm font-medium rounded-lg bg-blue-600 hover:bg-blue-500 text-white shadow"
        onClick={openGoals}
      >
        + Start a Goal Loop
      </button>
      <button
        className="flex items-center gap-2 px-3.5 py-2 text-sm font-mono rounded-lg bg-gray-800 hover:bg-gray-700 text-gray-300 border border-gray-700"
        onClick={() => onSelect("")}
        title="Open a plain interactive login shell"
      >
        &gt;_ Open Raw Shell
      </button>
    </div>
  )
}

// --- Terminal Tab Bar "+" Button ---

function AgentLauncherButton({
  onSelect,
}: {
  presets?: { id: string; label: string; command: string; icon: string; description: string }[]
  onSelect: (command?: string) => void
}) {
  return (
    <div className="flex items-center gap-1 pr-1 flex-shrink-0">
      <button
        className="px-2.5 py-1 text-xs font-mono text-gray-300 hover:text-white hover:bg-gray-700 rounded"
        onClick={() => onSelect("")}
        title="Open new raw shell terminal"
      >
        + Shell
      </button>
    </div>
  )
}

// --- Log content viewer ---

function LogContent({ pane }: { pane: { id: string; content: string; paused: boolean } }) {

  const scrollToEnd = useCallback((element: HTMLPreElement | null) => {
    if (element && pane.content && !pane.paused) element.scrollTop = element.scrollHeight
  }, [pane.content, pane.paused])

  return (
    <pre
      ref={scrollToEnd}
      className="terminal-log flex-1 text-xs font-mono text-gray-300 whitespace-pre-wrap overflow-auto p-3"
    >
      {stripAnsi(pane.content) || "No output."}
    </pre>
  )
}

