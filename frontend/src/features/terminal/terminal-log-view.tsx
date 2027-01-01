import { Terminal } from "@xterm/xterm"
import { Unicode11Addon } from "@xterm/addon-unicode11"
import { replayTerminalLog } from "./replay-terminal-log"
import { api } from "@/lib/api"
import { LogReader, type LogPage } from "@/components/log-reader"
import { useUIStore } from "@/stores/ui-store"

export function TerminalViewToggle({ showLog, onChange }: {
  showLog: boolean
  onChange: (showLog: boolean) => void
}) {
  return (
    <div role="group" aria-label="Terminal view" className="inline-flex shrink-0 overflow-hidden rounded-lg border border-gray-700">
      {["Terminal", "Log"].map((label) => (
        <button
          key={label}
          type="button"
          aria-pressed={showLog === (label === "Log")}
          title={label === "Log" ? "View and search terminal output" : "Live terminal"}
          onClick={() => onChange(label === "Log")}
          className="btn-touch min-h-11 bg-gray-800 px-3 text-sm font-medium text-gray-300 aria-pressed:bg-blue-600 aria-pressed:text-white"
        >
          {label}
        </button>
      ))}
    </div>
  )
}

interface TerminalOutputResponse {
  id: string
  status: string
  total_bytes: number
  start_byte?: number
  partial?: boolean
  truncated: boolean
  output: string
  source?: "agent" | "xterm" | "text"
  rows?: number
  cols?: number
}

async function displayPage(data: TerminalOutputResponse) {
  if (data.source !== "xterm" || !data.output) return data.output
  const term = new Terminal({
    rows: Math.max(1, Math.min(512, data.rows || 24)),
    cols: Math.max(2, Math.min(1024, data.cols || 120)),
    allowProposedApi: true,
    scrollback: 100_000,
  })
  term.loadAddon(new Unicode11Addon())
  term.unicode.activeVersion = "11"
  return replayTerminalLog(term, data.output)
}

/**
 * Native scrollable log view for a PTY terminal session.
 * Useful when full-screen TUI agents (agy, claude, codex) use alternate-screen
 * buffers where xterm scrollback cannot reliably scroll older output.
 */
export function TerminalLogView({ sessionId, readLogRef }: {
  sessionId: string
  readLogRef: React.RefObject<(() => string) | null>
}) {
  const toast = useUIStore(s => s.toast)
  const read = async (cursor: number, signal: AbortSignal): Promise<LogPage> => {
    const suffix = "?render=auto" + (cursor ? `&before=${cursor}` : "")
    let data: TerminalOutputResponse
    try {
      data = await api<TerminalOutputResponse>(
        `/terminals/${encodeURIComponent(sessionId)}/output${suffix}`, { signal },
      )
    } catch (error) {
      const screen = !cursor && !signal.aborted && readLogRef.current?.()
      if (!screen) throw error
      toast("History unavailable. Showing current screen.", "warning")
      return { text: screen }
    }
    signal.throwIfAborted()
    const text = await displayPage(data)
    if (!text && !cursor && !data.start_byte && data.source !== "agent") {
      const screen = readLogRef.current?.()
      if (screen) return { text: screen }
    }
    return {
      text,
      before: data.start_byte,
      partial: data.partial || (data.truncated && !data.start_byte),
    }
  }

  return <LogReader read={read} label="Terminal output" />
}
