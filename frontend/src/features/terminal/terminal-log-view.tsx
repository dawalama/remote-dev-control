import { useRef, useState } from "react"
import { ArrowDown, Copy, RefreshCw, Search, WrapText } from "lucide-react"
import { GET } from "@/lib/api"
import { useMountEffect } from "@/hooks/use-mount-effect"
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
  truncated: boolean
  output: string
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
  const [history, setHistory] = useState(false)
  const toast = useUIStore((s) => s.toast)
  const [output, setOutput] = useState("")
  const [loading, setLoading] = useState(true)
  const [truncated, setTruncated] = useState(false)
  const [wrap, setWrap] = useState(true)
  const [search, setSearch] = useState("")
  const scrollRef = useRef<HTMLPreElement | null>(null)

  const atBottom = () => {
    const el = scrollRef.current
    return !el || el.scrollHeight - el.clientHeight - el.scrollTop <= 2
  }

  const load = async (scrollToBottom = false, useHistory = history) => {
    setLoading(true)
    try {
      const rendered = !useHistory && readLogRef.current?.()
      if (rendered) {
        setOutput(rendered)
        setHistory(false)
        setTruncated(false)
      } else {
        const data = await GET<TerminalOutputResponse>(`/terminals/${encodeURIComponent(sessionId)}/output`)
        setOutput(data.output || "")
        setHistory(true)
        setTruncated(Boolean(data.truncated))
        if (!useHistory && !scrollToBottom) toast("No terminal text available yet", "info")
      }
      if (scrollToBottom || atBottom()) requestAnimationFrame(jumpBottom)
    } catch {
      toast("Failed to load terminal log", "error")
    } finally {
      setLoading(false)
    }
  }

  useMountEffect(() => {
    void load(true)
  })

  const query = search.trim().toLowerCase()
  const visibleText = query
    ? output.split("\n").filter((line) => line.toLowerCase().includes(query)).join("\n")
    : output

  const copyAll = () => {
    if (!navigator.clipboard?.writeText) {
      toast("Clipboard unavailable. Select the output to copy it.", "warning")
      return
    }
    void navigator.clipboard.writeText(visibleText).then(
      () => toast("Copied terminal log", "success"),
      () => toast("Copy failed", "error"),
    )
  }

  const jumpBottom = () => {
    if (scrollRef.current) {
      scrollRef.current.scrollTop = scrollRef.current.scrollHeight
    }
  }

  return (
    <div className="flex flex-1 min-w-0 min-h-0 flex-col bg-[#11131a]">
      <div className="flex flex-shrink-0 flex-wrap items-center gap-2 border-b border-gray-800 px-3 py-1.5">
        <div className="relative flex-1 min-w-[120px] max-w-sm">
          <Search className="pointer-events-none absolute left-2 top-1/2 size-3.5 -translate-y-1/2 text-gray-500" />
          <input
            type="text"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            data-no-global-intercept
            aria-label="Filter log lines"
            placeholder="Filter log lines..."
            className="w-full rounded border border-gray-700 bg-gray-900 py-1 pl-7 pr-2 text-xs text-gray-200 outline-none placeholder-gray-500 focus:border-blue-500"
          />
        </div>
        <select
          aria-label="Log source"
          disabled={loading}
          value={history ? "history" : "terminal"}
          onChange={event => void load(true, event.target.value === "history")}
          className="min-h-9 max-w-full rounded border border-gray-700 bg-gray-900 px-2 text-xs text-gray-200"
        >
          <option value="terminal">Terminal text</option>
          <option value="history">{truncated ? "History (200 KB)" : "Server history"}</option>
        </select>
        <div className="ml-auto flex flex-wrap items-center gap-1">
          <button
            type="button"
            aria-pressed={wrap}
            onClick={() => {
              if (atBottom()) requestAnimationFrame(jumpBottom)
              setWrap(!wrap)
            }}
            className="inline-flex min-h-9 items-center gap-1 rounded bg-gray-800 px-2 py-1 text-xs text-gray-300 aria-pressed:bg-blue-600 aria-pressed:text-white"
            title="Wrap long lines"
          >
            <WrapText className="size-3" />
            Wrap
          </button>
          <button
            type="button"
            disabled={loading}
            onClick={() => void load(false)}
            className="inline-flex min-h-9 items-center gap-1 rounded bg-gray-800 px-2 py-1 text-xs text-gray-300 hover:bg-gray-700"
            title="Refresh log output"
          >
            <RefreshCw className={`size-3 ${loading ? "animate-spin" : ""}`} />
            Refresh
          </button>
          <button
            type="button"
            onClick={jumpBottom}
            className="inline-flex min-h-9 items-center gap-1 rounded bg-gray-800 px-2 py-1 text-xs text-gray-300 hover:bg-gray-700"
            title="Jump to bottom"
          >
            <ArrowDown className="size-3" />
            Bottom
          </button>
          <button
            type="button"
            onClick={copyAll}
            disabled={!visibleText}
            className="inline-flex min-h-9 items-center gap-1 rounded bg-gray-800 px-2 py-1 text-xs text-gray-300 hover:bg-gray-700 disabled:opacity-40"
            title="Copy visible log"
          >
            <Copy className="size-3" />
            Copy
          </button>
        </div>
      </div>

      <pre
        ref={scrollRef}
        aria-label="Terminal output"
        tabIndex={0}
        className={`terminal-log flex-1 min-h-0 min-w-0 overflow-auto p-3 text-gray-200 select-text ${
          wrap ? "whitespace-pre-wrap [overflow-wrap:anywhere]" : "whitespace-pre"
        }`}
      >
        {loading && !output
          ? "Loading terminal output…"
          : visibleText || (query ? `No lines matching "${search}"` : "No terminal output yet.")}
      </pre>
    </div>
  )
}
