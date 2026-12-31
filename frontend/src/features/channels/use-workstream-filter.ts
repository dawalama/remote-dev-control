import { useMemo } from "react"
import { isCollectionVisible } from "@/components/collection-picker"
import { useChannelStore, type Channel } from "@/stores/channel-store"
import { useProjectStore } from "@/stores/project-store"
import { useStateStore } from "@/stores/state-store"

export function isChannelActive(channel: Channel, projects: Set<string>) {
  return channel.type !== "system" && channel.project_names.some((name) => projects.has(name))
}

export function useWorkstreamFilter() {
  const mode = useChannelStore((s) => s.workstreamFilter)
  const setFilterMode = useChannelStore((s) => s.setWorkstreamFilter)
  const channels = useChannelStore((s) => s.channels)
  const collections = useProjectStore((s) => s.collections)
  const collection = useProjectStore((s) => s.currentCollection)
  const terminals = useStateStore((s) => s.terminals)
  const actions = useStateStore((s) => s.actions)
  const agents = useStateStore((s) => s.agents)
  const activeProjectNames = useMemo(() => {
    const names = new Set<string>()
    for (const item of [...terminals, ...actions]) {
      if (item.status === "running" && item.project) names.add(item.project)
    }
    for (const agent of agents) {
      if (["spawning", "running", "working", "waiting", "testing"].includes(agent.status)) {
        names.add(agent.project)
      }
    }
    return names
  }, [terminals, actions, agents])

  const visibleCollection = mode === "active" ? null : collection
  const workstreams = useMemo(() => channels.filter((ch) => {
    if (ch.type === "system") return true
    if (!isCollectionVisible(ch.collection_id, collections)) return false
    if (mode === "active") return isChannelActive(ch, activeProjectNames)
    return !visibleCollection || ch.collection_id === visibleCollection
  }), [channels, collections, mode, activeProjectNames, visibleCollection])
  return { filterMode: mode, setFilterMode, workstreams, visibleCollection, activeProjectNames }
}
