import { useUIStore } from "@/stores/ui-store"
import { SessionViewer } from "./session-viewer"

export function SessionWorkspace() {
  const sessionId = useUIStore((state) => state.viewingSessionId)
  const layout = useUIStore((state) => state.layout)
  const closeSessionViewer = useUIStore((state) => state.closeSessionViewer)
  if (!sessionId || layout === "desktop") return null

  return (
    <main className="fixed inset-0 z-[175] flex flex-col bg-gray-900 p-2 text-gray-100 sm:p-4">
      <SessionViewer key={sessionId} sessionId={sessionId} onClose={closeSessionViewer} />
    </main>
  )
}
