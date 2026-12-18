import { SessionErrors } from "@/components/session-errors"
import { HoldToTalk } from "@/components/hold-to-talk"
import { VoiceActionBanner } from "@/components/voice-action-banner"
import { useState, useSyncExternalStore } from "react"
import { ChevronDown, Columns2, Compass, Menu, Paperclip, Plus, Server, Target, Terminal } from "lucide-react"
import { useStateStore } from "@/stores/state-store"
import { useProjectStore } from "@/stores/project-store"
import { useUIStore } from "@/stores/ui-store"
import { ProcessesCard } from "@/features/mobile/processes-card"
import { ContextsCard } from "@/features/mobile/contexts-card"
import { BrowserCard } from "@/features/mobile/browser-card"
import { TerminalOverlay } from "@/features/mobile/terminal-overlay"
import { HamburgerSheet } from "@/features/mobile/hamburger-sheet"
import { ActivitySheet } from "@/features/mobile/activity-sheet"
import { UnifiedBrowserFullscreen } from "@/features/browser/unified-browser-panel"
import { AddProjectSheet } from "@/features/mobile/add-project-sheet"
import { PairedDevicesSheet } from "@/features/mobile/paired-devices-sheet"
import { ProjectSettingsModal } from "@/features/modals/project-settings"
import { SystemSettingsModal } from "@/features/modals/system-settings"
import { ChannelSettings } from "@/features/channels/channel-settings"
import { RecordingPlayer } from "@/features/browser/recording-player"
import { EmbeddedTerminal } from "@/features/terminal/embedded-terminal"
import { FloatingAgentPanel } from "@/features/browser/floating-agent-panel"
import { useChannelStore } from "@/stores/channel-store"
import { MobileChannelPanel } from "@/features/channels/mobile-channel-panel"
import { buildTerminalTabLabels, filterWorkstreamTerminals } from "@/features/workbench/workstream-workbench"
import { WorkspaceSelectorSheet } from "@/features/channels/mobile-workspace-selector"
import { ProjectCard } from "@/features/mobile/project-card"
import { ProcessLogOverlay } from "@/features/mobile/process-log-overlay"
import { Sheet } from "@/features/mobile/sheet"
import { POST } from "@/lib/api"
import { useTerminalStore } from "@/stores/terminal-store"
import { useTerminalPresetsStore } from "@/stores/terminal-presets-store"
import { GlobalTextInput } from "@/components/global-text-input"
import { useBrowserStore } from "@/stores/browser-store"
import { useWorkstreamVoice } from "@/hooks/use-workstream-voice"
import { useMountEffect } from "@/hooks/use-mount-effect"
import { WorkstreamGoalsWorkspace } from "@/features/sessions/sessions-hub"
import type { BrowserSession, Action } from "@/types"

const views = [
  { id: "chat", label: "Control", icon: Compass },
  { id: "goals", label: "Goals", icon: Target },
  { id: "services", label: "Services", icon: Server },
] as const
type KioskViewMode = typeof views[number]["id"] | "terminal"

const wideScreen = window.matchMedia("(min-width: 1024px)")
function subscribeWidth(update: () => void) {
  wideScreen.addEventListener("change", update)
  return () => wideScreen.removeEventListener("change", update)
}

