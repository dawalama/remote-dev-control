import { SettingsDialog } from "@/components/settings-dialog"
import { Button } from "@/components/ui/button"
import { useState } from "react"
import { GET, POST, DELETE as DEL } from "@/lib/api"
import { useUIStore } from "@/stores/ui-store"
import { useProcessStore } from "@/stores/process-store"
import { useMountEffect } from "@/hooks/use-mount-effect"

interface PortAssignment {
  project: string
  service: string
  port: number
  in_use?: boolean
  active?: boolean
  process_id?: string | null
}

export function PortAssignmentsModal({ onClose }: { onClose: () => void }) {
  const toast = useUIStore((s) => s.toast)
  const loadProcesses = useProcessStore((s) => s.loadProcesses)
  const [ports, setPorts] = useState<PortAssignment[]>([])
  const [edits, setEdits] = useState<Record<string, number>>({}) // key: "project/service" → port
  const [failed, setFailed] = useState(false)
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)

  const loadPorts = async () => {
    setFailed(false)
    setLoading(true)
    try {
      const data = await GET<PortAssignment[]>("/ports")
      setPorts(data)
      const initial: Record<string, number> = {}
      data.forEach((p) => {
        initial[`${p.project}/${p.service}`] = p.port
      })
      setEdits(initial)
    } catch {
      setFailed(true)
    }
    setLoading(false)
  }

  useMountEffect(() => {
    void loadPorts()
  })

  // Detect conflicts
  const portCounts: Record<number, string[]> = {}
  Object.entries(edits).forEach(([key, port]) => {
    if (!port) return
    if (!portCounts[port]) portCounts[port] = []
    portCounts[port].push(key)
  })
  const conflicts = Object.entries(portCounts).filter(([, keys]) => keys.length > 1)

  // Group by project
  const byProject: Record<string, PortAssignment[]> = Object.create(null)
  ports.forEach((p) => {
    if (!byProject[p.project]) byProject[p.project] = []
    byProject[p.project].push(p)
  })

  const invalid = Object.values(edits).some((port) => !Number.isInteger(port) || port < 1 || port > 65535)
  const changed = ports.filter((p) => edits[`${p.project}/${p.service}`] !== p.port)

  const handleRemove = async (project: string, service: string) => {
    if (!confirm(`Clear the port for ${project}/${service}?`)) return
    setSaving(true)
    try {
      await DEL(`/ports/${encodeURIComponent(project)}/${encodeURIComponent(service)}`)
      toast("Port cleared", "success")
      setPorts((items) => items.filter((p) => p.project !== project || p.service !== service))
      setEdits((before) => {
        const next = { ...before }
        delete next[`${project}/${service}`]
        return next
      })
      await loadProcesses()
    } catch {
      toast("Failed to clear port", "error")
    } finally {
      setSaving(false)
    }
  }

  const handleSave = async () => {
    setSaving(true)
    try {
      let needsRestart = false
      for (const { project, service } of changed) {
        const port = edits[`${project}/${service}`]
        const res = await POST<{ needs_restart?: boolean }>("/ports/set?force=true", { project, service, port })
        if (res?.needs_restart) needsRestart = true
        setPorts((items) => items.map((p) =>
          p.project === project && p.service === service ? { ...p, port } : p
        ))
      }
      await Promise.all([loadPorts(), loadProcesses()])
      if (needsRestart) {
        toast("Ports saved & synced to Actions (restart running services to apply)", "success")
      } else {
        toast("Ports saved & synced to Actions", "success")
      }
    } catch (err) {
      const msg = err instanceof Error ? err.message : ""
      const detail = msg.match(/"detail"\s*:\s*"([^"]+)"/)?.[1] || "Failed to save ports"
      toast(detail, "error")
    } finally {
      setSaving(false)
    }
  }

  return (
    <SettingsDialog title="Port assignments" onClose={onClose} busy={saving}>
        <fieldset disabled={saving} className="min-w-0 overflow-y-auto p-4 space-y-3">
          {failed && <div role="alert">Could not load ports. <Button variant="utility" size="toolbar" onClick={loadPorts}>Retry</Button></div>}
          {loading && <p className="text-xs text-gray-500 animate-pulse">Loading...</p>}

          {/* Shared port warning (non-blocking) */}
          {conflicts.length > 0 && (
            <div className="bg-amber-900/25 border border-amber-500/40 rounded-lg p-3">
              <h4 className="text-xs font-semibold text-amber-300 mb-1">
                Shared Ports (Warning)
              </h4>
              <p className="text-[10px] text-amber-200/80 mb-1">
                You can still save — just avoid running services on the same port simultaneously.
              </p>
              {conflicts.map(([port, keys]) => (
                <p key={port} className="text-[10px] text-amber-300">
                  Port {port}: {keys.join(", ")}
                </p>
              ))}
            </div>
          )}

          {/* Port list by project */}
          {Object.entries(byProject).map(([project, assignments]) => (
            <div key={project}>
              <h4 className="text-xs font-semibold text-gray-400 mb-1">{project}</h4>
              <div className="space-y-1">
                {assignments.map((p) => {
                  const key = `${p.project}/${p.service}`
                  return (
                    <div key={key} className="flex items-center gap-2">
                      <span
                        className={`w-2 h-2 rounded-full flex-shrink-0 ${p.active ? "bg-green-500" : "bg-gray-500"}`}
                      />
                      <span className="text-xs text-gray-300 flex-1 min-w-0 truncate">
                        {p.service}
                      </span>
                      <input
                        type="number" min={1} max={65535}
                        aria-label={`Port for ${key}`}
                        className="w-20 bg-gray-900 border border-gray-600 rounded px-2 py-0.5 text-xs text-gray-200 outline-none focus:border-blue-500"
                        value={edits[key] || ""}
                        onChange={(e) => setEdits((prev) => ({ ...prev, [key]: Number(e.target.value) }))}
                      />
                      <button
                        aria-label={`Clear port for ${key}`} className="size-9 text-gray-400 hover:text-red-400"
                        onClick={() => handleRemove(p.project, p.service)}
                      >
                        ×
                      </button>
                    </div>
                  )
                })}
              </div>
            </div>
          ))}

          {!loading && !failed && ports.length === 0 && (
            <p className="text-xs text-gray-500">No port assignments</p>
          )}
        </fieldset>
        <div className="flex flex-wrap items-center justify-between gap-2 px-4 py-3 border-t border-gray-700">
          <span className="text-xs text-gray-400">
            {invalid ? "Enter whole numbers from 1 to 65535." : "Changes sync to project actions and PORT."}
          </span>
          <Button variant="action" size="toolbar" disabled={saving || invalid || !changed.length} onClick={handleSave}>
            {saving ? "Saving…" : "Save changes"}
          </Button>
        </div>
    </SettingsDialog>
  )
}
