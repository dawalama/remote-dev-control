import { useState, useRef } from "react"
import { Bot, ChevronDown, Compass, Menu, Mic, Plus, Server, Target, TerminalSquare } from "lucide-react"
import { useStateStore } from "@/stores/state-store"
import { useProjectStore } from "@/stores/project-store"
import { useUIStore } from "@/stores/ui-store"
import { AttentionCard } from "@/features/mobile/attention-card"
import { TerminalsCard } from "@/features/mobile/terminals-card"
import { ProcessesCard } from "@/features/mobile/processes-card"
import { ContextsCard } from "@/features/mobile/contexts-card"
import { BrowserCard } from "@/features/mobile/browser-card"
import { GlobalTextInput } from "@/components/global-text-input"
import { useBrowserStore } from "@/stores/browser-store"
import { TerminalOverlay } from "@/features/mobile/terminal-overlay"
import { HamburgerSheet } from "@/features/mobile/hamburger-sheet"
import { CreateTaskSheet } from "@/features/mobile/create-task-sheet"
import { ActivitySheet } from "@/features/mobile/activity-sheet"
import { UnifiedBrowserFullscreen } from "@/features/browser/unified-browser-panel"
import { AddProjectSheet } from "@/features/mobile/add-project-sheet"
import { ProcessLogOverlay } from "@/features/mobile/process-log-overlay"
import { PairedDevicesSheet } from "@/features/mobile/paired-devices-sheet"
import { ProjectSettingsModal } from "@/features/modals/project-settings"
import { SystemSettingsModal } from "@/features/modals/system-settings"
import { ChannelSettings } from "@/features/channels/channel-settings"
import { CollectionsManagerModal } from "@/features/modals/collections-manager"
import { RecordingPlayer } from "@/features/browser/recording-player"
import { FloatingAgentPanel } from "@/features/browser/floating-agent-panel"
import { useChannelStore } from "@/stores/channel-store"
import { MobileChannelPanel } from "@/features/channels/mobile-channel-panel"
import { isActivityLogMessage } from "@/features/channels/message-filter"
import { WorkspaceSelectorSheet } from "@/features/channels/mobile-workspace-selector"
import { SessionsCard } from "@/features/sessions/sessions-card"
import { SessionViewer } from "@/features/sessions/session-viewer"
import {
  buildTerminalTabLabels,
  describeTerminalTab,
  filterWorkstreamTerminals,
} from "@/features/workbench/workstream-workbench"
import { Sheet } from "@/features/mobile/sheet"
import { POST } from "@/lib/api"
import { useTerminalPresetsStore } from "@/stores/terminal-presets-store"
import { useWorkstreamVoice } from "@/hooks/use-workstream-voice"
import { usePushToTalk } from "@/hooks/use-push-to-talk"
import { VoiceActionBanner } from "@/components/voice-action-banner"
import { useMountEffect } from "@/hooks/use-mount-effect"
import type { BrowserSession, Action } from "@/types"

export type MobileNavTab = "chat" | "services" | "goals"

