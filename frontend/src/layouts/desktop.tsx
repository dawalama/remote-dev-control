import { LogOut, Monitor, PanelRight, Search, Smartphone, Tablet } from "lucide-react"
import { Button } from "@/components/ui/button"
import { SessionErrors } from "@/components/session-errors"
import { HoldToTalk } from "@/components/hold-to-talk"
import { useWorkstreamVoice } from "@/hooks/use-workstream-voice"
import { useState } from "react"
import type { TabId } from "@/types"
import { useStateStore } from "@/stores/state-store"
import { useProjectStore } from "@/stores/project-store"
import { useAuthStore } from "@/stores/auth-store"
import { useUIStore } from "@/stores/ui-store"
import { useTerminalStore } from "@/stores/terminal-store"
import { getClientName } from "@/lib/client-id"
import { CommandPalette } from "@/components/project-bar"
import { ProjectBootstrap } from "@/features/sessions/project-bootstrap"
import { RightTabs } from "@/features/right-tabs/right-tabs"
import { SystemSettingsModal } from "@/features/modals/system-settings"
import { ProjectSettingsModal } from "@/features/modals/project-settings"
import { GlobalTextInput } from "@/components/global-text-input"
import { VoiceActionBanner } from "@/components/voice-action-banner"
import { FloatingAgentPanel } from "@/features/browser/floating-agent-panel"
import { useChannelStore } from "@/stores/channel-store"
import { ChannelSidebar } from "@/features/channels/channel-sidebar"
import { ChannelSettings } from "@/features/channels/channel-settings"
import { WorkstreamWorkbench } from "@/features/workbench/workstream-workbench"
import { useMountEffect } from "@/hooks/use-mount-effect"

const LAYOUTS = [
  { id: "desktop", label: "Desktop", icon: Monitor },
  { id: "mobile", label: "Mobile", icon: Smartphone },
  { id: "kiosk", label: "Kiosk", icon: Tablet },
]

