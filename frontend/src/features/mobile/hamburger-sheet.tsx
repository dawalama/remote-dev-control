import { TypeHelperToggle } from "@/components/type-helper-toggle"
import { useProjectStore } from "@/stores/project-store"
import { useAuthStore } from "@/stores/auth-store"
import { useChannelStore } from "@/stores/channel-store"
import { useStateStore } from "@/stores/state-store"
import { useUIStore } from "@/stores/ui-store"
import { POST, extractApiError } from "@/lib/api"
import { Sheet } from "./sheet"

const THEMES = [
  { id: "default", label: "Standard" },
  { id: "modern", label: "Modern" },
  { id: "brutalist", label: "Brutalist" },
]

const LAYOUTS = [
  { id: "desktop", label: "Desktop" },
  { id: "mobile", label: "Mobile" },
  { id: "kiosk", label: "Kiosk" },
]

export function HamburgerSheet({
  onClose,
  onAddProject,
  onCreateTask,
  onTerminals,
  onContexts,
  onActivity,
  onProjectSettings,
  onWorkstreamSettings,
  onSystemSettings,
  onCollections,
  onPairedDevices,
}: {
  onClose: () => void
  onAddProject: () => void
  onCreateTask: () => void
  onTerminals?: () => void
  onContexts?: () => void
  onActivity: () => void
  onProjectSettings: () => void
  onWorkstreamSettings: () => void
  onSystemSettings: () => void
  onCollections?: () => void
  onPairedDevices: () => void
}) {
  const currentProject = useProjectStore((s) => s.currentProject)
  const channels = useChannelStore((s) => s.channels)
  const activeChannelId = useChannelStore((s) => s.activeChannelId)
  const activeWorkstream = channels.find((channel) => channel.id === activeChannelId)
  const terminals = useStateStore((s) => s.terminals)
  const attentionTerminalCount = terminals.filter((t) => t.waiting_for_input).length
  const toast = useUIStore((s) => s.toast)
  const theme = useUIStore((s) => s.theme)
  const setTheme = useUIStore((s) => s.setTheme)
  const layout = useUIStore((s) => s.layout)
  const setLayout = useUIStore((s) => s.setLayout)
  const serverVersion = useStateStore((s) => s.serverVersion)
  const role = useAuthStore((s) => s.role)
  const permissions = useAuthStore((s) => s.permissions)
  const canSystemControl = role === "admin" || permissions.includes("system.control")
  const canControlProjects = role === "admin" || permissions.includes("projects.control")
  const canControlSessions = role === "admin" || permissions.includes("sessions.control")
  const displayVersion = serverVersion || __APP_VERSION__
  const versionMismatch = Boolean(serverVersion && serverVersion !== __APP_VERSION__)

  const handleRestart = async () => {
    if (!confirm("Restart the server?")) return
    try {
      await POST("/admin/restart")
      toast("Server restarting...", "info")
    } catch (err) {
      toast(`Restart failed: ${extractApiError(err, "unknown error")}`, "error")
    }
  }

  return (
    <Sheet onClose={onClose} title={`REMOTE CTRL v${displayVersion}${role ? ` · ${role}` : ""}`}>
      <div className="space-y-4">
        {versionMismatch && (
          <div className="mb-2 flex items-center justify-between gap-2 rounded-lg border border-amber-500/40 bg-amber-500/10 px-3 py-2 text-xs text-amber-200">
            <span>UI v{__APP_VERSION__} · Server v{serverVersion}</span>
            {canSystemControl && (
              <button
                type="button"
                onClick={handleRestart}
                className="rounded bg-amber-600 px-2 py-1 text-[11px] font-semibold text-white hover:bg-amber-500"
              >
                Restart
              </button>
            )}
          </div>
        )}
        <MenuSection title="Workspace">
          {canControlProjects && <MenuItem onClick={onAddProject}>Add Project</MenuItem>}
          {canControlSessions && <MenuItem onClick={onCreateTask}>New Goal</MenuItem>}
          {onTerminals && (
            <MenuItem onClick={onTerminals}>
              <span className="flex items-center justify-between">
                <span>Raw Terminals</span>
                {(attentionTerminalCount > 0 || terminals.length > 0) && (
                  <span className={`text-[10px] px-1.5 py-0.5 rounded-full font-semibold ${attentionTerminalCount > 0 ? "bg-amber-500/20 text-amber-300 border border-amber-500/40" : "bg-gray-700 text-gray-300"}`}>
                    {attentionTerminalCount > 0 ? `${attentionTerminalCount} waiting` : terminals.length}
                  </span>
                )}
              </span>
            </MenuItem>
          )}
          {onContexts && <MenuItem onClick={onContexts}>Attachments &amp; Context</MenuItem>}
        </MenuSection>

        <MenuSection title="Settings">
          {currentProject && canControlProjects && <MenuItem onClick={onProjectSettings}>Project Settings</MenuItem>}
          {activeWorkstream && canControlSessions && (
            <MenuItem onClick={onWorkstreamSettings}>
              Workstream Settings
              <span className="ml-1 text-[10px] text-gray-500">{activeWorkstream.name.replace(/^#/, "")}</span>
            </MenuItem>
          )}
          {onCollections && canControlProjects && <MenuItem onClick={onCollections}>Collections &amp; Clients</MenuItem>}
          <MenuItem onClick={onSystemSettings}>System Settings</MenuItem>
          {canSystemControl && <MenuItem onClick={handleRestart} danger>Restart Server</MenuItem>}
        </MenuSection>

        <MenuSection title="Tools">
          <MenuItem onClick={() => { window.location.href = "/kb" }}>Knowledge Base</MenuItem>
          <MenuItem onClick={onActivity}>Activity Log</MenuItem>
          <MenuItem onClick={onPairedDevices}>Paired Devices</MenuItem>
        </MenuSection>

        <MenuSection title="Input">
          <TypeHelperToggle />
          <p className="px-3 pb-2 text-xs text-gray-400">Turn off to type directly. Txt still opens the helper.</p>
        </MenuSection>

        <MenuSection title="Appearance">
          <PreferencePicker label="Theme">
            {THEMES.map((t) => (
              <PreferenceButton key={t.id} selected={theme === t.id} onClick={() => setTheme(t.id)}>{t.label}</PreferenceButton>
            ))}
          </PreferencePicker>
          <PreferencePicker label="Layout">
            {LAYOUTS.map((item) => (
              <PreferenceButton key={item.id} selected={layout === item.id} onClick={() => setLayout(item.id)}>{item.label}</PreferenceButton>
            ))}
          </PreferencePicker>
        </MenuSection>

        <MenuSection title="Account">
        <MenuItem
          onClick={() => {
            localStorage.removeItem("rdc_token")
            window.location.reload()
          }}
          danger
        >
          Log Out
        </MenuItem>
        </MenuSection>
      </div>
    </Sheet>
  )
}

function MenuSection({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <section>
      <h2 className="px-3 pb-1 text-[10px] font-semibold uppercase tracking-wider text-gray-500">{title}</h2>
      <div className="space-y-0.5">{children}</div>
    </section>
  )
}

function PreferencePicker({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="px-3 py-2">
      <div className="mb-2 text-xs text-gray-400">{label}</div>
      <div className="flex overflow-hidden rounded-lg border border-gray-600">{children}</div>
    </div>
  )
}

function PreferenceButton({ selected, onClick, children }: { selected: boolean; onClick: () => void; children: React.ReactNode }) {
  return (
    <button
      type="button"
      aria-pressed={selected}
      className={`flex-1 py-2 text-xs font-medium ${selected ? "bg-blue-600 text-white" : "bg-gray-700 text-gray-300 hover:bg-gray-600"}`}
      onClick={onClick}
    >
      {children}
    </button>
  )
}

function MenuItem({
  children,
  onClick,
  danger,
}: {
  children: React.ReactNode
  onClick: () => void
  danger?: boolean
}) {
  return (
    <button
      className={`w-full text-left px-3 py-2.5 rounded-lg text-sm ${
        danger ? "text-red-400 hover:bg-red-900/30" : "text-gray-200 hover:bg-gray-700"
      }`}
      onClick={onClick}
    >
      {children}
    </button>
  )
}