export function MobileLayout() {
  const layout = useUIStore((s) => s.layout)
  const maxW = layout === "kiosk" ? "max-w-2xl" : "max-w-lg"
  const loadProjects = useProjectStore((s) => s.loadProjects)
  const loadCollections = useProjectStore((s) => s.loadCollections)
  const currentProject = useProjectStore((s) => s.currentProject)
  const connect = useStateStore((s) => s.connect)
  const disconnect = useStateStore((s) => s.disconnect)
  const connected = useStateStore((s) => s.connected)
  const serverState = useStateStore((s) => s.serverState)
  const serverVersion = useStateStore((s) => s.serverVersion)
  const versionMismatch = Boolean(serverVersion && serverVersion !== __APP_VERSION__)
  const terminals = useStateStore((s) => s.terminals)
  const terminalChannels = useStateStore((s) => s.terminalChannels)
  const processes = useStateStore((s) => s.actions)
  const toast = useUIStore((s) => s.toast)
  const needsAttentionCount = useUIStore((s) => s.needsAttentionCount)
  const viewingSessionId = useUIStore((s) => s.viewingSessionId)
  const closeSessionViewer = useUIStore((s) => s.closeSessionViewer)
  const workstreamSettingsOpen = useUIStore((s) => s.workstreamSettingsOpen)
  const setWorkstreamSettingsOpen = useUIStore((s) => s.setWorkstreamSettingsOpen)

  // Navigation tab state — Control-first default matching Desktop, persisted per device
  const [activeTab, setActiveTabState] = useState<MobileNavTab>(() => {
    const saved = typeof window !== "undefined" ? localStorage.getItem("rdc_mobile_tab") : null
    if (saved === "goals" || saved === "chat" || saved === "services") {
      return saved
    }
    return "chat"
  })
  const setActiveTab = (tab: MobileNavTab) => {
    localStorage.setItem("rdc_mobile_tab", tab)
    setActiveTabState(tab)
  }

  // Overlays and sheets
  const [workspaceSelectorOpen, setWorkspaceSelectorOpen] = useState(false)
  const [hamburgerOpen, setHamburgerOpen] = useState(false)
  const [createTaskOpen, setCreateTaskOpen] = useState(false)
  const [activityOpen, setActivityOpen] = useState(false)
  const [terminalOverlayId, setTerminalOverlayId] = useState<string | null>(null)
  const [browserFullscreen, setBrowserFullscreen] = useState(false)
  const browserActiveSession = useBrowserStore((s) => s.activeSession)
  const [addProjectOpen, setAddProjectOpen] = useState(false)
  const [projectSettingsOpen, setProjectSettingsOpen] = useState(false)
  const [systemSettingsOpen, setSystemSettingsOpen] = useState(false)
  const [collectionsOpen, setCollectionsOpen] = useState(false)
  const [processLog, setProcessLog] = useState<{ id: string; name: string } | null>(null)
  const [pairedDevicesOpen, setPairedDevicesOpen] = useState(false)
  const [browserUrlOpen, setBrowserUrlOpen] = useState(false)
  const [playingRecording, setPlayingRecording] = useState<string | null>(null)
  const [terminalsSheetOpen, setTerminalsSheetOpen] = useState(false)
  const [contextsSheetOpen, setContextsSheetOpen] = useState(false)

  // Presets and Channels
  const presets = useTerminalPresetsStore((s) => s.presets)
  const loadPresets = useTerminalPresetsStore((s) => s.load)
  const loadChannels = useChannelStore((s) => s.loadChannels)
  const selectChannel = useChannelStore((s) => s.selectChannel)
  const channels = useChannelStore((s) => s.channels)
  const activeChannelId = useChannelStore((s) => s.activeChannelId)
  const messages = useChannelStore((s) => s.messages)
  const orchestratorRun = useChannelStore((s) =>
    s.activeChannelId ? s.orchestratorStatus[s.activeChannelId] : undefined
  )
  const isOrchestratorBusy =
    orchestratorRun?.status === "sending" || orchestratorRun?.status === "working"
  const chatMessageCount = messages.filter((m) => !isActivityLogMessage(m)).length

  // Voice integration (Hold-to-Talk via MediaRecorder + /stt/transcribe)
  const terminalSendRef = useRef<((data: string) => void) | null>(null)
  const { indicatorRef, submitTranscript, cleanup: voiceCleanup } = useWorkstreamVoice({
    channel: "mobile",
    terminalSendRef,
    onOpenTerminal: async (project, terminalId) => {
      if (terminalId) {
        setTerminalOverlayId(terminalId)
        return
      }
      const proj = project || currentProject
      if (!proj) { toast("Select a project first", "warning"); return }
      try {
        const activeChId = useChannelStore.getState().activeChannelId
        let url = `/terminals?project=${encodeURIComponent(proj)}&command=`
        if (activeChId) url += `&channel_id=${encodeURIComponent(activeChId)}`
        const session = await POST<{ id: string }>(url)
        if (session?.id) setTerminalOverlayId(session.id)
      } catch { toast("Failed to create terminal", "error") }
    },
    onCreateTask: () => setCreateTaskOpen(true),
    onOpenBrowser: () => setBrowserUrlOpen(true),
    onOpenActivity: () => setActivityOpen(true),
    onOpenMenu: () => setHamburgerOpen(true),
    onEditProject: () => setProjectSettingsOpen(true),
    onSystemSettings: () => setSystemSettingsOpen(true),
    toast,
  })
  const ptt = usePushToTalk({
    onTranscript: (text) => {
      submitTranscript(text)
    },
    onNotice: (msg, level) => toast(msg, level),
  })
  const [voiceIndicator, setVoiceIndicator] = useState("")

  // On-mount setup (strictly no useEffect)
  useMountEffect(() => {
    loadProjects()
    loadCollections()
    loadPresets()
    loadChannels()
    connect()

    // Poll voice transcription indicator on animation frames
    let raf: number
    let lastIndicator = ""
    const poll = () => {
      if (indicatorRef.current !== lastIndicator) {
        lastIndicator = indicatorRef.current
        setVoiceIndicator(lastIndicator)
      }
      raf = requestAnimationFrame(poll)
    }
    raf = requestAnimationFrame(poll)

    return () => {
      cancelAnimationFrame(raf)
      disconnect()
      voiceCleanup()
    }
  })

  // Attention & Status computation
  const attentionTerminals = terminals.filter((t) => t.waiting_for_input)
  const processesWithPorts = processes.filter(
    (p) => p.port && p.status === "running" && (!currentProject || p.project === currentProject)
  )
  const currentChannel = channels.find((c) => c.id === activeChannelId)
  const isHomebase = !activeChannelId || activeChannelId === "ch-system" || currentChannel?.type === "system"
  const channelTitle = isHomebase
    ? "HomeBase"
    : currentChannel
      ? currentChannel.name.replace(/^#/, "")
      : (!currentProject ? "HomeBase" : currentProject)
  const workstreamTerminals = filterWorkstreamTerminals(
    terminals,
    currentChannel,
    activeChannelId,
    terminalChannels,
    currentProject,
  )
  const mobileTabLabels = buildTerminalTabLabels(workstreamTerminals)

  const handleSpawnTerminal = async (command?: string) => {
    const targetProject = currentProject || currentChannel?.project_names?.[0]
    if (!targetProject) {
      toast("Select a project first", "warning")
      return
    }
    try {
      let url = `/terminals?project=${encodeURIComponent(targetProject)}`
      if (command !== undefined) {
        url += `&command=${encodeURIComponent(command)}`
      }
      const activeChId = useChannelStore.getState().activeChannelId
      if (activeChId) {
        url += `&channel_id=${encodeURIComponent(activeChId)}`
      }
      const cols = Math.max(36, Math.floor((window.innerWidth - 20) / 7.85))
      const rows = Math.max(16, Math.floor((window.innerHeight - 130) / 15.8))
      url += `&cols=${cols}&rows=${rows}`
      const session = await POST<{ id: string }>(url)
      if (session?.id) setTerminalOverlayId(session.id)
    } catch {
      toast("Failed to create terminal", "error")
    }
  }

  // Fullscreen recording playback overlay
  if (playingRecording) {
    return (
      <div className={`h-app flex flex-col bg-gray-900 text-gray-100 overflow-hidden ${maxW} mx-auto`}>
        <div className="flex items-center justify-between px-4 py-2.5 border-b border-gray-800 flex-shrink-0">
          <button
            className="text-sm text-gray-300 hover:text-white flex items-center gap-1 font-medium min-h-[44px]"
            onClick={() => setPlayingRecording(null)}
          >
            ← Back
          </button>
          <span className="text-xs text-gray-400">Recording Playback</span>
          <div className="w-8" />
        </div>
        <div className="flex-1 min-h-0 p-3">
          <RecordingPlayer
            recordingId={playingRecording}
            onBack={() => setPlayingRecording(null)}
          />
        </div>
      </div>
    )
  }

  return (
    <div className={`h-app flex flex-col bg-gray-900 text-gray-100 overflow-hidden ${maxW} mx-auto font-sans select-none`}>
      {/* ── Ultra-Slim Top Bar (38px, borderless workstream trigger + mode toggle) ── */}
      <header className="flex items-center justify-between gap-2 px-3 py-1 border-b border-gray-800/80 flex-shrink-0 bg-gray-900/95 backdrop-blur z-30 min-h-[38px]">
        {/* Left: Compact Borderless Workstream Trigger + Connection Dot */}
        <button
          type="button"
          className="flex items-center gap-1.5 py-1 pr-1.5 -ml-1 pl-1 rounded-md hover:bg-gray-800/70 transition-colors min-w-0 max-w-[190px]"
          onClick={() => setWorkspaceSelectorOpen(true)}
          aria-label={`Select Workstream. Currently ${channelTitle}`}
          title={connected ? `Connected (${serverState}) — tap to switch workstream` : "Disconnected — tap to switch workstream"}
        >
          <span
            className={`w-2 h-2 rounded-full flex-shrink-0 ${connected ? "bg-emerald-500" : "bg-red-500"}`}
          />
          <span className="text-xs font-semibold text-gray-100 truncate">
            {isHomebase ? "HomeBase" : `#${channelTitle}`}
          </span>
          <ChevronDown className="w-3.5 h-3.5 text-gray-500 flex-shrink-0" />
        </button>

        {/* Right: Preview + Menu */}
        <div className="flex items-center gap-1 flex-shrink-0">
          {browserActiveSession && !browserFullscreen && (
            <button
              className="flex items-center gap-1 px-2 py-0.5 rounded-full bg-purple-600 text-white text-[11px] font-medium shadow-sm animate-pulse min-h-[26px]"
              onClick={() => setBrowserFullscreen(true)}
              aria-label="Resume Live Preview"
            >
              <span className="w-1.5 h-1.5 rounded-full bg-green-400" />
              Preview
            </button>
          )}

          <button
            className="relative w-7 h-7 rounded-md flex items-center justify-center text-gray-400 hover:text-gray-100 hover:bg-gray-800 transition-colors"
            onClick={() => setHamburgerOpen(true)}
            aria-label="Open Settings and Menu"
            title={versionMismatch ? `Menu (UI v${__APP_VERSION__} · Server v${serverVersion})` : "Menu"}
          >
            <Menu className="w-4 h-4" />
            {versionMismatch && (
              <span className="absolute top-1 right-1 w-1.5 h-1.5 rounded-full bg-amber-400" />
            )}
          </button>
        </div>
      </header>

      {/* 2-second cancellable voice action banner */}
      <VoiceActionBanner />

      {/* Floating voice transcription indicator */}
      {voiceIndicator && ptt.status === "idle" && (
        <div className="fixed top-14 left-1/2 -translate-x-1/2 z-[100] max-w-sm px-4 py-2 rounded-full bg-gray-850/95 border border-blue-500/50 shadow-xl backdrop-blur-md">
          <div className="flex items-center gap-2">
            <span className="w-2 h-2 rounded-full flex-shrink-0 bg-blue-500" />
            <span className="text-xs text-gray-200 truncate">{voiceIndicator}</span>
          </div>
        </div>
      )}

      {/* Hold-to-Talk active recording / transcribing pill */}
      {ptt.status !== "idle" && (
        <div className="fixed bottom-16 left-1/2 -translate-x-1/2 z-[110] px-4 py-2 rounded-full bg-gray-900/95 border border-gray-700 shadow-2xl backdrop-blur-md pointer-events-none">
          <div className="flex items-center gap-2 text-xs font-medium">
            {ptt.status === "recording" ? (
              <>
                <span className={`w-2 h-2 rounded-full ${ptt.cancelling ? "bg-amber-400" : "bg-red-500 animate-pulse"}`} />
                <span className={ptt.cancelling ? "text-amber-300" : "text-gray-100"}>
                  {ptt.cancelling
                    ? "Release to cancel"
                    : `Listening · ${(ptt.durationMs / 1000).toFixed(1)}s · ← Slide to cancel`}
                </span>
              </>
            ) : (
              <>
                <span className="w-2 h-2 rounded-full bg-blue-400 animate-ping" />
                <span className="text-blue-200">Transcribing…</span>
              </>
            )}
          </div>
        </div>
      )}

      {/* ── Live Tabs Pill Strip (Shell / Claude / Codex / agy tabs + quick launch) ── */}
      {(workstreamTerminals.length > 0 || !isHomebase) && (
        <div className="flex items-center gap-1.5 px-3 py-1 border-b border-gray-800/70 bg-gray-950/60 overflow-x-auto no-scrollbar flex-shrink-0">
          {workstreamTerminals.map((term) => {
            const meta = mobileTabLabels.get(term.id) ?? describeTerminalTab(term)
            const dotClass = term.waiting_for_input
              ? "bg-amber-400 animate-pulse"
              : term.status === "running"
                ? "bg-emerald-400"
                : "bg-gray-500"
            return (
              <button
                key={term.id}
                type="button"
                onClick={() => setTerminalOverlayId(term.id)}
                className={`flex items-center gap-1.5 px-2.5 py-1 rounded-full text-[11px] font-medium border whitespace-nowrap flex-shrink-0 transition-colors ${
                  term.waiting_for_input
                    ? "border-amber-500/50 bg-amber-500/15 text-amber-200"
                    : "border-gray-700/80 bg-gray-800/80 text-gray-200 hover:bg-gray-700"
                }`}
              >
                <span className={`w-1.5 h-1.5 rounded-full flex-shrink-0 ${dotClass}`} />
                {meta.isAgent ? (
                  <Bot className="w-3 h-3 text-purple-400 flex-shrink-0" />
                ) : (
                  <TerminalSquare className="w-3 h-3 text-gray-400 flex-shrink-0" />
                )}
                <span>{meta.label}</span>
              </button>
            )
          })}
          <button
            type="button"
            onClick={() => setTerminalsSheetOpen(true)}
            className="flex items-center gap-1 px-2.5 py-1 rounded-full text-[11px] font-medium border border-dashed border-gray-700 text-gray-400 hover:text-gray-100 hover:border-gray-500 whitespace-nowrap flex-shrink-0 transition-colors"
            title="Open new Shell, Claude, Codex, or agy tab"
          >
            <Plus className="w-3 h-3" />
            <span>Tab</span>
          </button>
        </div>
      )}

      {/* ── Active Tab Viewport (100% Flex Height, Ergonomic) ── */}
      <main className="flex-1 flex flex-col min-h-0 overflow-hidden bg-gray-900">
        {/* Tab 1: 🧭 Project Control (Inline, Persistent) */}
        {activeTab === "chat" && (
          <MobileChannelPanel
            inline
            hideHeader
            hideActions
            onOpenTerminal={async (project, terminalId) => {
              if (terminalId) {
                setTerminalOverlayId(terminalId)
                return
              }
              const proj = project || currentProject
              if (!proj) { toast("Select a project first", "warning"); return }
              try {
                const activeChId = useChannelStore.getState().activeChannelId
                let url = `/terminals?project=${encodeURIComponent(proj)}&command=`
                if (activeChId) url += `&channel_id=${encodeURIComponent(activeChId)}`
                const session = await POST<{ id: string }>(url)
                if (session?.id) setTerminalOverlayId(session.id)
              } catch { toast("Failed to create terminal", "error") }
            }}
            onCreateTask={() => setActiveTab("goals")}
            onOpenBrowser={() => setBrowserUrlOpen(true)}
            onOpenActivity={() => setActivityOpen(true)}
            onOpenMenu={() => setHamburgerOpen(true)}
            onEditProject={() => setProjectSettingsOpen(true)}
            onSystemSettings={() => setSystemSettingsOpen(true)}
          />
        )}

        {/* Tab 2: ⚡ Services, Actions & Browser Previews */}
        {activeTab === "services" && (
          <div className="flex-1 overflow-y-auto px-3 py-3 space-y-3">
            {processesWithPorts.length > 0 && (
              <div className="rounded-lg border border-purple-500/40 bg-purple-950/20 p-3 space-y-2">
                <div className="flex items-center justify-between">
                  <span className="text-xs font-semibold text-purple-300">
                    Running Web Services ({processesWithPorts.length})
                  </span>
                  <button
                    onClick={() => setBrowserUrlOpen(true)}
                    className="text-xs text-purple-300 hover:text-white font-medium underline"
                  >
                    Open Custom URL
                  </button>
                </div>
                <div className="space-y-1.5 pt-1">
                  {processesWithPorts.map((p) => (
                    <div
                      key={p.id}
                      className="flex items-center justify-between px-3 py-2 rounded-lg bg-gray-800/90 border border-gray-700/60"
                    >
                      <div className="flex items-center gap-2 min-w-0">
                        <span className="w-2 h-2 rounded-full bg-emerald-400 flex-shrink-0" />
                        <span className="text-xs font-medium text-gray-200 truncate">{p.name || p.id}</span>
                        <span className="text-xs font-mono text-purple-400">:{p.port}</span>
                      </div>
                      <button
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
                        className="px-2.5 py-1 rounded bg-purple-600 hover:bg-purple-500 text-white text-xs font-medium transition-colors"
                      >
                        Preview →
                      </button>
                    </div>
                  ))}
                </div>
              </div>
            )}

            <ProcessesCard onLogs={(id, name) => setProcessLog({ id, name })} />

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
        )}

        {/* Tab 3: 🎯 Bounded Goals & Reviews */}
        {activeTab === "goals" && (
          <div className="flex-1 flex flex-col min-h-0 bg-gray-900">
            {attentionTerminals.length > 0 && (
              <div className="px-3 pt-2 flex-shrink-0">
                <AttentionCard
                  terminals={attentionTerminals}
                  onOpen={(id) => setTerminalOverlayId(id)}
                />
              </div>
            )}
            {viewingSessionId ? (
              <SessionViewer
                key={viewingSessionId}
                sessionId={viewingSessionId}
                onClose={closeSessionViewer}
              />
            ) : (
              <div className="flex-1 overflow-y-auto min-h-0">
                <SessionsCard onOpenTerminal={(id) => setTerminalOverlayId(id)} />
              </div>
            )}
          </div>
        )}
      </main>

      {/* ── Slim Native-Style Bottom Navigation Bar (44px targets + iOS safe-area) ── */}
      <nav
        role="tablist"
        aria-label="Mobile View Navigation"
        className="flex-shrink-0 border-t border-gray-800/90 bg-gray-950/95 backdrop-blur px-1 pt-0.5 z-40 safe-area-bottom"
      >
        <div className="grid grid-cols-4">
          {/* Control Tab (Persistent Project Control) */}
          <button
            role="tab"
            aria-selected={activeTab === "chat"}
            aria-label="Project Control"
            onClick={() => setActiveTab("chat")}
            className={`relative flex flex-col items-center justify-center gap-0.5 py-1 min-h-[44px] transition-colors ${
              activeTab === "chat"
                ? "text-blue-400 font-semibold"
                : "text-gray-400 hover:text-gray-200 font-medium"
            }`}
          >
            {activeTab === "chat" && (
              <span className="absolute top-0 left-1/2 -translate-x-1/2 h-0.5 w-8 rounded-full bg-blue-500" />
            )}
            <span className="relative flex items-center justify-center">
              <Compass className="w-[18px] h-[18px]" strokeWidth={activeTab === "chat" ? 2.25 : 1.75} />
              {isOrchestratorBusy && activeTab !== "chat" ? (
                <span className="absolute -top-1 -right-1.5 w-2 h-2 bg-blue-400 rounded-full animate-ping" />
              ) : chatMessageCount > 0 && activeTab !== "chat" ? (
                <span className="absolute -top-1.5 -right-2.5 min-w-[15px] px-1 py-px bg-blue-600 text-white text-[9px] leading-tight font-bold rounded-full text-center">
                  {chatMessageCount}
                </span>
              ) : null}
            </span>
            <span className="text-[10px] leading-none tracking-tight">Control</span>
          </button>

          {/* Goals Tab */}
          <button
            role="tab"
            aria-selected={activeTab === "goals"}
            aria-label="Goals"
            onClick={() => setActiveTab("goals")}
            className={`relative flex flex-col items-center justify-center gap-0.5 py-1 min-h-[44px] transition-colors ${
              activeTab === "goals"
                ? "text-blue-400 font-semibold"
                : "text-gray-400 hover:text-gray-200 font-medium"
            }`}
          >
            {activeTab === "goals" && (
              <span className="absolute top-0 left-1/2 -translate-x-1/2 h-0.5 w-8 rounded-full bg-blue-500" />
            )}
            <span className="relative flex items-center justify-center">
              <Target className="w-[18px] h-[18px]" strokeWidth={activeTab === "goals" ? 2.25 : 1.75} />
              {(needsAttentionCount + attentionTerminals.length) > 0 && (
                <span className="absolute -top-1.5 -right-2.5 min-w-[15px] px-1 py-px bg-amber-500 text-black text-[9px] leading-tight font-extrabold rounded-full text-center">
                  {needsAttentionCount + attentionTerminals.length}
                </span>
              )}
            </span>
            <span className="text-[10px] leading-none tracking-tight">Goals</span>
          </button>

          {/* Services Tab */}
          <button
            role="tab"
            aria-selected={activeTab === "services"}
            aria-label="Services and Actions"
            onClick={() => setActiveTab("services")}
            className={`relative flex flex-col items-center justify-center gap-0.5 py-1 min-h-[44px] transition-colors ${
              activeTab === "services"
                ? "text-emerald-400 font-semibold"
                : "text-gray-400 hover:text-gray-200 font-medium"
            }`}
          >
            {activeTab === "services" && (
              <span className="absolute top-0 left-1/2 -translate-x-1/2 h-0.5 w-8 rounded-full bg-emerald-500" />
            )}
            <span className="relative flex items-center justify-center">
              <Server className="w-[18px] h-[18px]" strokeWidth={activeTab === "services" ? 2.25 : 1.75} />
              {processesWithPorts.length > 0 && (
                <span className="absolute -top-1.5 -right-2.5 min-w-[15px] px-1 py-px bg-emerald-600 text-white text-[9px] leading-tight font-bold rounded-full text-center">
                  {processesWithPorts.length}
                </span>
              )}
            </span>
            <span className="text-[10px] leading-none tracking-tight">Services</span>
          </button>

          {/* Hold-to-Talk Voice Button (single unambiguous gesture) */}
          <button
            type="button"
            aria-label="Hold to talk"
            {...ptt.buttonProps}
            className={`relative flex flex-col items-center justify-center gap-0.5 py-1 min-h-[44px] touch-none select-none transition-colors ${
              ptt.status === "recording"
                ? ptt.cancelling
                  ? "text-amber-400 font-semibold"
                  : "text-red-400 font-semibold"
                : ptt.status === "transcribing"
                  ? "text-blue-400 font-semibold"
                  : "text-gray-400 hover:text-gray-200 font-medium"
            }`}
          >
            <span
              className={`flex items-center justify-center w-7 h-7 rounded-full transition-all ${
                ptt.status === "recording"
                  ? ptt.cancelling
                    ? "bg-amber-500/20 scale-95"
                    : "bg-red-600 text-white scale-110 shadow-md"
                  : ptt.status === "transcribing"
                    ? "bg-blue-600/30 text-blue-300 animate-pulse"
                    : ""
              }`}
            >
              <Mic className="w-[18px] h-[18px]" strokeWidth={ptt.status !== "idle" ? 2.25 : 1.75} />
            </span>
            <span className="text-[10px] leading-none tracking-tight">
              {ptt.status === "recording"
                ? ptt.cancelling
                  ? "Cancel"
                  : "Release"
                : ptt.status === "transcribing"
                  ? "…"
                  : "Hold"}
            </span>
          </button>
        </div>
      </nav>

      {/* ── Overlays, Sheets & Modals ── */}
      {terminalOverlayId && (
        <TerminalOverlay
          sessionId={terminalOverlayId}
          onClose={() => setTerminalOverlayId(null)}
          onSwitch={(id) => setTerminalOverlayId(id)}
        />
      )}

      {workspaceSelectorOpen && (
        <WorkspaceSelectorSheet
          onClose={() => setWorkspaceSelectorOpen(false)}
          onSelect={(channelId) => {
            selectChannel(channelId)
            const ch = channels.find((c) => c.id === channelId)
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
            setActiveTab("goals")
            useUIStore.getState().setViewingSessionId(null)
          }}
          onTerminals={() => { setHamburgerOpen(false); setTerminalsSheetOpen(true) }}
          onContexts={() => { setHamburgerOpen(false); setContextsSheetOpen(true) }}
          onActivity={() => { setHamburgerOpen(false); setActivityOpen(true) }}
          onProjectSettings={() => { setHamburgerOpen(false); setProjectSettingsOpen(true) }}
          onWorkstreamSettings={() => { setHamburgerOpen(false); setWorkstreamSettingsOpen(true) }}
          onCollections={() => { setHamburgerOpen(false); setCollectionsOpen(true) }}
          onSystemSettings={() => { setHamburgerOpen(false); setSystemSettingsOpen(true) }}
          onPairedDevices={() => { setHamburgerOpen(false); setPairedDevicesOpen(true) }}
        />
      )}

      {createTaskOpen && <CreateTaskSheet onClose={() => setCreateTaskOpen(false)} />}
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

      {terminalsSheetOpen && (
        <Sheet title="Live Tabs" onClose={() => setTerminalsSheetOpen(false)}>
          <div className="space-y-3">
            {attentionTerminals.length > 0 && (
              <AttentionCard
                terminals={attentionTerminals}
                onOpen={(id) => {
                  setTerminalsSheetOpen(false)
                  setTerminalOverlayId(id)
                }}
              />
            )}

            <TerminalsCard
              onOpenTerminal={(id) => {
                setTerminalsSheetOpen(false)
                setTerminalOverlayId(id)
              }}
              onOpenGoals={() => {
                setTerminalsSheetOpen(false)
                setActiveTab("goals")
              }}
            />

            <div className="space-y-1.5">
              <div className="text-xs font-semibold text-gray-400 uppercase tracking-wider px-1">
                Launch Interactive Tab
              </div>
              <button
                className="w-full flex items-center gap-3 px-3.5 py-2.5 rounded-lg bg-gray-800 hover:bg-gray-750 text-left border border-gray-700/60 min-h-[44px] transition-colors"
                onClick={() => {
                  setTerminalsSheetOpen(false)
                  void handleSpawnTerminal("")
                }}
              >
                <span className="w-8 h-8 rounded-lg bg-gray-700 flex items-center justify-center text-gray-200">
                  <TerminalSquare className="w-4 h-4" />
                </span>
                <div className="flex-1 min-w-0">
                  <div className="text-sm font-semibold text-gray-200">New Shell</div>
                  <div className="text-xs text-gray-400 truncate">Plain login shell</div>
                </div>
                <span className="text-xs text-gray-500 font-mono">$SHELL</span>
              </button>
              {presets
                .filter((p) => p.command && p.command.trim() !== "")
                .map((preset) => (
                  <button
                    key={preset.id}
                    className="w-full flex items-center gap-3 px-3.5 py-2.5 rounded-lg bg-gray-800 hover:bg-gray-750 text-left border border-gray-700/60 min-h-[44px] transition-colors"
                    onClick={() => {
                      setTerminalsSheetOpen(false)
                      void handleSpawnTerminal(preset.command)
                    }}
                  >
                    <span className="w-8 h-8 rounded-lg bg-gray-700 flex items-center justify-center text-purple-300">
                      <Bot className="w-4 h-4" />
                    </span>
                    <div className="flex-1 min-w-0">
                      <div className="text-sm font-semibold text-gray-200">{preset.label}</div>
                      <div className="text-xs text-gray-400 truncate">{preset.description}</div>
                    </div>
                    <span className="text-xs text-gray-500 font-mono">{preset.command}</span>
                  </button>
                ))}
            </div>
          </div>
        </Sheet>
      )}

      {contextsSheetOpen && (
        <Sheet title="Attachments & Context" onClose={() => setContextsSheetOpen(false)}>
          <ContextsCard defaultExpanded />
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

      {workstreamSettingsOpen && activeChannelId && (
        <ChannelSettings channelId={activeChannelId} onClose={() => setWorkstreamSettingsOpen(false)} />
      )}

      {collectionsOpen && (
        <CollectionsManagerModal onClose={() => setCollectionsOpen(false)} />
      )}

      {processLog && (
        <ProcessLogOverlay
          processId={processLog.id}
          processName={processLog.name}
          onClose={() => setProcessLog(null)}
        />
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

      <FloatingAgentPanel channel="mobile" />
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
      <div className="space-y-3">
        <div className="flex gap-2">
          <input
            type="text"
            value={url}
            onChange={(e) => setUrl(e.target.value)}
            onKeyDown={(e) => { if (e.key === "Enter") handleShared() }}
            placeholder="localhost:3000 or any URL"
            className="flex-1 bg-gray-900 border border-gray-600 rounded px-3 py-2 text-sm text-gray-200 outline-none focus:border-blue-500 min-h-[44px]"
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
        <p className="text-[11px] text-gray-400">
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
                  <span className="w-2 h-2 rounded-full bg-emerald-400 flex-shrink-0" />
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
