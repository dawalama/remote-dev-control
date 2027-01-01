import { useMemo, useRef, useState } from "react"
import { ArrowDownToLine, Search, X } from "lucide-react"
import { useMountEffect } from "@/hooks/use-mount-effect"
import { useUIStore } from "@/stores/ui-store"

export interface LogPage {
  text: string
  before?: number
  partial?: boolean
}

interface LogReaderProps {
  label: string
  read: (before: number, signal: AbortSignal) => Promise<LogPage>
  refreshMs?: number
  empty?: string
}

// Display-only. Data providers return plain text, never a terminal or input handler.
export function LogReader({ read, label, refreshMs, empty = "No terminal output yet." }: LogReaderProps) {
  const toast = useUIStore((s) => s.toast)
  const lastText = useRef("")
  const [output, setOutput] = useState("")
  const [loading, setLoading] = useState(true)
  const [before, setBefore] = useState(0)
  const [expanded, setExpanded] = useState(false)
  const [partial, setPartial] = useState(false)
  const [loadingAll, setLoadingAll] = useState(false)
  const request = useRef<AbortController | null>(null)
  const [searching, setSearching] = useState(false)
  const [fits, setFits] = useState(false)
  const readingOffset = useRef(0)
  const [search, setSearch] = useState("")
  const scrollRef = useRef<HTMLPreElement | null>(null)

  // Apply scroll targets after React commits the new text and toolbar height.
  const pendingScroll = useRef<((el: HTMLPreElement) => void) | null>(null)
  const attachScroll = (el: HTMLPreElement | null) => {
    scrollRef.current = el
    if (el && !searching && before) setFits(el.scrollHeight <= el.clientHeight)
    if (el && pendingScroll.current) {
      pendingScroll.current(el)
      pendingScroll.current = null
    }
  }

  const atBottom = () => {
    const el = scrollRef.current
    return !el || el.scrollHeight - el.clientHeight - el.scrollTop <= 2
  }

  const load = async (mode: "latest" | "scroll" | "all" | "poll") => {
    request.current?.abort()
    const controller = new AbortController()
    request.current = controller
    const { signal } = controller
    const prepend = mode === "scroll" || mode === "all"
    const refreshExpanded = mode === "latest" && expanded
    const stick = !prepend && atBottom()
    if (mode !== "poll") setLoading(true)
    setLoadingAll(mode === "all")
    try {
      let cursor = prepend ? before : 0
      const chunks: string[] = []
      let partialPage = prepend && partial
      do {
        const page = await read(cursor, signal)
        if (signal.aborted) return
        if (page.text?.trim()) chunks.push(page.text)
        const next = page.before ?? 0
        partialPage ||= !!page.partial
        if (cursor && next >= cursor) throw new Error("Invalid history offset")
        cursor = next
      } while (cursor && (!chunks.length || mode === "all" || (refreshExpanded && cursor > before)))

      const el = scrollRef.current
      if (prepend && output) chunks.unshift(output)
      const text = chunks.reverse().join("\n")
      if (mode === "poll" && text === lastText.current) return
      lastText.current = text
      setOutput(text)
      setExpanded(prepend || refreshExpanded)
      setBefore(cursor)
      setPartial(partialPage)
      if (prepend && el) {
        const height = el.scrollHeight
        const top = el.scrollTop
        pendingScroll.current = node => {
          const previousStart = node.scrollHeight - height
          node.scrollTop = mode === "scroll" ? previousStart + top : 0
        }
      } else if (stick && atBottom()) pendingScroll.current = jumpBottom
    } catch {
      if (!signal.aborted && mode !== "poll") toast("Failed to load log", "error")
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
    const timer = refreshMs && window.setInterval(() => {
      if (!request.current && document.visibilityState === "visible") void load("poll")
    }, refreshMs)
    return () => {
      request.current?.abort()
      window.clearInterval(timer)
    }
  })

  const query = search.trim().toLowerCase()
  const visibleText = useMemo(() => query
    ? output.split("\n").filter((line) => line.toLowerCase().includes(query)).join("\n")
    : output, [query, output])

  const openSearch = () => {
    const el = scrollRef.current
    if (el) readingOffset.current = el.scrollHeight - el.clientHeight - el.scrollTop
    setSearching(true)
  }

  const closeSearch = () => {
    if (loadingAll) request.current?.abort()
    pendingScroll.current = el => {
      el.scrollTop = el.scrollHeight - el.clientHeight - readingOffset.current
    }
    setSearch("")
    setSearching(false)
  }

  const jumpBottom = () => {
    if (scrollRef.current) {
      scrollRef.current.scrollTop = scrollRef.current.scrollHeight
    }
  }

  return (
    <div className="@container flex flex-1 min-w-0 min-h-0 flex-col overflow-hidden bg-[#11131a]">
      <div className="flex shrink-0 items-center gap-1 border-b border-gray-800 px-2 py-1">
        {searching ? (
          <>
            <input
              autoFocus
              type="search"
              aria-label="Filter log lines"
              placeholder="Search log"
              className="min-h-11 min-w-0 flex-1 rounded bg-gray-800 px-3 text-base text-gray-100"
              value={search}
              onChange={event => {
                pendingScroll.current = el => { el.scrollTop = 0 }
                setSearch(event.target.value)
              }}
              onKeyDown={event => {
                if (event.key === "Escape") {
                  event.preventDefault()
                  event.stopPropagation()
                  closeSearch()
                }
              }}
            />
            <button type="button" className="btn-touch min-h-11 min-w-11" aria-label="Close search" onClick={closeSearch}>
              <X className="mx-auto size-5" />
            </button>
          </>
        ) : (
          <button type="button" className="btn-touch inline-flex min-h-11 items-center gap-2 px-2 text-sm text-gray-300" onClick={openSearch}>
            <Search className="size-4" /> Search
          </button>
        )}
        {!searching && before > 0 && fits && (
          <button type="button" className="min-h-11 text-sm text-blue-300" disabled={loading}
            onClick={() => void load("scroll")}>
            Load earlier
          </button>
        )}
        <button
          type="button"
          aria-label="Go to bottom"
          title="Go to bottom"
          className="btn-touch ml-auto min-h-11 min-w-11 text-gray-300"
          onClick={() => {
            jumpBottom()
            if (!searching && !request.current) void load("latest")
          }}
        >
          <ArrowDownToLine className="mx-auto size-5" />
        </button>
      </div>
      {loadingAll ? (
        <button type="button" className="min-h-11 shrink-0 text-sm text-blue-300" onClick={() => request.current?.abort()}>
          Loading history… Cancel
        </button>
      ) : before > 0 && searching && (
        <button type="button" className="min-h-11 shrink-0 text-sm text-blue-300" disabled={loading}
          onClick={() => void load("all")}>
          Search all history
        </button>
      )}
      {partial && <p className="px-3 py-1 text-xs text-amber-300">Only part of this session’s history is available.</p>}
      <pre
        onScroll={event => {
          if (before && !searching && !request.current && event.currentTarget.scrollTop <= 0 && !pendingScroll.current) void load("scroll")
        }}
        ref={attachScroll}
        aria-label={label}
        tabIndex={0}
        className="terminal-log [overflow-anchor:none] h-0 flex-auto min-h-0 min-w-0 overflow-auto overscroll-contain touch-auto whitespace-pre-wrap [overflow-wrap:anywhere] p-3 text-gray-200 select-text"
      >
        {loading && !output
          ? "Loading output…"
          : visibleText || (query ? `No lines matching "${search}"` : empty)}
      </pre>
    </div>
  )
}
