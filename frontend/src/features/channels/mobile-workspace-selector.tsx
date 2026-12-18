import { useState, useMemo } from "react"
import { useChannelStore } from "@/stores/channel-store"
import { useProjectStore } from "@/stores/project-store"
import { useUIStore } from "@/stores/ui-store"
import { Sheet } from "@/features/mobile/sheet"
import { useWorkstreamFilter } from "./use-workstream-filter"

type FilterMode = "all" | "active"

/**
 * Mobile workstream selector — a sheet with search, collection filter,
 * and active filter for quickly finding workstreams.
 */
export function WorkspaceSelectorSheet({
  onClose,
  onSelect,
  position = "bottom",
}: {
  onClose: () => void
  onSelect: (channelId: string) => void
  position?: "bottom" | "top"
}) {
  const channels = useChannelStore((s) => s.channels)
  const activeChannelId = useChannelStore((s) => s.activeChannelId)
  const collections = useProjectStore((s) => s.collections)
  const selectCollection = useProjectStore((s) => s.selectCollection)
  const layout = useUIStore((s) => s.layout)

  const [search, setSearch] = useState("")
  const [filterMode, setFilterMode] = useState<FilterMode>("all")

  const { workstreams, visibleCollection, activeProjectNames } = useWorkstreamFilter(filterMode)
  const chooseCollection = (id: string | null) => {
    setFilterMode("all")
    selectCollection(id)
  }

  const systemChannel = useMemo(
    () => channels.find((c) => c.type === "system" || c.id === "ch-system") ?? null,
    [channels]
  )

  const showHomebase = useMemo(() => {
    if (!systemChannel) return false
    if (!search.trim()) return true
    const q = search.toLowerCase()
    return "homebase".includes(q) || "system".includes(q) || "all".includes(q)
  }, [systemChannel, search])

  const filteredChannels = useMemo(() => {
    let result = workstreams.filter((c) => c.type !== "system")

    // Search filter
    if (search.trim()) {
      const q = search.toLowerCase()
      result = result.filter((c) =>
        c.name.toLowerCase().includes(q) ||
        c.project_names?.some((n) => n.toLowerCase().includes(q))
      )
    }

    return result
  }, [workstreams, search])

  return (
    <Sheet title="Workstreams" onClose={onClose} position={position}>
      <div className="space-y-2.5">
        {/* Search */}
        <input
          autoFocus
          value={search}
          onChange={(e) => setSearch(e.target.value)}
          placeholder="Search workstreams..."
          className="w-full px-3 py-2 text-sm bg-gray-800 border border-gray-700 rounded-lg text-gray-200 outline-none focus:border-blue-500 min-h-[40px]"
        />

        {/* Filters */}
        <div className={layout === "kiosk" ? "flex items-center gap-2 overflow-x-auto pb-1" : "flex items-center gap-2"}>
          {layout === "kiosk" ? (
            <>
              <button
                onClick={() => chooseCollection(null)}
                className={`px-3 py-1.5 text-xs rounded-full whitespace-nowrap border min-h-[34px] ${
                  !visibleCollection
                    ? "bg-blue-600 text-white border-blue-500"
                    : "bg-gray-800 text-gray-300 border-gray-700"
                }`}
              >
                All
              </button>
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
                  <button
                    key={c.id}
                    onClick={() => chooseCollection(c.id)}
                    className={`px-3 py-1.5 text-xs rounded-full whitespace-nowrap border min-h-[34px] ${
                      visibleCollection === c.id
                        ? "bg-blue-600 text-white border-blue-500"
                        : "bg-gray-800 text-gray-300 border-gray-700"
                    }`}
                  >
                    {c.name} ({roleLabel})
                  </button>
                )
              })}
            </>
          ) : (
            <select
              value={visibleCollection ?? ""}
              onChange={(e) => chooseCollection(e.target.value || null)}
              className="flex-1 min-w-0 px-2.5 py-1.5 text-xs bg-gray-800 border border-gray-700 rounded-lg text-gray-300 outline-none min-h-[34px]"
            >
              <option value="">All Collections</option>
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
          )}

          {/* Active toggle */}
          <button
            onClick={() => setFilterMode(filterMode === "all" ? "active" : "all")}
            className={`px-3 py-1.5 text-xs rounded-lg whitespace-nowrap flex-shrink-0 min-h-[34px] border transition-colors ${
              filterMode === "active"
                ? "bg-emerald-700 text-white border-emerald-500"
                : "bg-gray-800 text-gray-400 border-gray-700 hover:text-gray-200"
            }`}
          >
            Active only
          </button>
        </div>

        {/* List */}
        <div className="space-y-1.5 max-h-[50vh] overflow-auto">
          {showHomebase && systemChannel && (
            <button
              type="button"
              onClick={() => {
                onSelect(systemChannel.id)
                useUIStore.getState().setViewingSessionId(null)
                onClose()
              }}
              className={`w-full flex items-center gap-3 px-3 py-2.5 text-left rounded-lg min-w-0 transition-colors ${
                activeChannelId === systemChannel.id || !activeChannelId
                  ? "bg-blue-600/20 border border-blue-500/40"
                  : "bg-gray-800/90 border border-gray-700/50 hover:bg-gray-750"
              }`}
            >
              <span className="w-2 h-2 rounded-full flex-shrink-0 bg-blue-400" />
              <div className="flex-1 min-w-0">
                <div className="text-sm font-semibold text-blue-200 truncate">HomeBase</div>
                <div className="text-[11px] text-gray-400 truncate">
                  Whole-machine overview &amp; cross-project chat
                </div>
              </div>
            </button>
          )}
          {filteredChannels.map((ch) => {
            const isActive = ch.id === activeChannelId
            const hasActivity = ch.project_names?.some((n) => activeProjectNames.has(n))

            const label = ch.name.replace(/^#/, "")
            return (
              <button
                key={ch.id}
                type="button"
                onClick={() => {
                  onSelect(ch.id)
                  useUIStore.getState().setViewingSessionId(null)
                  onClose()
                }}
                className={`w-full flex items-center gap-3 px-3 py-2.5 text-left rounded-lg min-w-0 transition-colors ${
                  isActive
                    ? "bg-blue-600/20 border border-blue-500/30"
                    : "bg-gray-800 hover:bg-gray-750"
                }`}
              >
                <span className={`w-2 h-2 rounded-full flex-shrink-0 ${
                  hasActivity ? "bg-green-500" : "bg-gray-700"
                }`} />
                <div className="flex-1 min-w-0">
                  <div className="text-sm text-gray-200 truncate">
                    {label}
                  </div>
                  {ch.project_names && ch.project_names.length > 0 && (
                    <div className="text-[10px] text-gray-500 truncate">
                      {ch.project_names.join(", ")}
                    </div>
                  )}
                </div>
                {ch.auto_mode && (
                  <span className="text-[9px] text-yellow-500">Auto</span>
                )}
              </button>
            )
          })}
          {!showHomebase && filteredChannels.length === 0 && (
            <p className="text-xs text-gray-600 text-center py-4">
              {search ? "No matching workstreams" : filterMode === "active" ? "No active workstreams" : "No workstreams yet"}
            </p>
          )}
        </div>
      </div>
    </Sheet>
  )
}
