import { Button } from "@/components/ui/button"
import { useState, useCallback } from "react"
import { useChannelStore, type Channel } from "@/stores/channel-store"
import { useProjectStore } from "@/stores/project-store"
import { useUIStore } from "@/stores/ui-store"
import { useMountEffect } from "@/hooks/use-mount-effect"
import { CollectionsManagerModal } from "@/features/modals/collections-manager"
import { useWorkstreamFilter, isChannelActive } from "./use-workstream-filter"

type GroupMode = "flat" | "project"
type FilterMode = "all" | "active"

export function ChannelSidebar({ onAddProject }: { onAddProject?: () => void } = {}) {
  const activeChannelId = useChannelStore((s) => s.activeChannelId)
  const selectChannelRaw = useChannelStore((s) => s.selectChannel)
  const loadChannels = useChannelStore((s) => s.loadChannels)
  const createChannel = useChannelStore((s) => s.createChannel)
  const projects = useProjectStore((s) => s.projects)
  const collections = useProjectStore((s) => s.collections)
  const selectCollection = useProjectStore((s) => s.selectCollection)

  // Activity state from server

  const [groupMode, setGroupMode] = useState<GroupMode>("flat")
  const [filterMode, setFilterMode] = useState<FilterMode>("all")
  const [creating, setCreating] = useState(false)
  const [newName, setNewName] = useState("")
  const [newProjectId, setNewProjectId] = useState<string>("")
  const [newClientCollId, setNewClientCollId] = useState<string>("")
  const [collectionDialog, setCollectionDialog] = useState<"new" | "manage" | null>(null)

  useMountEffect(() => {
    loadChannels()
  })

  // When selecting a channel, also set the active project and focus its workstream goals
  const selectChannel = useCallback((channelId: string, project?: string) => {
    selectChannelRaw(channelId, project)
    useUIStore.getState().setViewingSessionId(null)
    useUIStore.getState().setSessionsHubScope("workstream")
  }, [selectChannelRaw])

  const { workstreams: filteredChannels, visibleCollection, activeProjectNames } = useWorkstreamFilter(filterMode)
  const [saving, setSaving] = useState(false)
  const effectiveCollectionId = collections.some((c) => c.id === newClientCollId)
    ? newClientCollId : visibleCollection || "general"
  const eligible = projects.filter((p) => (p.collection_id || "general") === effectiveCollectionId)
  const projectName = eligible.some((p) => p.name === newProjectId) ? newProjectId : ""

  const cancelCreate = () => {
    setNewName("")
    setNewProjectId("")
    setNewClientCollId("")
    setCreating(false)
  }

  const handleCreate = async () => {
    if (!newName.trim() || saving) return
    setSaving(true)
    const created = await createChannel(newName.trim(), projectName ? "project" : "ephemeral",
      projectName ? [projectName] : [], effectiveCollectionId)
    setSaving(false)
    if (!created) {
      useUIStore.getState().toast("Could not create workstream. Check the collection and project.", "error")
      return
    }
    setFilterMode("all")
    selectCollection(effectiveCollectionId)
    selectChannel(created.id)
    cancelCreate()
  }

  const grouped = groupMode === "project" ? groupByProject(filteredChannels) : null
  const selectedDropdownValue = visibleCollection ?? ""

  return (
    <div className="flex flex-col h-full bg-gray-900 border-r border-gray-800 w-56 flex-shrink-0">
      {/* Header with filters */}
      <div className="flex-shrink-0 border-b border-gray-800">
        {/* Collection / Client selector + create */}
        <div className="px-2 pt-2 pb-1 flex gap-1 items-center">
          <select
            value={selectedDropdownValue}
            onChange={(e) => {
              const val = e.target.value || null
              setFilterMode("all")
              selectCollection(val)
            }}
            className="flex-1 px-2 py-1 text-xs bg-gray-800 border border-gray-700 rounded text-gray-300 outline-none min-w-0"
          >
            <option value="">All Collections / Clients</option>
            {collections.map((c) => {
              const roleLabel =
                c.id === "general" || c.role === "unsorted"
                  ? "Unclassified"
                  : c.role === "own"
                  ? "Own"
                  : c.role === "client"
                  ? "Client"
                  : c.role === "personal"
                  ? "Personal"
                  : "Unclassified"
              return (
                <option key={c.id} value={c.id}>
                  {c.name} ({roleLabel})
                </option>
              )
            })}
          </select>
          <Button size="xs" variant="utility" aria-label="New collection" title="New collection"
            onClick={() => setCollectionDialog("new")}>+</Button>
          <button
            type="button"
            onClick={() => setCollectionDialog("manage")}
            className="px-1.5 py-1 text-xs bg-gray-800 hover:bg-gray-700 border border-gray-700 rounded text-gray-400 hover:text-white"
            title="Manage Collections & Clients"
          >
            ⚙️
          </button>
        </div>
        {collectionDialog && (
          <CollectionsManagerModal startNew={collectionDialog === "new"} onClose={() => setCollectionDialog(null)} />
        )}

        {/* Filter + group toggles */}
        <div className="flex items-center justify-between px-2 pb-1.5">
          <div role="group" aria-label="Workstreams" className="flex gap-0.5">
            <Button variant="toggle" size="xs" aria-pressed={filterMode === "all"} onClick={() => setFilterMode("all")}>All</Button>
            <Button variant="toggle" size="xs" aria-pressed={filterMode === "active"} onClick={() => setFilterMode("active")}>Active</Button>
          </div>
          <div className="flex items-center gap-1">
            <button
              aria-label="Group by project" aria-pressed={groupMode === "project"}
              title="Group by project"
              onClick={() => setGroupMode(groupMode === "flat" ? "project" : "flat")}
              className="text-[10px] text-gray-500 hover:text-gray-300 px-1"
            >
              {groupMode === "flat" ? "Group" : "Flat"}
            </button>
            <button
              onClick={() => setCreating(true)}
              className="text-gray-500 hover:text-gray-300 text-sm px-1"
              title="New workstream"
            >
              +
            </button>
          </div>
        </div>
      </div>

      {/* Create channel form */}
      {creating && (
        <fieldset disabled={saving} className="min-w-0 px-2 py-1.5 border-b border-gray-800 space-y-1">
          <input
            autoFocus
            value={newName}
            onChange={(e) => setNewName(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter") handleCreate()
              if (e.key === "Escape") cancelCreate()
            }}
            aria-label="Workstream name" placeholder="Workstream name"
            className="w-full px-2 py-1 text-xs bg-gray-800 border border-gray-700 rounded text-gray-200 outline-none focus:border-blue-500"
          />
          <label className="block text-xs text-gray-400">Collection
            <select value={effectiveCollectionId} className="input-cls" onChange={(e) => {
              setNewClientCollId(e.target.value)
              setNewProjectId("")
            }}>
              {collections.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
            </select>
          </label>
          <label className="block text-xs text-gray-400">Project (optional)
            <select value={projectName} className="input-cls" onChange={(e) => setNewProjectId(e.target.value)}>
              <option value="">{eligible.length ? "No project" : "No projects in collection"}</option>
              {eligible.map((p) => <option key={p.name}>{p.name}</option>)}
            </select>
          </label>
          <div className="flex gap-1">
            <Button variant="action" size="toolbar" disabled={!newName.trim()} onClick={handleCreate}>
              {saving ? "Creating…" : "Create"}
            </Button>
            <Button variant="utility" size="toolbar" onClick={cancelCreate}>Cancel</Button>
          </div>
        </fieldset>
      )}

      {/* Channel list */}
      <div className="flex-1 overflow-y-auto py-1">
        {grouped ? (
          Object.entries(grouped).map(([group, groupChannels]) => (
            <div key={group} className="mb-1">
              <div className="px-3 py-1 text-xs text-gray-400 truncate font-semibold">
                {group}
              </div>
              {groupChannels.map((ch) => (
                <ChannelItem
                  key={ch.id}
                  channel={ch}
                  active={ch.id === activeChannelId}
                  hasActivity={isChannelActive(ch, activeProjectNames)}
                  onSelect={() => selectChannel(ch.id, group)}
                  indent
                />
              ))}
            </div>
          ))
        ) : (
          filteredChannels.map((ch) => (
            <ChannelItem
              key={ch.id}
              channel={ch}
              active={ch.id === activeChannelId}
              hasActivity={isChannelActive(ch, activeProjectNames)}
              onSelect={() => selectChannel(ch.id)}
            />
          ))
        )}

        {filteredChannels.length === 0 && (
          <div className="px-3 py-4 text-xs text-gray-600 text-center">
            {filterMode === "active" ? "No active workstreams" : "No workstreams yet"}
          </div>
        )}
      </div>

      {/* Bottom actions */}
      {onAddProject && (
        <div className="flex-shrink-0 border-t border-gray-800 px-2 py-1.5">
          <button
            onClick={onAddProject}
            className="w-full px-2 py-1 text-[10px] text-gray-500 hover:text-gray-300 hover:bg-gray-800 rounded text-left"
          >
            + Add Project
          </button>
        </div>
      )}
    </div>
  )
}

// ── Channel Item ──

function ChannelItem({
  channel,
  active,
  hasActivity,
  onSelect,
  indent = false,
}: {
  channel: Channel
  active: boolean
  hasActivity: boolean
  onSelect: () => void
  indent?: boolean
}) {
  const typeIcon = {
    project: "#",
    mission: "M",
    ephemeral: "~",
    system: "S",
    event: "E",
  }[channel.type] || "#"
  const label = channel.name.replace(/^#/, "")

  return (
    <button
      type="button"
      onClick={onSelect}
      className={`w-full flex items-center gap-1.5 py-1 pr-2 text-left text-sm transition-colors ${
        indent ? "pl-5" : "pl-3"
      } ${
        active
          ? "bg-gray-800 text-white"
          : "text-gray-400 hover:text-gray-200 hover:bg-gray-800/50"
      }`}
    >
      <span className={`w-1.5 h-1.5 rounded-full flex-shrink-0 ${
        hasActivity ? "bg-green-500" : "bg-transparent"
      }`} />
      <span className="text-gray-600 text-[10px] w-3 flex-shrink-0">{typeIcon}</span>
      <span className="truncate flex-1 text-xs">{label}</span>
      {channel.auto_mode && (
        <span className="text-[9px] text-yellow-500" title="Auto-mode">A</span>
      )}
    </button>
  )
}

// ── Helpers ──

function groupByProject(channels: Channel[]): Record<string, Channel[]> {
  const groups: Record<string, Channel[]> = Object.create(null)

  const system = channels.filter((c) => c.type === "system")
  if (system.length > 0) groups["System"] = system

  for (const ch of channels) {
    if (ch.type === "system") continue
    for (const group of ch.project_names.length ? ch.project_names : ["No project"]) {
      if (!groups[group]) groups[group] = []
      groups[group].push(ch)
    }
  }

  return groups
}