export function DesktopLayout() {
  const loadProjects = useProjectStore((s) => s.loadProjects)
  const loadCollections = useProjectStore((s) => s.loadCollections)
  const currentProject = useProjectStore((s) => s.currentProject)
  const logout = useAuthStore((s) => s.logout)
  const connect = useStateStore((s) => s.connect)
  const disconnect = useStateStore((s) => s.disconnect)
  const connected = useStateStore((s) => s.connected)
  const serverVersion = useStateStore((s) => s.serverVersion)
  const displayVersion = serverVersion || __APP_VERSION__
  const versionMismatch = Boolean(serverVersion && serverVersion !== __APP_VERSION__)
  const toggleCommandPalette = useUIStore((s) => s.toggleCommandPalette)
  const layout = useUIStore((s) => s.layout)
  const setTab = useUIStore((s) => s.setTab)
  const setLayout = useUIStore((s) => s.setLayout)
  const openTerminalTab = useUIStore((s) => s.openTerminalTab)
  const setActiveTerminalId = useTerminalStore((s) => s.setActiveTerminalId)
  const systemSettingsOpen = useUIStore((s) => s.systemSettingsOpen)
  const setSystemSettingsOpen = useUIStore((s) => s.setSystemSettingsOpen)
  const projectSettingsOpen = useUIStore((s) => s.projectSettingsOpen)
  const setProjectSettingsOpen = useUIStore((s) => s.setProjectSettingsOpen)
  const workstreamSettingsOpen = useUIStore((s) => s.workstreamSettingsOpen)
  const setWorkstreamSettingsOpen = useUIStore((s) => s.setWorkstreamSettingsOpen)
  const activeChannelId = useChannelStore((s) => s.activeChannelId)
  const [addProjectOpen, setAddProjectOpen] = useState(false)
  const [showRightPanel, setShowRightPanel] = useState(true)

  const toast = useUIStore((s) => s.toast)
  const { voiceIndicator, submitTranscript } = useWorkstreamVoice({
    channel: "desktop",
    toast,
    onOpenTerminal: async (project, terminalId) => {
      const name = project || currentProject
      const id = terminalId || (name && (await useTerminalStore.getState().spawnTerminal(name, "", activeChannelId || undefined))?.id)
      if (!id) return toast("Could not open a terminal", "warning")
      setActiveTerminalId(id)
      openTerminalTab(id)
    },
    onCreateTask: () => { setShowRightPanel(true); setTab("tasks") },
    onOpenActivity: () => { setShowRightPanel(true); setTab("activity") },
    onOpenBrowser: () => { setShowRightPanel(true); setTab("browser") },
    onOpenMenu: toggleCommandPalette,
    onEditProject: () => setProjectSettingsOpen(true),
    onSystemSettings: () => setSystemSettingsOpen(true),
  })

  useMountEffect(() => {
    loadProjects()
    loadCollections()
    connect()
    return () => disconnect()
  })

  useMountEffect(() => {
    const listener = (e: KeyboardEvent) => {
      const meta = e.metaKey || e.ctrlKey
      const ui = useUIStore.getState()
      const projectState = useProjectStore.getState()
      const termState = useTerminalStore.getState()

      // ⌘K — project search
      if (meta && e.key === "k") {
        e.preventDefault()
        ui.toggleCommandPalette()
        return
      }

      // ⌘1 — Control tab
      if (meta && e.key === "1") {
        e.preventDefault()
        ui.setWorkbenchTab("control")
        return
      }

      // ⌘2 — Goals tab
      if (meta && e.key === "2") {
        e.preventDefault()
        ui.setWorkbenchTab("goals")
        return
      }

      // ⌘/ — focus Project Control tab
      if (meta && e.key === "/") {
        e.preventDefault()
        ui.setWorkbenchTab("control")
        return
      }

      // ⌘J — toggle between Control and last active terminal tab
      if (meta && e.key === "j") {
        e.preventDefault()
        if (ui.workbenchTab.startsWith("term:")) {
          ui.setWorkbenchTab("control")
        } else {
          const activeTid = termState.activeTerminalId
          const allTerms = useStateStore.getState().terminals
          const target =
            (activeTid && allTerms.find((t) => t.id === activeTid)) ||
            allTerms.find((t) => t.project === projectState.currentProject) ||
            allTerms[0]
          if (target) {
            termState.setActiveTerminalId(target.id)
            ui.openTerminalTab(target.id)
          } else if (projectState.currentProject) {
            void termState
              .spawnTerminal(
                projectState.currentProject,
                "",
                useChannelStore.getState().activeChannelId || undefined,
              )
              .then((session) => {
                if (session?.id) {
                  termState.setActiveTerminalId(session.id)
                  ui.openTerminalTab(session.id)
                }
              })
          }
        }
        return
      }

      // ⌘T — open a new live shell tab in the active project
      if (meta && e.key === "t") {
        e.preventDefault()
        const targetProject = projectState.currentProject || projectState.projects[0]?.name
        if (!targetProject) {
          ui.toast("Select a project first", "warning")
        } else {
          void termState
            .spawnTerminal(
              targetProject,
              "",
              useChannelStore.getState().activeChannelId || undefined,
            )
            .then((session) => {
              if (session?.id) {
                termState.setActiveTerminalId(session.id)
                ui.openTerminalTab(session.id)
              }
            })
        }
        return
      }

      // Ctrl+] / Ctrl+[ — cycle active project
      if (meta && e.key === "]") {
        e.preventDefault()
        projectState.cycleActiveProject(1)
        return
      }
      if (meta && e.key === "[") {
        e.preventDefault()
        projectState.cycleActiveProject(-1)
        return
      }

      if (e.key === "Escape") {
        ui.setCommandPaletteOpen(false)
      }
    }
    window.addEventListener("keydown", listener)
    return () => window.removeEventListener("keydown", listener)
  })

  const terminals = useStateStore((s) => s.terminals)
  const workbenchTab = useUIStore((s) => s.workbenchTab)
  // Only alert in the top banner for background tabs — never cover the tab you're already viewing
  const attentionTerminals = terminals.filter(
    (t) => t.waiting_for_input && workbenchTab !== `term:${t.id}`,
  )

  return (
    <div className="h-app flex flex-col bg-gray-900 text-gray-100 overflow-hidden">
      <header className="flex shrink-0 flex-wrap items-center justify-between gap-2 border-b border-gray-800 px-3 py-2">
        <div className="flex items-baseline gap-2 whitespace-nowrap">
          <h1 className="text-sm font-bold tracking-tight">Remote Ctrl</h1>
          <span
            className={`font-mono text-xs ${versionMismatch ? "text-amber-400" : "text-gray-400"}`}
            title={versionMismatch ? `UI v${__APP_VERSION__} · Server v${serverVersion} (restart server to sync)` : "RDC version"}
          >
            v{displayVersion}
          </span>
          <span role="status" className="ml-1 inline-flex items-center gap-1.5 border-l border-gray-700 pl-3 text-xs text-gray-400">
            <span className={`size-2 rounded-full ${connected ? "bg-green-500" : "bg-red-500"}`} />
            HomeBase {connected ? "connected" : "offline"}
          </span>
        </div>
        <div className="flex flex-wrap items-center gap-1">
          <SessionErrors />
          <HoldToTalk key={activeChannelId} transcript={voiceIndicator} onTranscript={submitTranscript} />
          <Button variant="utility" size="toolbar" onClick={toggleCommandPalette} aria-label="Search projects" title="Search projects (⌘K)">
            <Search /><kbd className="hidden lg:inline">⌘K</kbd>
          </Button>
          <Button variant="toggle" size="toolbar" aria-pressed={showRightPanel}
            onClick={() => setShowRightPanel((v) => !v)}
            title={showRightPanel ? "Hide tools panel" : "Show tools panel"}>
            <PanelRight /> Tools
          </Button>
          <div role="group" aria-label="Layout" className="mx-1 flex items-center rounded-lg bg-[var(--t-surface)] p-0.5">
            {LAYOUTS.map(({ id, label, icon: Icon }) => (
              <Button key={id} variant="toggle" size="toolbar" className="h-8 px-2"
                aria-label={`${label} layout`} aria-pressed={layout === id}
                onClick={() => setLayout(id)} title={`Switch to ${label} layout`}>
                <Icon /><span className="hidden xl:inline">{label}</span>
              </Button>
            ))}
          </div>
          <span className="hidden max-w-32 truncate pl-2 text-xs text-gray-400 lg:inline">{getClientName()}</span>
          <Button variant="utility" size="toolbar" onClick={logout} title="Log out" aria-label="Log out">
            <LogOut /><span className="hidden xl:inline">Log out</span>
          </Button>
        </div>
      </header>

      {/* Attention: terminals waiting for input */}
      {attentionTerminals.length > 0 && (
        <div className="mx-4 mt-2 bg-orange-900/50 rounded-lg px-4 py-1.5 flex items-center gap-3 flex-shrink-0">
          <span className="text-xs font-semibold text-orange-300">
            Needs Input ({attentionTerminals.length})
          </span>
          <div className="flex gap-2 overflow-x-auto">
            {attentionTerminals.map((t) => (
              <button
                key={t.id}
                className="px-3 py-0.5 text-xs rounded bg-orange-700 hover:bg-orange-600 text-orange-100 whitespace-nowrap"
                onClick={() => {
                  setActiveTerminalId(t.id)
                  openTerminalTab(t.id)
                }}
              >
                {t.project || t.id.slice(0, 8)}
              </button>
            ))}
          </div>
        </div>
      )}

      {/* Main 3-Pane Workspace: Workstreams Sidebar + Unified Tabbed Workbench + Right Tools */}
      <div className="flex-1 flex gap-0 min-h-0">
        <ChannelSidebar onAddProject={() => setAddProjectOpen(true)} />

        <div className="flex-1 flex flex-col min-h-0 min-w-0">
          <WorkstreamWorkbench
            onOpenBrowser={() => {
              setShowRightPanel(true)
              setTab("browser" as TabId)
            }}
            onEditProject={() => setProjectSettingsOpen(true)}
            onSystemSettings={() => setSystemSettingsOpen(true)}
          />
        </div>

        {showRightPanel && (
          <div className="w-[340px] min-h-0 min-w-0 overflow-hidden px-2 py-2 flex-shrink-0 border-l border-gray-800/80">
            <RightTabs />
          </div>
        )}
      </div>

      <FloatingAgentPanel channel="desktop" />
      <CommandPalette />
      {systemSettingsOpen && (
        <SystemSettingsModal onClose={() => setSystemSettingsOpen(false)} />
      )}
      {projectSettingsOpen && currentProject && (
        <ProjectSettingsModal projectName={currentProject} onClose={() => setProjectSettingsOpen(false)} fullPage />
      )}
      {workstreamSettingsOpen && activeChannelId && (
        <ChannelSettings channelId={activeChannelId} onClose={() => setWorkstreamSettingsOpen(false)} />
      )}
      {addProjectOpen && (
        <ProjectBootstrap onClose={() => setAddProjectOpen(false)} />
      )}
      <VoiceActionBanner />
      <GlobalTextInput />
    </div>
  )
}
