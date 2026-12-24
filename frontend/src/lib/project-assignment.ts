import { POST } from "@/lib/api"
import { useProjectStore } from "@/stores/project-store"
import { useChannelStore } from "@/stores/channel-store"
import { useUIStore } from "@/stores/ui-store"

export const moveImpact = "Workstreams linked only to this project move with it. Shared workstreams stay behind and lose their link to this project."

export async function moveProject(name: string, collectionId: string) {
  const result = await POST<{ knowledge_warning?: string }>(
    `/projects/${encodeURIComponent(name)}/move`, { collection_id: collectionId },
  )
  if (result.knowledge_warning) {
    useUIStore.getState().toast("Project moved, but some knowledge pages could not be moved.", "warning")
  }
}

export async function refreshAssignments() {
  const store = useProjectStore.getState()
  await Promise.all([
    store.loadProjects().catch(() => useUIStore.getState().toast("Could not refresh projects. Reload to retry.", "error")),
    store.loadCollections(),
    useChannelStore.getState().loadChannels(),
  ])
  const { currentProject, currentCollection, projects, selectProject } = useProjectStore.getState()
  const active = projects.find((p) => p.name === currentProject)
  if (active && currentCollection && active.collection_id !== currentCollection) selectProject(active.name)
}
