import { create } from "zustand"
import { GET, POST, PATCH, DELETE as DEL } from "@/lib/api"

export interface Channel {
  id: string
  name: string
  type: "project" | "mission" | "ephemeral" | "system" | "event"
  parent_channel_id: string | null
  collection_id: string
  project_ids: string[]
  project_names: string[]
  collection_ids: string[]
  auto_mode: boolean
  token_spent: number
  token_budget: number | null
  created_at: string
  archived_at: string | null
}

export interface ChannelMessage {
  id: string
  channel_id: string
  role: "user" | "orchestrator" | "system" | "agent"
  content: string | null
  metadata: Record<string, unknown> | null
  created_at: string
}

export interface OrchestratorRunStatus {
  status: "sending" | "working" | "stalled" | "failed"
  stage: string
  startedAt: number
  lastHeartbeatAt: number
  prompt?: string
  error?: string
}

type WorkstreamFilter = "all" | "active"

interface ChannelState {
  workstreamFilter: WorkstreamFilter
  setWorkstreamFilter: (mode: WorkstreamFilter) => void
  channels: Channel[]
  activeChannelId: string | null
  messages: ChannelMessage[] // messages for active channel
  orchestratorStatus: Record<string, OrchestratorRunStatus | undefined>
  loading: boolean

  loadChannels: () => Promise<void>
  selectChannel: (id: string, project?: string) => void
  createChannel: (name: string, type?: string, projectIds?: string[], collectionId?: string) => Promise<Channel | null>
  updateChannel: (id: string, updates: { name?: string; collection_id?: string; project_ids?: string[]; auto_mode?: boolean }) => Promise<void>
  archiveChannel: (id: string) => Promise<void>
  deleteChannel: (id: string) => Promise<void>
  loadMessages: (channelId: string) => Promise<void>
  postMessage: (channelId: string, content: string, role?: string, metadata?: Record<string, unknown>) => Promise<ChannelMessage | null>
  toggleAutoMode: (channelId: string) => Promise<void>
  setOrchestratorStatus: (channelId: string, status: Partial<OrchestratorRunStatus> & { status: OrchestratorRunStatus["status"]; stage: string }) => void
  clearOrchestratorStatus: (channelId: string) => void
}

const WORKSTREAM_FILTER_KEY = "rdc_workstream_filter"
const ACTIVE_CHANNEL_KEY = "rdc_active_channel_id"

let messageRequest = 0

