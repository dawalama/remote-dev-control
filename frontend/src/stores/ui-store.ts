import { create } from "zustand"
import type { TabId } from "@/types"

interface Toast {
  id: string
  message: string
  type: "info" | "success" | "error" | "warning"
}

interface UIState {
  currentTab: TabId
  sidebarOpen: boolean
  bottomPanelOpen: boolean
  bottomPanelHeight: number
  chatOpen: boolean
  commandPaletteOpen: boolean
  addProjectOpen: boolean
  theme: string
  layout: string
  toasts: Toast[]
  selectedTaskId: string | null
  agentPanelOpen: boolean
  viewingSessionId: string | null
  returnToSessionsHub: boolean
  sessionsHubOpen: boolean
  sessionsHubScope: "workstream" | "all"
  sessionsHubFocusMode: "all" | "client_work" | "this_client"
  sessionsHubSelectedClient: string | null
  sessionsHubGroupBy: "client_workstream" | "none"
  needsAttentionCount: number
  workbenchTab: string
  workspaceMode: "goals" | "terminal"
  operatingMode: "sessions" | "agents"
  voicePanelOpen: boolean
  projectSettingsOpen: boolean
  systemSettingsOpen: boolean
  workstreamSettingsOpen: boolean

  // Global text input — any component can register as the target
  typeHelper: boolean
  setTypeHelper: (enabled: boolean) => void
  textInputOpen: boolean
  textInputLabel: string
  textInputCallback: ((text: string) => void) | null
  textInputInitialValue: string
  textInputKeepOpen: boolean
  textInputTargetEl: HTMLElement | null
  // Monotonically increasing counter + text to append (watched by GlobalTextInput)
  textInputAppendSeq: number
  textInputAppendText: string

  setTab: (tab: TabId) => void
  toggleSidebar: () => void
  toggleBottomPanel: () => void
  setBottomPanelHeight: (h: number) => void
  toggleChat: () => void
  toggleCommandPalette: () => void
  setCommandPaletteOpen: (open: boolean) => void
  setAddProjectOpen: (open: boolean) => void
  setTheme: (theme: string) => void
  setLayout: (layout: string) => void
  toast: (message: string, type?: Toast["type"]) => void
  dismissToast: (id: string) => void
  selectTask: (id: string | null) => void
  toggleAgentPanel: () => void
  setAgentPanelOpen: (open: boolean) => void
  setViewingSessionId: (id: string | null) => void
  openSessionFromHub: (id: string) => void
  closeSessionViewer: () => void
  setSessionsHubOpen: (open: boolean) => void
  setSessionsHubScope: (scope: "workstream" | "all") => void
  setSessionsHubFocusMode: (mode: "all" | "client_work" | "this_client") => void
  setSessionsHubSelectedClient: (id: string | null) => void
  setSessionsHubGroupBy: (groupBy: "client_workstream" | "none") => void
  setNeedsAttentionCount: (count: number) => void
  setWorkbenchTab: (tab: string) => void
  openTerminalTab: (terminalId: string) => void
  resetWorkbenchView: () => void
  setWorkspaceMode: (mode: "goals" | "terminal") => void
  setOperatingMode: (mode: "sessions" | "agents") => void
  setVoicePanelOpen: (open: boolean) => void
  toggleVoicePanel: () => void
  setProjectSettingsOpen: (open: boolean) => void
  setSystemSettingsOpen: (open: boolean) => void
  setWorkstreamSettingsOpen: (open: boolean) => void
  openTextInput: (callback: (text: string) => void, label?: string, initialValue?: string, keepOpen?: boolean, targetEl?: HTMLElement | null) => void
  appendTextInput: (text: string) => void
  closeTextInput: () => void
}

let toastCounter = 0