export function KioskLayout() {
  const loadProjects = useProjectStore((s) => s.loadProjects)
  const loadCollections = useProjectStore((s) => s.loadCollections)
  const currentProject = useProjectStore((s) => s.currentProject)
  const currentCollection = useProjectStore((s) => s.currentCollection)
  const collections = useProjectStore((s) => s.collections)
  const connect = useStateStore((s) => s.connect)
  const disconnect = useStateStore((s) => s.disconnect)
  const connected = useStateStore((s) => s.connected)
  const serverState = useStateStore((s) => s.serverState)
  const serverVersion = useStateStore((s) => s.serverVersion)
  const displayVersion = serverVersion || __APP_VERSION__
  const versionMismatch = Boolean(serverVersion && serverVersion !== __APP_VERSION__)
  const terminals = useStateStore((s) => s.terminals)
  const processes = useStateStore((s) => s.actions)
  const toast = useUIStore((s) => s.toast)
  const needsAttentionCount = useUIStore((s) => s.needsAttentionCount)
  const workstreamSettingsOpen = useUIStore((s) => s.workstreamSettingsOpen)
  const setWorkstreamSettingsOpen = useUIStore((s) => s.setWorkstreamSettingsOpen)
  const [processLog, setProcessLog] = useState<{ id: string; name: string } | null>(null)
  const [contextOpen, setContextOpen] = useState(false)
  const wide = useSyncExternalStore(subscribeWidth, () => wideScreen.matches)
  const [viewMode, setViewModeState] = useState<KioskViewMode>(() => {
    const saved = localStorage.getItem("rdc_kiosk_view")
    if (saved === "preview") return "services"
    if (saved === "split" && localStorage.getItem("rdc_kiosk_side_panel") === "false") return "terminal"
    return saved === "goals" || saved === "services" || saved === "terminal" ? saved : "chat"
  })
  const [splitPreferred, setSplitPreferred] = useState(() =>
    localStorage.getItem("rdc_kiosk_split") === "true" ||
    (localStorage.getItem("rdc_kiosk_view") === "split" && localStorage.getItem("rdc_kiosk_side_panel") !== "false")
  )
  const split = wide && splitPreferred && viewMode !== "terminal"
  const showTerminal = split || viewMode === "terminal"

  const setViewMode = (mode: KioskViewMode) => {
    localStorage.setItem("rdc_kiosk_split", String(splitPreferred))
    localStorage.setItem("rdc_kiosk_view", mode)
    setViewModeState(mode)
  }

  const toggleSplit = () => {
    if (viewMode === "terminal") setViewMode("chat")
    localStorage.setItem("rdc_kiosk_split", String(!split))
    setSplitPreferred(!split)
  }

  const [projectSheetOpen, setProjectSheetOpen] = useState(false)
  const [hamburgerOpen, setHamburgerOpen] = useState(false)
  const [activityOpen, setActivityOpen] = useState(false)
  const [terminalOverlayId, setTerminalOverlayId] = useState<string | null>(null)
  const [browserFullscreen, setBrowserFullscreen] = useState(false)
  const [addProjectOpen, setAddProjectOpen] = useState(false)
  const [projectSettingsOpen, setProjectSettingsOpen] = useState(false)
  const [systemSettingsOpen, setSystemSettingsOpen] = useState(false)
  const [pairedDevicesOpen, setPairedDevicesOpen] = useState(false)
  const [browserUrlOpen, setBrowserUrlOpen] = useState(false)
  const [playingRecording, setPlayingRecording] = useState<string | null>(null)
  const [agentPickerOpen, setAgentPickerOpen] = useState(false)
  const browserActiveSession = useBrowserStore((s) => s.activeSession)

  const activeChannelId = useChannelStore((s) => s.activeChannelId)
  const terminalChannels = useStateStore((s) => s.terminalChannels)
  const spawnTerminal = useTerminalStore((s) => s.spawnTerminal)
  const openTerminal = async (project: string, terminalId?: string, command?: string) => {
    if (terminalId) {
      setTerminalOverlayId(terminalId)
      return
    }
    const name = project || currentProject
    if (!name) return toast("Select a project first", "warning")
    const session = await spawnTerminal(name, command, activeChannelId || undefined)
    if (session) setTerminalOverlayId(session.id)
    else toast("Failed to create terminal", "error")
  }

  const { voiceIndicator, submitTranscript } = useWorkstreamVoice({
    channel: "mobile",
    onOpenTerminal: openTerminal,
    onCreateTask: () => {
      setViewMode("goals")
      useUIStore.getState().setViewingSessionId(null)
    },
    onOpenBrowser: () => setBrowserUrlOpen(true),
    onOpenActivity: () => setActivityOpen(true),
    onOpenMenu: () => setHamburgerOpen(true),
    onEditProject: () => setProjectSettingsOpen(true),
    onSystemSettings: () => setSystemSettingsOpen(true),
    toast,
  })

  // On-mount setup (strictly no useEffect)
  useMountEffect(() => {
    loadProjects()
    loadCollections()
    useChannelStore.getState().loadChannels()
    useTerminalPresetsStore.getState().load()
    connect()

    return () => disconnect()
  })

  const channels = useChannelStore((s) => s.channels)
  const orchestratorRun = useChannelStore((s) =>
    s.activeChannelId ? s.orchestratorStatus[s.activeChannelId] : undefined
  )
  const isOrchestratorBusy =
    orchestratorRun?.status === "sending" || orchestratorRun?.status === "working"
  const activeChannel = channels.find((c) => c.id === activeChannelId)
  const workstreamTerminals = filterWorkstreamTerminals(terminals, activeChannel, activeChannelId, terminalChannels, currentProject)
  const labels = buildTerminalTabLabels(workstreamTerminals)
  const waiting = workstreamTerminals.filter((term) => term.waiting_for_input)
  const isHomebase = !activeChannelId || activeChannelId === "ch-system" || activeChannel?.type === "system"
  const channelTitle = isHomebase
    ? "HomeBase"
    : activeChannel
      ? activeChannel.name.replace(/^#/, "")
      : (!currentProject ? "HomeBase" : currentProject)
  const workstreamProjects = activeChannel?.project_names && activeChannel.project_names.length > 0
    ? activeChannel.project_names
    : (currentProject ? [currentProject] : [])
  const processesWithPorts = processes.filter(
    (p) => p.port && p.status === "running" && (workstreamProjects.length === 0 || workstreamProjects.includes(p.project))
  )
  const collectionName = collections.find((c) => c.id === currentCollection)?.name
  const presets = useTerminalPresetsStore((s) => s.presets)

  if (playingRecording) {
    return (
      <div className="h-app flex flex-col bg-gray-900 text-gray-100 overflow-hidden max-w-6xl mx-auto font-sans">
        <div className="flex items-center justify-between px-5 py-3 border-b border-gray-800 flex-shrink-0">
          <button
            className="text-sm font-semibold text-gray-300 hover:text-white flex items-center gap-1.5 min-h-[44px]"
            onClick={() => setPlayingRecording(null)}
          >
            ← Back
          </button>
          <span className="text-sm font-medium text-gray-400">Recording Playback</span>
          <div className="w-10" />
        </div>
        <div className="flex-1 min-h-0 p-4">
          <RecordingPlayer
            recordingId={playingRecording}
            onBack={() => setPlayingRecording(null)}
          />
        </div>
      </div>
    )
  }

  return (
    <div className="h-app flex flex-col bg-gray-900 text-gray-100 overflow-hidden font-sans select-none">
      {/* ── Single Clean Top Touch Header (Uncluttered, Large Tap Targets) ── */}
      <header className="flex flex-wrap items-center justify-between gap-2 px-3 py-2 border-b border-gray-800 flex-shrink-0 bg-gray-900/98 z-30 min-h-[54px]">
        {/* Left: Workstream Selector */}
        <button
          className="flex items-center gap-2 py-1.5 px-3 rounded-xl bg-gray-800/80 border border-gray-700/60 hover:bg-gray-750 transition-colors min-w-0 flex-1 max-w-[240px] min-h-[44px]"
          onClick={() => setProjectSheetOpen(true)}
          aria-label={`Select Workstream. Currently ${channelTitle}`}
        >
          {collectionName && !isHomebase && (
            <span className="text-xs uppercase font-bold tracking-wider text-blue-400 truncate max-w-[70px]">
              {collectionName}
            </span>
          )}
          <span className="text-sm font-bold text-gray-100 truncate">
            {channelTitle}
          </span>
          <ChevronDown className="w-4 h-4 text-gray-400 flex-shrink-0" />
        </button>

        <nav aria-label="Kiosk navigation" className="order-last flex w-full gap-1 rounded-xl bg-gray-950 p-1 lg:order-none lg:w-auto">
          {views.map(({ id, label, icon: Icon }) => (
            <button
              key={id}
              aria-pressed={viewMode === id}
              onClick={() => setViewMode(id)}
              className={`flex flex-1 min-h-11 items-center justify-center gap-1.5 rounded-lg px-2 lg:px-4 text-sm font-medium ${viewMode === id ? "bg-blue-600 text-white" : "text-gray-400 hover:bg-gray-800"}`}
            >
              <Icon className="h-4 w-4" />{label}
              {id === "chat" && isOrchestratorBusy && <span aria-label="Working" className="w-2 h-2 rounded-full bg-blue-300 animate-pulse" />}
              {id === "goals" && needsAttentionCount > 0 && (
                <span className="rounded-full bg-amber-400 px-1.5 text-xs text-black">{needsAttentionCount}</span>
              )}
            </button>
          ))}
        </nav>

        <div className="flex items-center gap-2">
          <SessionErrors />
          {viewMode !== "terminal" && (
            <HoldToTalk key={activeChannelId} transcript={voiceIndicator} onTranscript={submitTranscript} />
          )}

          <div
            className={`hidden md:flex items-center gap-1.5 px-2 py-1 rounded-lg border text-[11px] font-mono ${
              versionMismatch
                ? "border-amber-500/40 bg-amber-500/10 text-amber-300"
                : "border-gray-800 bg-gray-850 text-gray-400"
            }`}
            title={
              versionMismatch
                ? `UI v${__APP_VERSION__} · Server v${serverVersion} (restart server to sync)`
                : connected
                  ? `Connected to HomeBase (${serverState}) · v${displayVersion}`
                  : "Disconnected from HomeBase"
            }
          >
            <span
              className={`w-2 h-2 rounded-full ${connected ? "bg-emerald-500" : "bg-red-500"}`}
            />
            <span>v{displayVersion}</span>
          </div>

          <button
            className="relative w-11 h-11 rounded-xl flex items-center justify-center text-gray-300 hover:text-white hover:bg-gray-800 transition-colors"
            onClick={() => setHamburgerOpen(true)}
            title={versionMismatch ? `Menu (UI v${__APP_VERSION__} · Server v${serverVersion})` : "Menu"}
            aria-label="Menu"
          >
            <Menu className="w-5 h-5" />
            {versionMismatch && (
              <span className="absolute top-2 right-2 w-2 h-2 rounded-full bg-amber-400" />
            )}
          </button>
        </div>
      </header>

      <div className="flex shrink-0 items-center gap-2 border-b border-gray-800 bg-gray-950/60 px-3 py-1">
        <div className="flex flex-1 min-w-0 items-center gap-2 overflow-x-auto no-scrollbar">
          {!showTerminal && workstreamTerminals.map((term) => (
            <button
              key={term.id}
              onClick={() => setTerminalOverlayId(term.id)}
              className="flex min-h-10 shrink-0 items-center gap-2 rounded-lg px-3 text-xs font-medium text-gray-200 hover:bg-gray-800"
            >
              <span className={`h-2 w-2 rounded-full ${term.status === "error" ? "bg-red-500" : term.waiting_for_input ? "bg-amber-400" : term.status === "running" ? "bg-emerald-400" : "bg-gray-600"}`} />
              {labels.get(term.id)?.label}
              {term.status === "error" ? <span className="text-red-300">Error</span> : term.waiting_for_input && <span className="text-amber-300">Waiting</span>}
            </button>
          ))}
          {!showTerminal && currentProject && (
            <button onClick={() => setAgentPickerOpen(true)} className="flex min-h-10 shrink-0 items-center gap-1 rounded-lg px-3 text-xs text-blue-300 hover:bg-gray-800">
              <Plus className="h-4 w-4" /> New tab
            </button>
          )}
          {showTerminal && waiting.length > 0 && <span className="text-xs text-amber-300">{waiting.length} waiting for input</span>}
        </div>
        <button onClick={() => setContextOpen(true)} aria-label="Context" className="flex min-h-11 items-center gap-1.5 rounded-lg px-3 text-xs text-gray-300 hover:bg-gray-800">
          <Paperclip className="h-4 w-4" /><span className="hidden sm:inline">Context</span>
        </button>
        <button aria-pressed={viewMode === "terminal"} onClick={() => setViewMode("terminal")} className="flex min-h-11 items-center gap-1.5 rounded-lg px-3 text-xs text-gray-300 hover:bg-gray-800 aria-pressed:bg-blue-500/20 aria-pressed:text-blue-300">
          <Terminal className="h-4 w-4" />Terminal
        </button>
        {wide && (
          <button aria-pressed={split} onClick={toggleSplit} className="flex min-h-11 items-center gap-1.5 rounded-lg px-3 text-xs text-gray-300 hover:bg-gray-800 aria-pressed:bg-blue-500/20 aria-pressed:text-blue-300">
            <Columns2 className="h-4 w-4" />Split
          </button>
        )}
      </div>

      <main className={`flex-1 min-h-0 overflow-hidden ${split ? "grid grid-cols-[minmax(0,7fr)_minmax(0,5fr)] gap-2 p-2" : ""}`}>
        {showTerminal && (
          <div className="h-full flex flex-col min-h-0 min-w-0 overflow-hidden bg-gray-950">
            <EmbeddedTerminal onOpenContext={() => setContextOpen(true)} />
          </div>
        )}
        {viewMode === "chat" && (
          <div className="h-full flex flex-col min-h-0 min-w-0 overflow-hidden">
            <MobileChannelPanel
              inline
              hideHeader
              hideActions
              onOpenTerminal={openTerminal}
              onCreateTask={() => {
                setViewMode("goals")
                useUIStore.getState().setViewingSessionId(null)
              }}
              onOpenBrowser={() => setBrowserUrlOpen(true)}
              onOpenActivity={() => setActivityOpen(true)}
              onOpenMenu={() => setHamburgerOpen(true)}
              onEditProject={() => setProjectSettingsOpen(true)}
              onSystemSettings={() => setSystemSettingsOpen(true)}
            />
          </div>
        )}

        {/* Unified Services & Live Previews View */}
        {viewMode === "services" && (
          <div className={`h-full min-h-0 min-w-0 overflow-y-auto p-3 ${split ? "space-y-4" : "grid content-start gap-4 lg:grid-cols-2"}`}>
              <div className="space-y-3 min-w-0">
                {processesWithPorts.length > 0 && (
                  <div className="rounded-lg border border-purple-500/40 bg-purple-950/20 p-3 space-y-2">
                    <div className="flex items-center justify-between">
                      <span className="text-xs font-semibold text-purple-300">
                        Running Web Services ({processesWithPorts.length})
                      </span>
                    </div>
                    <div className="flex flex-wrap gap-2">
                      {processesWithPorts.map((p) => (
                        <button
                          key={p.id}
                          onClick={async () => {
                            try {
                              const params = new URLSearchParams({ target_url: `http://localhost:${p.port}` })
                              const session = await POST<BrowserSession>(`/browser/start?${params}`)
                              if (session) {
                                useBrowserStore.getState().setActiveSession(session)
                                setBrowserFullscreen(true)
                              }
                            } catch {
                              toast("Failed to launch preview", "error")
                            }
                          }}
                          className="px-3 py-1.5 rounded-lg bg-gray-800 hover:bg-gray-750 text-xs font-medium text-purple-200 border border-purple-500/30 flex items-center gap-2 min-h-[38px]"
                        >
                          <span className="w-2 h-2 rounded-full bg-emerald-400" />
                          <span>{p.name || p.id}</span>
                          <span className="text-purple-400 font-mono">:{p.port}</span>
                          <span className="text-purple-300">→</span>
                        </button>
                      ))}
                    </div>
                  </div>
                )}
                <ProcessesCard onLogs={(id, name) => setProcessLog({ id, name })} />
              </div>
            <div className="min-w-0">
              <div className="flex items-center justify-between pb-3 border-b border-gray-800 flex-shrink-0">
                <span className="text-xs font-semibold text-gray-300 uppercase tracking-wider">Browser &amp; previews</span>
                <button
                  onClick={() => setBrowserUrlOpen(true)}
                  className="px-3 py-1.5 rounded-lg bg-purple-600 hover:bg-purple-500 text-white text-xs font-semibold min-h-11"
                >
                  + Open URL
                </button>
              </div>
              <div className="flex-1 overflow-y-auto pt-3">
                <BrowserCard
                  onOpenSession={(session) => {
                    useBrowserStore.getState().setActiveSession({
                      id: session.session_id,
                      target_url: "",
                      status: "running",
                      viewer_url: session.viewer_url,
                    } as BrowserSession)
                    setBrowserFullscreen(true)
                  }}
                  onPlayRecording={(id) => setPlayingRecording(id)}
                />
              </div>
            </div>
          </div>
        )}

        {/* Focused Goals View (100% full width) */}
        {viewMode === "goals" && (
          <div className="h-full flex flex-col min-h-0 bg-gray-900 rounded-xl border border-gray-800 overflow-hidden">
            <WorkstreamGoalsWorkspace onOpenTerminal={(id) => setTerminalOverlayId(id)} />
          </div>
        )}
      </main>

      {/* Floating resume-preview pill */}
      {browserActiveSession && !browserFullscreen && (
        <button
          className="fixed bottom-20 right-6 z-40 flex items-center gap-2 px-4 py-2 rounded-full bg-purple-600 text-white text-sm shadow-xl font-medium"
          onClick={() => setBrowserFullscreen(true)}
        >
          <span className="w-2.5 h-2.5 rounded-full bg-green-400 animate-pulse" />
          Resume Live Preview
        </button>
      )}

      <VoiceActionBanner />

      {/* ── Modals & Overlays ── */}
      {terminalOverlayId && (
        <TerminalOverlay
          key={terminalOverlayId}
          sessionId={terminalOverlayId}
          onClose={() => setTerminalOverlayId(null)}
          onSwitch={(id) => setTerminalOverlayId(id)}
        />
      )}

      {projectSheetOpen && (
        <WorkspaceSelectorSheet
          position="top"
          onClose={() => setProjectSheetOpen(false)}
          onSelect={(channelId) => {
            const { channels: allChannels, selectChannel } = useChannelStore.getState()
            selectChannel(channelId)
            const ch = allChannels.find((c) => c.id === channelId)
            if (ch?.project_names?.[0]) {
              useProjectStore.getState().selectProject(ch.project_names[0])
            }
          }}
        />
      )}

      {hamburgerOpen && (
        <HamburgerSheet
          onClose={() => setHamburgerOpen(false)}
          onAddProject={() => { setHamburgerOpen(false); setAddProjectOpen(true) }}
          onCreateTask={() => {
            setHamburgerOpen(false)
            setViewMode("goals")
            useUIStore.getState().setViewingSessionId(null)
          }}
          onActivity={() => { setHamburgerOpen(false); setActivityOpen(true) }}
          onProjectSettings={() => { setHamburgerOpen(false); setProjectSettingsOpen(true) }}
          onWorkstreamSettings={() => { setHamburgerOpen(false); setWorkstreamSettingsOpen(true) }}
          onSystemSettings={() => { setHamburgerOpen(false); setSystemSettingsOpen(true) }}
          onPairedDevices={() => { setHamburgerOpen(false); setPairedDevicesOpen(true) }}
        />
      )}

      {processLog && <ProcessLogOverlay processId={processLog.id} processName={processLog.name} onClose={() => setProcessLog(null)} />}
      {contextOpen && (
        <Sheet title="Context" onClose={() => setContextOpen(false)}>
          <ProjectCard onEdit={() => { setContextOpen(false); setProjectSettingsOpen(true) }} />
          <ContextsCard defaultExpanded />
        </Sheet>
      )}
      {activityOpen && <ActivitySheet onClose={() => setActivityOpen(false)} />}
      {addProjectOpen && <AddProjectSheet onClose={() => setAddProjectOpen(false)} />}
      {pairedDevicesOpen && <PairedDevicesSheet onClose={() => setPairedDevicesOpen(false)} />}

      {browserUrlOpen && (
        <BrowserUrlSheet
          processesWithPorts={processesWithPorts}
          onClose={() => setBrowserUrlOpen(false)}
          onShared={(session) => {
            setBrowserUrlOpen(false)
            useBrowserStore.getState().setActiveSession(session)
            setBrowserFullscreen(true)
          }}
        />
      )}

      {agentPickerOpen && (
        <Sheet title="New Terminal" onClose={() => setAgentPickerOpen(false)}>
          <div className="space-y-2">
            {presets.map((preset) => (
              <button
                key={preset.id}
                className="w-full flex items-center gap-3 px-4 py-3 rounded-lg bg-gray-800 hover:bg-gray-750 text-left border border-gray-700/60 min-h-[48px] transition-colors"
                onClick={() => {
                  setAgentPickerOpen(false)
                  void openTerminal(currentProject || "", undefined, preset.command)
                }}
              >
                <span className="w-8 h-8 rounded-lg bg-gray-700 flex items-center justify-center text-sm font-mono font-bold text-gray-200">
                  {preset.icon || "💻"}
                </span>
                <div className="flex-1 min-w-0">
                  <div className="text-sm font-semibold text-gray-200">{preset.label}</div>
                  <div className="text-xs text-gray-400">{preset.description}</div>
                </div>
                <span className="text-xs text-gray-500 font-mono">{preset.command || "$SHELL"}</span>
              </button>
            ))}
          </div>
        </Sheet>
      )}

      {projectSettingsOpen && currentProject && (
        <ProjectSettingsModal
          projectName={currentProject}
          onClose={() => setProjectSettingsOpen(false)}
          fullPage
        />
      )}

      {systemSettingsOpen && (
        <SystemSettingsModal onClose={() => setSystemSettingsOpen(false)} />
      )}

      {workstreamSettingsOpen && activeChannel && (
        <ChannelSettings channelId={activeChannel.id} onClose={() => setWorkstreamSettingsOpen(false)} />
      )}

      {browserFullscreen && (
        <UnifiedBrowserFullscreen
          onClose={() => {
            setBrowserFullscreen(false)
            useUIStore.getState().setAgentPanelOpen(false)
          }}
          onPlayRecording={(id) => { setBrowserFullscreen(false); setPlayingRecording(id) }}
        />
      )}

      <FloatingAgentPanel channel="kiosk" />
      <GlobalTextInput />
    </div>
  )
}

function BrowserUrlSheet({
  processesWithPorts,
  onClose,
  onShared,
}: {
  processesWithPorts: Action[]
  onClose: () => void
  onShared: (session: BrowserSession) => void
}) {
  const [url, setUrl] = useState("")
  const [loading, setLoading] = useState(false)
  const toast = useUIStore((s) => s.toast)

  const handleShared = async (targetUrl?: string) => {
    const u = (targetUrl || url).trim()
    if (!u) return
    const fullUrl = u.startsWith("http") ? u : `http://${u}`
    setLoading(true)
    try {
      const params = new URLSearchParams({ target_url: fullUrl })
      const session = await POST<BrowserSession>(`/browser/start?${params}`)
      if (session) onShared(session)
    } catch {
      toast("Failed to start shared browser", "error")
    }
    setLoading(false)
  }

  return (
    <Sheet title="Open Browser" onClose={onClose} position="top">
      <div className="space-y-3 font-sans">
        <div className="flex gap-2">
          <input
            type="text"
            value={url}
            onChange={(e) => setUrl(e.target.value)}
            onKeyDown={(e) => { if (e.key === "Enter") handleShared() }}
            placeholder="localhost:3000 or any URL"
            className="flex-1 bg-gray-900 border border-gray-600 rounded px-3 py-2.5 text-sm text-gray-200 outline-none focus:border-blue-500 min-h-[44px]"
            autoFocus
          />
        </div>
        <button
          className="w-full py-2.5 text-sm font-semibold rounded-lg bg-purple-600 hover:bg-purple-500 text-white disabled:opacity-50 min-h-[44px] transition-colors"
          onClick={() => handleShared()}
          disabled={loading || !url.trim()}
        >
          {loading ? "Starting..." : "Open Shared Session"}
        </button>
        <p className="text-xs text-gray-400">
          Shared session — you and the agent see the same browser.
        </p>

        {processesWithPorts.length > 0 && (
          <div>
            <p className="text-xs text-gray-400 uppercase font-semibold mb-1.5">Running services</p>
            <div className="space-y-1.5">
              {processesWithPorts.map((p) => (
                <button
                  key={p.id}
                  className="w-full flex items-center gap-2 px-3 py-2.5 rounded-lg bg-gray-800 hover:bg-gray-750 text-left border border-gray-700/60 min-h-[44px] transition-colors"
                  onClick={() => handleShared(`http://localhost:${p.port}`)}
                >
                  <span className="w-2.5 h-2.5 rounded-full bg-emerald-400 flex-shrink-0" />
                  <span className="flex-1 text-sm font-medium text-gray-200 truncate">
                    {p.name || p.id}
                  </span>
                  <span className="text-sm font-mono text-purple-400">:{p.port}</span>
                </button>
              ))}
            </div>
          </div>
        )}
      </div>
    </Sheet>
  )
}