export const useChannelStore = create<ChannelState>((set, get) => ({
  channels: [],
  activeChannelId: localStorage.getItem(ACTIVE_CHANNEL_KEY),
  workstreamFilter: localStorage.getItem(WORKSTREAM_FILTER_KEY) === "active" ? "active" : "all",
  setWorkstreamFilter: (mode) => {
    localStorage.setItem(WORKSTREAM_FILTER_KEY, mode)
    set({ workstreamFilter: mode })
  },
  messages: [],
  orchestratorStatus: {},
  loading: false,

  loadChannels: async () => {
    set({ loading: true })
    try {
      const data = await GET<Channel[]>("/channels")
      const channels = data ?? []
      set({ channels, loading: false })

      const current = get().activeChannelId
      // If we have a saved channel, validate it still exists
      if (current && channels.some((c) => c.id === current)) {
        // Restore — load messages for the persisted channel
        get().loadMessages(current)
        return
      }

      // Auto-select a channel if none is active or saved one is gone
      if (channels.length > 0) {
        const nonSystem = channels.find((c) => c.type !== "system")
        const system = channels.find((c) => c.type === "system")
        const pick = nonSystem || system
        if (pick) get().selectChannel(pick.id)
      }
    } catch {
      set({ loading: false })
    }
  },

  selectChannel: (id, project) => {
    const ch = get().channels.find((c) => c.id === id)
    const linkedProject = project && ch?.project_names?.includes(project) ? project : ch?.project_names?.[0] ?? null
    const prevId = get().activeChannelId
    localStorage.setItem(ACTIVE_CHANNEL_KEY, id)
    set({ activeChannelId: id, messages: [] })
    // When switching to a different workstream, land on an active terminal/log
    // in the target workstream if one exists; otherwise reset to "control".
    if (prevId !== id) {
      void Promise.all([
        import("@/stores/ui-store"),
        import("@/stores/terminal-store"),
        import("@/stores/state-store"),
        import("@/stores/logs-store"),
        import("@/features/workbench/workstream-workbench"),
      ]).then(([
        { useUIStore },
        { useTerminalStore },
        { useStateStore },
        { useLogsStore },
        { filterWorkstreamTerminals },
      ]) => {
        // Ignore if user already switched away again
        if (get().activeChannelId !== id) return

        const ui = useUIStore.getState()
        const termStore = useTerminalStore.getState()
        const { terminals, terminalChannels } = useStateStore.getState()
        const wsTerminals = filterWorkstreamTerminals(
          terminals,
          ch,
          id,
          terminalChannels,
          linkedProject,
        )
        const activeTerm =
          wsTerminals.find((t) => t.waiting_for_input) ||
          wsTerminals.find((t) => t.status === "running") ||
          wsTerminals[0]

        if (activeTerm) {
          ui.resetWorkbenchView()
          termStore.setActiveTerminalId(activeTerm.id)
          ui.openTerminalTab(activeTerm.id)
          return
        }

        const wsLog = useLogsStore.getState().panes.find((p) => p.channelId === id)
        if (wsLog) {
          ui.resetWorkbenchView()
          termStore.setActiveTerminalId(null)
          ui.setWorkbenchTab(`log:${wsLog.id}`)
          return
        }

        ui.resetWorkbenchView()
        termStore.setActiveTerminalId(null)
      })
    }
    // Sync currentProject to this channel's project so the rest of the UI
    // (actions panel, terminal filter, orchestrator context) matches.
    // System/ephemeral channels with no linked project clear the selection.
    // Lazy import to avoid a channel-store ↔ project-store ↔ state-store cycle.
    void import("@/stores/project-store").then(({ useProjectStore }) => {
      if (get().activeChannelId !== id) return
      const projectStore = useProjectStore.getState()
      if (linkedProject !== projectStore.currentProject) {
        projectStore.selectProject(linkedProject)
      }
    })
    get().loadMessages(id)
  },

  createChannel: async (name, type = "ephemeral", projectIds = [], collectionId = "general") => {
    try {
      const ch = await POST<Channel>("/channels", {
        name,
        type,
        project_ids: projectIds,
        collection_id: collectionId,
      })
      if (ch) {
        set((s) => ({ channels: [ch, ...s.channels] }))
      }
      return ch ?? null
    } catch {
      return null
    }
  },

  updateChannel: async (id, updates) => {
    try {
      await PATCH(`/channels/${id}`, updates)
      await get().loadChannels()
    } catch {
      // ignore
    }
  },

  archiveChannel: async (id) => {
    await POST(`/channels/${id}/archive`, {})
    set((s) => ({
      channels: s.channels.filter((c) => c.id !== id),
      activeChannelId: s.activeChannelId === id ? null : s.activeChannelId,
    }))
  },

  deleteChannel: async (id) => {
    await DEL(`/channels/${id}`)
    set((s) => ({
      channels: s.channels.filter((c) => c.id !== id),
      activeChannelId: s.activeChannelId === id ? null : s.activeChannelId,
      messages: s.activeChannelId === id ? [] : s.messages,
    }))
  },

  loadMessages: async (channelId) => {
    if (channelId !== get().activeChannelId) return
    const request = ++messageRequest
    try {
      const data = await GET<ChannelMessage[]>(`/channels/${channelId}/messages?limit=100`)
      if (request === messageRequest && channelId === get().activeChannelId) {
        set({ messages: data ?? [] })
      }
    } catch {
      // Keep the current workstream visible if a background refresh fails.
    }
  },

  postMessage: async (channelId, content, role = "user", metadata) => {
    try {
      const msg = await POST<ChannelMessage>(`/channels/${channelId}/messages`, {
        content,
        role,
        ...(metadata ? { metadata } : {}),
      })
      if (msg && channelId === get().activeChannelId) {
        set((s) => s.messages.some((m) => m.id === msg.id) ? s : { messages: [...s.messages, msg] })
      }
      return msg ?? null
    } catch {
      return null
    }
  },

  toggleAutoMode: async (channelId) => {
    const ch = get().channels.find((c) => c.id === channelId)
    if (!ch) return
    await PATCH(`/channels/${channelId}`, { auto_mode: !ch.auto_mode })
    set((s) => ({
      channels: s.channels.map((c) =>
        c.id === channelId ? { ...c, auto_mode: !ch.auto_mode } : c
      ),
    }))
  },

  setOrchestratorStatus: (channelId, next) => {
    const now = Date.now()
    set((s) => {
      const prev = s.orchestratorStatus[channelId]
      return {
        orchestratorStatus: {
          ...s.orchestratorStatus,
          [channelId]: {
            status: next.status,
            stage: next.stage,
            startedAt: next.startedAt ?? prev?.startedAt ?? now,
            lastHeartbeatAt: next.lastHeartbeatAt ?? now,
            prompt: next.prompt ?? prev?.prompt,
            error: next.error,
          },
        },
      }
    })
  },

  clearOrchestratorStatus: (channelId) => {
    set((s) => {
      if (!s.orchestratorStatus[channelId]) return s
      const next = { ...s.orchestratorStatus }
      delete next[channelId]
      return { orchestratorStatus: next }
    })
  },
}))
