import { useRef, useState } from "react"
import { AlertCircle, X } from "lucide-react"
import { buildTerminalTabLabels } from "@/features/workbench/workstream-workbench"
import { DELETE, POST } from "@/lib/api"
import { useAuthStore } from "@/stores/auth-store"
import { useStateStore } from "@/stores/state-store"

export function SessionErrors() {
  const terminals = useStateStore((s) => s.terminals)
  const agents = useStateStore((s) => s.agents)
  const canStop = useAuthStore((s) => s.hasPermission("agents.stop"))
  const canRemove = useAuthStore((s) => s.hasPermission("terminals.control"))
  const dialog = useRef<HTMLDialogElement>(null)
  const [confirm, setConfirm] = useState("")
  const [pending, setPending] = useState(false)
  const [message, setMessage] = useState("")

  const running = terminals.filter((t) => t.status === "running")
  const projects = new Set(running.map((t) => t.project))
  const failed = terminals.filter((t) => t.status === "error")
  const labels = buildTerminalTabLabels(failed)
  const items = [
    ...failed.map((t) => ({
      key: `terminal-${t.id}`, project: t.project, label: labels.get(t.id)?.label,
      kind: "Terminal", action: "Remove tab", pid: t.pid,
      allowed: canRemove,
      cleanup: () => DELETE(`/terminals/${encodeURIComponent(t.id)}/error`),
    })),
    ...agents.filter((a) => a.status === "error").map((a) => ({
      key: `agent-${a.project}`, project: a.project, label: a.provider,
      kind: "Agent", action: "Clear error", pid: a.pid,
      allowed: canStop,
      cleanup: () => POST(`/agents/${encodeURIComponent(a.project)}/clear-error`),
    })),
  ]

  const cleanup = async (item: typeof items[number]) => {
    setPending(true)
    setMessage("")
    try {
      await item.cleanup()
      setMessage(item.kind === "Agent" ? "Agent marked stopped. Logs retained." : "Failed terminal removed.")
    } catch (error) {
      const code = error instanceof Error ? error.message.match(/^API (\d+)/)?.[1] : null
      const reasons: Record<string, string> = {
        "403": "You don’t have permission to clear this entry.",
        "404": "Entry or cleanup route unavailable. Refresh RDC and check the server version.",
        "405": "Restart the RDC server to load the cleanup routes.",
        "409": "Session changed or a process is still attached. Refresh before trying again.",
      }
      setMessage(reasons[code ?? ""] ?? "Could not clear this error. Check your connection to RDC.")
    } finally {
      setConfirm("")
      setPending(false)
    }
  }

  return (
    <>
      {items.length > 0 && (
        <button type="button" className="inline-flex shrink-0 items-center gap-1 rounded-lg border border-red-500/40 bg-red-500/10 px-2 py-2 text-xs text-red-300"
          onClick={() => { setConfirm(""); setMessage(""); dialog.current?.showModal() }}>
          <AlertCircle className="h-4 w-4" /> Errors ({items.length})
        </button>
      )}
      <dialog ref={dialog} aria-label="Session errors" className="fixed m-auto w-[min(92vw,30rem)] max-h-[80dvh] rounded-xl border border-gray-700 bg-gray-900 p-4 text-left text-gray-100 backdrop:bg-black/60">
        <div className="flex items-center justify-between">
          <h2 className="text-base font-semibold">Session errors</h2>
          <button type="button" aria-label="Close errors" className="p-2" onClick={() => dialog.current?.close()}><X className="h-5 w-5" /></button>
        </div>
        <p className="mb-3 text-xs text-gray-400">
          {running.length} running {running.length === 1 ? "terminal" : "terminals"} across {projects.size} {projects.size === 1 ? "project" : "projects"}
        </p>
        {items.map((item) => (
          <div key={item.key} className="flex flex-wrap items-center justify-between gap-2 border-t border-gray-700 py-3 text-sm">
            <div className="min-w-0">
              <div className="break-all font-medium">{item.project}</div>
              <div className="text-xs text-gray-400">{item.kind} · {item.label} · <span className="text-red-300">Error</span></div>
            </div>
            {item.pid != null ? <span className="text-xs text-amber-300">Process still attached</span> :
              item.allowed && (confirm === item.key ? (
                <div className="w-full text-xs">
                  <p className="text-gray-300">{item.kind === "Agent" ? "Mark this agent stopped and keep its logs?" : "Remove this failed tab and its scrollback?"}</p>
                  <div className="mt-2 flex justify-end gap-3">
                    <button disabled={pending} onClick={() => setConfirm("")}>Cancel</button>
                    <button className="rounded-lg bg-red-700 px-3 py-2 text-white" disabled={pending} onClick={() => cleanup(item)}>Confirm</button>
                  </div>
                </div>
              ) : (
                <button disabled={pending} className="rounded-lg bg-gray-700 px-3 py-2 text-xs" onClick={() => { setConfirm(item.key); setMessage("") }}>{item.action}</button>
              ))}
          </div>
        ))}
        <p role="status" className="text-sm text-gray-300">{message || (!items.length && "No session errors.")}</p>
      </dialog>
    </>
  )
}
