import { useRef, useState } from "react"
import { ArrowDown, Copy, RefreshCw, Search, WrapText } from "lucide-react"
import { api } from "@/lib/api"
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
  start_byte?: number
  partial?: boolean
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
  const [history, setHistory] = useState(true)
  const toast = useUIStore((s) => s.toast)
  const [output, setOutput] = useState("")
  const [loading, setLoading] = useState(true)
  const [before, setBefore] = useState(0)
  const [expanded, setExpanded] = useState(false)
  const [partial, setPartial] = useState(false)
  const [loadingAll, setLoadingAll] = useState(false)
  const request = useRef<AbortController | null>(null)
  const [wrap, setWrap] = useState(true)
  const [search, setSearch] = useState("")
  const scrollRef = useRef<HTMLPreElement | null>(null)

  const atBottom = () => {
    const el = scrollRef.current
    return !el || el.scrollHeight - el.clientHeight - el.scrollTop <= 2
  }

  const load = async (mode: "latest" | "earlier" | "all" | "screen") => {
    request.current?.abort()
    const controller = new AbortController()
    request.current = controller
    const { signal } = controller
    const prepend = mode === "earlier" || mode === "all"
    const refreshExpanded = mode === "latest" && expanded
    const stick = !prepend && (atBottom() || (mode === "latest" && !history))
    setLoading(true)
    setLoadingAll(mode === "all" || refreshExpanded)
    try {
      if (mode === "screen") {
        const rendered = readLogRef.current?.()
        if (!rendered) {
          toast("No terminal text available yet", "info")
          return
        }
        setOutput(rendered)
        setHistory(false)
        setExpanded(false)
        setBefore(0)
        setPartial(false)
      } else {
        let cursor = prepend ? before : 0
        const chunks: string[] = []
        let incomplete = false
        do {
          const suffix = cursor ? `?before=${cursor}` : ""
          const data = await api<TerminalOutputResponse>(
            `/terminals/${encodeURIComponent(sessionId)}/output${suffix}`, { signal },
          )
          if (signal.aborted) return
          if (data.output) chunks.push(data.output)
          const next = data.start_byte ?? 0
          incomplete ||= !!data.partial || (data.truncated && !next)
          if (cursor && next >= cursor) throw new Error("Invalid history offset")
          cursor = next
        } while (cursor && (mode === "all" || (refreshExpanded && cursor > before)))

        const el = scrollRef.current
        const height = el?.scrollHeight ?? 0
        const top = el?.scrollTop ?? 0
        if (prepend && output) chunks.unshift(output)
        setOutput(chunks.reverse().join("\n"))
        setHistory(true)
        setExpanded(prepend || refreshExpanded)
        setBefore(cursor)
        setPartial(incomplete || (prepend && partial))
        if (prepend && el) requestAnimationFrame(() => {
          if (!signal.aborted) el.scrollTop = mode === "all" ? 0 : top + el.scrollHeight - height
        })
      }
      if (stick) requestAnimationFrame(() => { if (!signal.aborted) jumpBottom() })
    } catch {
      if (signal.aborted) return
      const screen = !output && readLogRef.current?.()
      if (screen) {
        setHistory(false)
        setOutput(screen)
        toast("History unavailable. Showing current screen.", "warning")
      } else toast("Failed to load terminal log", "error")
    } finally {
      if (request.current === controller) {
        request.current = null
        setLoading(false)
        setLoadingAll(false)
      }
    }
  }

  useMountEffect(() => {
    void load("latest")
    return () => request.current?.abort()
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
          onChange={event => void load(event.target.value === "history" ? "latest" : "screen")}
          className="min-h-9 max-w-full rounded border border-gray-700 bg-gray-900 px-2 text-xs text-gray-200"
        >
          <option value="history">Session history</option>
          <option value="terminal">Terminal text</option>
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
            onClick={() => void load(history ? "latest" : "screen")}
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

      {(before > 0 || loadingAll) && (
        <div className="flex flex-wrap items-center gap-x-3 bg-gray-900 px-3 text-xs text-gray-300">
          {loadingAll ? (
            <button type="button" className="min-h-10" onClick={() => request.current?.abort()}>
              Loading history… Cancel
            </button>
          ) : (
            <>
              <button type="button" disabled={loading} className="min-h-10 text-blue-300" onClick={() => void load("earlier")}>
                Load earlier
              </button>
              <button type="button" disabled={loading} className="min-h-10 text-blue-300" onClick={() => void load("all")}>
                {query ? "Search all history" : "Load all history"}
              </button>
              <span>{query ? "Filtering loaded lines" : "Older output available"}</span>
            </>
          )}
        </div>
      )}
      {partial && <p className="px-3 py-1 text-xs text-amber-300">Only part of this session’s history is available.</p>}
      <pre
        onScroll={event => {
          if (before && !query && !request.current && event.currentTarget.scrollTop <= 0) void load("earlier")
        }}
        ref={scrollRef}
        aria-label="Terminal output"
        tabIndex={0}
        className={`terminal-log [overflow-anchor:none] flex-1 min-h-0 min-w-0 overflow-auto p-3 text-gray-200 select-text ${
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