export const useUIStore = create<UIState>((set, get) => ({
  currentTab: (localStorage.getItem("rdc_tab") as TabId) || "processes",
  sidebarOpen: true,
  bottomPanelOpen: false,
  bottomPanelHeight: 300,
  chatOpen: localStorage.getItem("rdc_chat_open") !== "false",
  commandPaletteOpen: false,
  addProjectOpen: false,
  theme: localStorage.getItem("rdc_theme") || "default",
  layout: localStorage.getItem("rdc_layout") || (typeof window !== "undefined" && window.innerWidth < 768 ? "mobile" : "desktop"),
  toasts: [],
  selectedTaskId: null,
  agentPanelOpen: false,
  viewingSessionId: null,
  returnToSessionsHub: false,
  sessionsHubOpen: false,
  sessionsHubScope: "workstream",
  sessionsHubFocusMode: (localStorage.getItem("rdc_board_focus") as "all" | "client_work" | "this_client") || "all",
  sessionsHubSelectedClient: localStorage.getItem("rdc_board_last_client") || null,
  sessionsHubGroupBy: (localStorage.getItem("rdc_board_group_by") as "client_workstream" | "none") || "client_workstream",
  needsAttentionCount: 0,
  workbenchTab: localStorage.getItem("rdc_workbench_tab") === "goals" ? "goals" : "control",
  workspaceMode: "goals",
  operatingMode: (localStorage.getItem("rdc_operating_mode") as "sessions" | "agents") === "agents" ? "agents" : "sessions",
  voicePanelOpen: false,
  projectSettingsOpen: false,
  systemSettingsOpen: false,
  workstreamSettingsOpen: false,
  typeHelper: localStorage.getItem("rdc_type_helper") !== "off",
  setTypeHelper: (enabled) => {
    localStorage.setItem("rdc_type_helper", enabled ? "on" : "off")
    set({ typeHelper: enabled })
  },
  textInputOpen: false,
  textInputLabel: "Terminal",
  textInputCallback: null,
  textInputInitialValue: "",
  textInputKeepOpen: false,
  textInputTargetEl: null,
  textInputAppendSeq: 0,
  textInputAppendText: "",

  setTab: (tab) => {
    localStorage.setItem("rdc_tab", tab)
    set({ currentTab: tab })
  },

  toggleSidebar: () => set((s) => ({ sidebarOpen: !s.sidebarOpen })),

  toggleBottomPanel: () =>
    set((s) => ({ bottomPanelOpen: !s.bottomPanelOpen })),

  setBottomPanelHeight: (h) => set({ bottomPanelHeight: h }),

  toggleChat: () => set((s) => {
    const next = !s.chatOpen
    localStorage.setItem("rdc_chat_open", String(next))
    return { chatOpen: next }
  }),

  toggleCommandPalette: () =>
    set((s) => ({ commandPaletteOpen: !s.commandPaletteOpen })),

  setCommandPaletteOpen: (open) => set({ commandPaletteOpen: open }),

  setAddProjectOpen: (open) => set({ addProjectOpen: open }),

  setTheme: (theme) => {
    localStorage.setItem("rdc_theme", theme)
    document.documentElement.setAttribute("data-theme", theme)
    set({ theme })
  },

  setLayout: (layout) => {
    localStorage.setItem("rdc_layout", layout)
    document.documentElement.setAttribute("data-layout", layout)
    set({ layout })
  },

  toast: (message, type = "info") => {
    const id = `toast-${++toastCounter}`
    set((s) => ({ toasts: [...s.toasts, { id, message, type }] }))
    setTimeout(() => get().dismissToast(id), 4000)
  },

  dismissToast: (id) =>
    set((s) => ({ toasts: s.toasts.filter((t) => t.id !== id) })),

  selectTask: (id) => set({ selectedTaskId: id }),

  toggleAgentPanel: () => set((s) => ({ agentPanelOpen: !s.agentPanelOpen })),
  setAgentPanelOpen: (open) => set({ agentPanelOpen: open }),
  setViewingSessionId: (id) =>
    set((state) => ({
      viewingSessionId: id,
      returnToSessionsHub: false,
      workbenchTab: id ? "goals" : state.workbenchTab,
    })),
  openSessionFromHub: (id) =>
    set((state) => ({
      viewingSessionId: id,
      workspaceMode: "goals",
      workbenchTab: "goals",
      sessionsHubOpen: false,
      returnToSessionsHub: state.sessionsHubOpen,
    })),
  closeSessionViewer: () => set((state) => ({ viewingSessionId: null, sessionsHubOpen: state.returnToSessionsHub, returnToSessionsHub: false })),
  setSessionsHubOpen: (open) => set({ sessionsHubOpen: open }),
  setSessionsHubScope: (scope) => set({ sessionsHubScope: scope }),
  setSessionsHubFocusMode: (mode) => {
    localStorage.setItem("rdc_board_focus", mode)
    set({ sessionsHubFocusMode: mode })
  },
  setSessionsHubSelectedClient: (id) => {
    if (id) localStorage.setItem("rdc_board_last_client", id)
    set({ sessionsHubSelectedClient: id })
  },
  setSessionsHubGroupBy: (groupBy) => {
    localStorage.setItem("rdc_board_group_by", groupBy)
    set({ sessionsHubGroupBy: groupBy })
  },
  setNeedsAttentionCount: (count) => set({ needsAttentionCount: count }),
  setWorkbenchTab: (tab) => {
    if (tab === "control" || tab === "goals") {
      localStorage.setItem("rdc_workbench_tab", tab)
    }
    set({ workbenchTab: tab })
  },
  openTerminalTab: (terminalId) =>
    set({
      workbenchTab: `term:${terminalId}`,
      sessionsHubOpen: false,
    }),
  resetWorkbenchView: () => {
    localStorage.setItem("rdc_workbench_tab", "control")
    set({
      workbenchTab: "control",
      viewingSessionId: null,
      returnToSessionsHub: false,
      sessionsHubOpen: false,
    })
  },
  setWorkspaceMode: (mode) => set({ workspaceMode: mode }),
  setOperatingMode: (mode) => {
    localStorage.setItem("rdc_operating_mode", mode)
    set({ operatingMode: mode })
  },
  setVoicePanelOpen: (open) => set({ voicePanelOpen: open }),
  toggleVoicePanel: () => set((s) => ({ voicePanelOpen: !s.voicePanelOpen })),
  setProjectSettingsOpen: (open) => set({ projectSettingsOpen: open }),
  setSystemSettingsOpen: (open) => set({ systemSettingsOpen: open }),
  setWorkstreamSettingsOpen: (open) => set({ workstreamSettingsOpen: open }),

  openTextInput: (callback, label, initialValue, keepOpen, targetEl) =>
    set({ textInputOpen: true, textInputCallback: callback, textInputLabel: label || "Input", textInputInitialValue: initialValue || "", textInputKeepOpen: keepOpen || false, textInputTargetEl: targetEl || null }),

  appendTextInput: (text) =>
    set((s) => ({ textInputAppendSeq: s.textInputAppendSeq + 1, textInputAppendText: text })),

  closeTextInput: () => {
    const targetEl = get().textInputTargetEl
    set({ textInputOpen: false, textInputCallback: null, textInputTargetEl: null })
    if (targetEl && document.contains(targetEl)) {
      setTimeout(() => targetEl.focus(), 250)
    }
  },
}))
