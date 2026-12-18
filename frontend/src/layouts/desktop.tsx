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
import { getClientId, getClientName } from "@/lib/client-id"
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
  { id: "desktop", label: "Desktop", short: "D" },
  { id: "mobile", label: "Mobile", short: "M" },
  { id: "kiosk", label: "Kiosk", short: "K" },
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
      {/* Header */}
      <div className="flex justify-between items-center px-4 py-2 border-b border-gray-800/80 flex-shrink-0">
        <div className="flex items-center gap-2">
          <span className={`w-2.5 h-2.5 rounded-full flex-shrink-0 ${connected ? "bg-green-500" : "bg-red-500"}`} />
          <h1 className="text-base font-bold tracking-tight">REMOTE CTRL</h1>
          <span
            className={`text-[10px] font-mono px-1.5 py-0.5 rounded border ${
              versionMismatch
                ? "text-amber-300 bg-amber-500/10 border-amber-500/40"
                : "text-gray-400 bg-gray-800/80 border-gray-700/80"
            }`}
            title={
              versionMismatch
                ? `UI v${__APP_VERSION__} · Server v${serverVersion} (restart server to sync)`
                : `Remote Dev Control v${displayVersion}`
            }
          >
            v{displayVersion}
          </span>
          <span
            className="text-[10px] uppercase tracking-wider text-blue-400 bg-blue-500/10 border border-blue-500/30 px-1.5 py-0.5 rounded"
            title={connected ? "This machine is HomeBase" : "HomeBase disconnected"}
          >
            HomeBase
          </span>
        </div>
        <div className="flex items-center gap-3">
          <SessionErrors />
          <HoldToTalk key={activeChannelId} transcript={voiceIndicator} onTranscript={submitTranscript} />
          <button
            type="button"
            onClick={() => setShowRightPanel((v) => !v)}
            className={`rounded border px-2 py-1 text-[11px] font-medium transition-colors ${
              showRightPanel
                ? "border-blue-500/40 bg-blue-500/10 text-blue-300"
                : "border-gray-700 bg-gray-800 text-gray-400 hover:text-gray-200"
            }`}
            title={showRightPanel ? "Hide right tools panel" : "Show right tools panel (Actions, System, Browser)"}
          >
            ◨ Tools
          </button>
          <div className="flex rounded-md overflow-hidden border border-gray-700">
            {LAYOUTS.map((l) => (
              <button
                key={l.id}
                className={`px-2 py-1 text-[10px] font-medium transition-colors ${
                  layout === l.id
                    ? "bg-blue-600 text-white"
                    : "bg-gray-800 text-gray-400 hover:text-gray-200"
                }`}
                onClick={() => setLayout(l.id)}
                title={`Switch to ${l.label} layout`}
              >
                {l.short}
              </button>
            ))}
          </div>
          <button
            className="text-xs text-gray-500 hover:text-gray-300 font-mono"
            onClick={toggleCommandPalette}
            title="Search projects (⌘K)"
          >
            ⌘K
          </button>
          <div className="flex items-center gap-1.5">
            <span className="text-[10px] text-gray-500 font-mono" title={getClientId()}>
              {getClientName() || getClientId().slice(0, 12)}
            </span>
          </div>
          <button className="text-xs text-gray-400 hover:text-gray-200" onClick={logout}>
            Logout
          </button>
        </div>
      </div>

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
