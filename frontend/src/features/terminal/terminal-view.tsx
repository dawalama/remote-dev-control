import { TerminalKeyBar } from "./terminal-key-bar"
import { useRef, useCallback, useState, type PointerEvent as ReactPointerEvent } from "react"
import { Terminal } from "@xterm/xterm"
import { FitAddon } from "@xterm/addon-fit"
import { WebLinksAddon } from "@xterm/addon-web-links"
import { WebglAddon } from "@xterm/addon-webgl"
import { SerializeAddon } from "@xterm/addon-serialize"
import { useProjectStore } from "@/stores/project-store"
import { useUIStore } from "@/stores/ui-store"
import { useTerminalStore } from "@/stores/terminal-store"
import { useMountEffect } from "@/hooks/use-mount-effect"
import { api, GET } from "@/lib/api"
import { createAuthenticatedWebSocket } from "@/lib/ws"
import type { TabId } from "@/types"
import "@xterm/xterm/css/xterm.css"

const XTERM_THEME = {
  background: "#1e1e2e",
  foreground: "#cdd6f4",
  cursor: "#f5e0dc",
  cursorAccent: "#1e1e2e",
  selectionBackground: "#585b7066",
  black: "#45475a",
  red: "#f38ba8",
  green: "#a6e3a1",
  yellow: "#f9e2af",
  blue: "#89b4fa",
  magenta: "#cba6f7",
  cyan: "#94e2d5",
  white: "#bac2de",
  brightBlack: "#585b70",
  brightRed: "#f38ba8",
  brightGreen: "#a6e3a1",
  brightYellow: "#f9e2af",
  brightBlue: "#89b4fa",
  brightMagenta: "#cba6f7",
  brightCyan: "#94e2d5",
  brightWhite: "#a6adc8",
}

interface TerminalViewProps {
  sessionId: string
  project: string
  onTextInput?: () => void
  onDisconnect?: () => void
  onSendReady?: (send: (data: string) => boolean) => void
  onRedrawReady?: (redraw: () => void) => void
  className?: string
  fontSize?: number
}

export function TerminalView(props: TerminalViewProps) {
  return <TerminalSession key={props.sessionId} {...props} />
}

function TerminalSession({
  onTextInput,
  onDisconnect,
  sessionId,
  className = "",
  fontSize = 13,
  onSendReady,
  onRedrawReady,
}: TerminalViewProps) {
  const layout = useUIStore((s) => s.layout)
  const typeHelper = useUIStore((s) => s.typeHelper)
  const containerRef = useRef<HTMLDivElement>(null)
  const termRef = useRef<Terminal | null>(null)
  const fitRef = useRef<FitAddon | null>(null)
  const serializeRef = useRef<SerializeAddon | null>(null)
  const wsRef = useRef<WebSocket | null>(null)
  const reconnectRef = useRef<{ timer: ReturnType<typeof setTimeout> | null; attempts: number }>({
    timer: null,
    attempts: 0,
  })
  const intentionalCloseRef = useRef(false)
  const isAtBottomRef = useRef(true)
  const pendingFitRef = useRef<number | null>(null)
  const startupTimersRef = useRef<number[]>([])
  const startupRafRef = useRef<number | null>(null)
  const connectStartedRef = useRef(false)
  const lastSentDimsRef = useRef<{ cols: number; rows: number } | null>(null)
  const [isAtBottom, setIsAtBottom] = useState(true)
  const [hasNewOutput, setHasNewOutput] = useState(false)

  const checkIfAtBottom = useCallback((term: Terminal) => {
    const buf = term.buffer.active
    const atBottom = buf.viewportY >= buf.baseY
    isAtBottomRef.current = atBottom
    setIsAtBottom(atBottom)
    if (atBottom) setHasNewOutput(false)
  }, [])

  const scrollToBottom = useCallback(() => {
    termRef.current?.scrollToBottom()
    isAtBottomRef.current = true
    setIsAtBottom(true)
    setHasNewOutput(false)
  }, [])

  const sendToTerminal = useCallback((data: string) => {
    const ws = wsRef.current
    if (!ws || ws.readyState !== WebSocket.OPEN) return false
    ws.send(data)
    return true
  }, [])

  const scrollLines = useCallback((lines: number) => {
    const term = termRef.current
    if (!term || !lines) return
    const tracking = term.modes.mouseTrackingMode
    if (tracking !== "none" && tracking !== "x10" && term.element) {
      // Let xterm encode the wheel event using the application's mouse protocol.
      const rect = term.element.getBoundingClientRect()
      term.element.dispatchEvent(new WheelEvent("wheel", {
        bubbles: true, cancelable: true, deltaMode: WheelEvent.DOM_DELTA_LINE,
        deltaY: Math.sign(lines), clientX: rect.left + rect.width / 2, clientY: rect.top + rect.height / 2,
      }))
    } else if (term.buffer.active.type === "alternate") {
      sendToTerminal(lines < 0 ? "\x1b[5~" : "\x1b[6~")
    } else {
      term.scrollLines(lines)
    }
  }, [sendToTerminal])

  const redraw = useCallback(() => {
    const container = containerRef.current
    const term = termRef.current
    const fit = fitRef.current
    const ws = wsRef.current
    if (!container || !term || !fit) return
    if (container.clientWidth <= 0 || container.clientHeight <= 0) return
    try { fit.fit() } catch {}
    try { term.refresh(0, Math.max(term.rows - 1, 0)) } catch {}

    if (ws?.readyState === WebSocket.OPEN && term.cols > 0 && term.rows > 0) {
      try {
        // First ensure the server knows our current dims, then ask it to
        // force a SIGWINCH via the rows-bounce in redraw_for_client.
        lastSentDimsRef.current = { cols: term.cols, rows: term.rows }
        ws.send(JSON.stringify({ type: "resize", cols: term.cols, rows: term.rows }))
        ws.send(JSON.stringify({ type: "redraw" }))
      } catch {
        // Best-effort repaint trigger only.
      }
    }
  }, [])

    // Local-only refit & repaint (never triggers a server SIGWINCH row-bounce unless dims actually changed
    // on the server — when syncServer=true, sends current dims so returning to desktop after mobile resizes
    // the PTY back, while remaining a server-side no-op if the PTY already matches).
    const localRefit = useCallback((syncServer = false) => {
    const container = containerRef.current
    const term = termRef.current
    const fit = fitRef.current
    const ws = wsRef.current
    if (!container || !term || !fit) return
    if (container.clientWidth <= 0 || container.clientHeight <= 0) return
    try { fit.fit() } catch {}
    try { term.refresh(0, Math.max(term.rows - 1, 0)) } catch {}

    if (ws?.readyState === WebSocket.OPEN && term.cols > 0 && term.rows > 0) {
      useTerminalStore.getState().setViewportDims(term.cols, term.rows)
      const prev = lastSentDimsRef.current
      if (syncServer || !prev || prev.cols !== term.cols || prev.rows !== term.rows) {
        lastSentDimsRef.current = { cols: term.cols, rows: term.rows }
        try {
          ws.send(JSON.stringify({ type: "resize", cols: term.cols, rows: term.rows }))
        } catch {}
      }
    }
  }, [])

  useMountEffect(() => { onRedrawReady?.(redraw) })

  function connectWs() {
    if (!sessionId || connectStartedRef.current) return
    connectStartedRef.current = true

    void createAuthenticatedWebSocket(`/terminals/${encodeURIComponent(sessionId)}/ws`).then((ws) => {
    if (intentionalCloseRef.current) { ws.close(); return }
    ws.binaryType = "arraybuffer"

    ws.onopen = () => {
      reconnectRef.current.attempts = 0

      const term = termRef.current
      const fit = fitRef.current

      // Fit to the current container before the handshake so we send the real
      // viewport dimensions (not xterm's default 80x24) immediately on connect.
      if (term && fit) {
        try { fit.fit() } catch {}
      }

      // Handshake: send current dimensions. Do NOT call term.reset() here —
      // the server prepends its own reset sequence on redraw, and reset()
      // would wipe xterm's local scrollback on every reconnect.
      if (term && term.cols > 0 && term.rows > 0) {
        lastSentDimsRef.current = { cols: term.cols, rows: term.rows }
        useTerminalStore.getState().setViewportDims(term.cols, term.rows)
        ws.send(JSON.stringify({ type: "resize", cols: term.cols, rows: term.rows }))
      }

      // After layout settles, refit locally and only send resize if dims changed
      const sendResizeIfChanged = () => {
        if (ws.readyState !== WebSocket.OPEN) return
        const t = termRef.current
        const f = fitRef.current
        if (t && f) {
          try { f.fit() } catch {}
          if (t.cols > 0 && t.rows > 0) {
            const prev = lastSentDimsRef.current
            if (!prev || prev.cols !== t.cols || prev.rows !== t.rows) {
              lastSentDimsRef.current = { cols: t.cols, rows: t.rows }
              ws.send(JSON.stringify({ type: "resize", cols: t.cols, rows: t.rows }))
            }
          }
        }
      }
      setTimeout(sendResizeIfChanged, 300)
      setTimeout(sendResizeIfChanged, 1200)

      // Auto-focus the terminal so keystrokes go to it immediately
      if (!onTextInput) setTimeout(() => { termRef.current?.focus() }, 100)

      // Periodically send screen snapshots to server so other clients
      // (or reconnects at different dimensions) can restore cleanly.
      // Only visible screen + small scrollback; sent every 15s to limit bandwidth.
      const snapshotInterval = setInterval(() => {
        if (ws.readyState !== WebSocket.OPEN) return
        const t = termRef.current
        const s = serializeRef.current
        if (!t || !s) return
        try {
          const data = s.serialize({ scrollback: 50 })
          if (data) {
            ws.send(JSON.stringify({
              type: "snapshot",
              cols: t.cols,
              rows: t.rows,
              data,
            }))
          }
        } catch {}
      }, 15000)

      ;(ws as WebSocket & { _snapshotInterval?: ReturnType<typeof setInterval> })._snapshotInterval = snapshotInterval

      // Bind the sender to this connection so a closed terminal cannot receive input.
      onSendReady?.((data: string) => {
        if (ws.readyState !== WebSocket.OPEN) return false
        ws.send(data)
        return true
      })
    }

    ws.onmessage = (event) => {
      const term = termRef.current
      if (!term) return

      if (event.data instanceof ArrayBuffer) {
        term.write(new Uint8Array(event.data))
      } else {
        term.write(event.data)
      }

      // xterm.js natively stays pinned to bottom when already at bottom; calling
      // scrollToBottom() synchronously on every chunk fights synchronized TUI repaints.
      if (!isAtBottomRef.current) {
        setHasNewOutput(true)
      }
    }

    ws.onclose = (event) => {
      connectStartedRef.current = false
      // Clear snapshot interval
      const si = (ws as WebSocket & { _snapshotInterval?: ReturnType<typeof setInterval> })._snapshotInterval
      if (si) clearInterval(si)

      if (intentionalCloseRef.current) return

      onDisconnect?.()
      const term = termRef.current

      // Server rejected with a terminal error — don't retry
      if (event.code === 4004) {
        term?.write("\r\n\x1b[31m● Terminal session not found.\x1b[0m\r\n")
        return
      }
      if (event.code === 4005) {
        term?.write("\r\n\x1b[31m● Terminal process has exited.\x1b[0m\r\n")
        return
      }

      // Transient disconnect — reconnect with backoff
      term?.write("\r\n\x1b[33m● Connection lost, reconnecting...\x1b[0m\r\n")
      const attempts = reconnectRef.current.attempts
      if (attempts < 10) {
        const delay = Math.min(1000 * Math.pow(2, attempts), 8000)
        reconnectRef.current.attempts++
        reconnectRef.current.timer = setTimeout(() => {
          connectWs()
        }, delay)
      } else {
        term?.write(
          "\r\n\x1b[31m● Could not reconnect after 10 attempts.\x1b[0m\r\n"
        )
      }
    }

    ws.onerror = () => {
      // onclose will handle reconnect
    }

    wsRef.current = ws
    }).catch(() => { connectStartedRef.current = false })
  }

  // Initialize xterm
  useMountEffect(() => {
    if (!containerRef.current) return

    // Reset on re-run so reconnect logic works after effect cleanup/re-init
    intentionalCloseRef.current = false
    connectStartedRef.current = false

    const term = new Terminal({
      fontSize,
      fontFamily: 'Menlo, Monaco, "Courier New", monospace',
      scrollback: 10000,
      cursorBlink: true,
      // Connected to a real Unix PTY — keep convertEol false so raw-mode TUIs
      // (Claude Code, Codex, Ink, vim) can position cursors with bare LF without
      // snapping back to column 0 and garbling typed input during streaming.
      convertEol: false,
      theme: XTERM_THEME,
    })

    const fitAddon = new FitAddon()
    const serializeAddon = new SerializeAddon()
    term.loadAddon(fitAddon)
    term.loadAddon(serializeAddon)
    term.loadAddon(new WebLinksAddon())

    term.open(containerRef.current)

    // WebGL is useful in kiosk browsers where canvas jitter is visible,
    // but on desktop refresh/reconnect it can leave the glyph layer blank
    // until a later resize. Use the default renderer outside kiosk mode.
    if (layout === "kiosk") {
      try {
        const webgl = new WebglAddon()
        webgl.onContextLoss(() => { webgl.dispose() })
        term.loadAddon(webgl)
      } catch {
        // WebGL not available — canvas renderer remains active
      }
    }

    const connectWhenReady = () => {
      if (connectStartedRef.current) return
      if (term.cols <= 0 || term.rows <= 0) return
      if (!onTextInput) term.focus()
      connectWs()
    }

    requestAnimationFrame(() => {
      try { fitAddon.fit() } catch {}
      connectWhenReady()
    })

    termRef.current = term
    fitRef.current = fitAddon
    serializeRef.current = serializeAddon

    // Track scroll position
    term.onScroll(() => checkIfAtBottom(term))

    // Keystroke forwarding — chunk large pastes to avoid PTY buffer overflow
    const CHUNK_SIZE = 256
    const CHUNK_DELAY = 5 // ms between chunks
    let chunkQueue: string[] = []
    let chunking = false

    const flushChunks = () => {
      const ws = wsRef.current
      if (!ws || ws.readyState !== WebSocket.OPEN) { chunkQueue = []; chunking = false; return }
      const chunk = chunkQueue.shift()
      if (chunk) {
        ws.send(chunk)
        setTimeout(flushChunks, CHUNK_DELAY)
      } else {
        chunking = false
      }
    }

    term.onBinary((data) => {
      const ws = wsRef.current
      if (ws?.readyState === WebSocket.OPEN) ws.send(Uint8Array.from(data, (c) => c.charCodeAt(0)))
    })
    term.onData((data) => {
      const ws = wsRef.current
      if (!ws || ws.readyState !== WebSocket.OPEN) return

      if (data.length <= CHUNK_SIZE) {
        // Normal keystroke — send immediately
        ws.send(data)
      } else {
        // Large paste — chunk it
        for (let i = 0; i < data.length; i += CHUNK_SIZE) {
          chunkQueue.push(data.slice(i, i + CHUNK_SIZE))
        }
        if (!chunking) {
          chunking = true
          flushChunks()
        }
      }
    })

    // ResizeObserver — debounce via rAF to avoid firing with stale/zero
    // dimensions during layout transitions (e.g. embedded → fullscreen).
    const debouncedFit = () => {
      if (pendingFitRef.current) cancelAnimationFrame(pendingFitRef.current)
      pendingFitRef.current = requestAnimationFrame(() => {
        pendingFitRef.current = null
        try {
          fitAddon.fit()
          connectWhenReady()
          // Guard: don't send zero dimensions or redundant unchanged resizes to the PTY
          if (term.cols > 0 && term.rows > 0) {
            useTerminalStore.getState().setViewportDims(term.cols, term.rows)
            const prev = lastSentDimsRef.current
            const ws = wsRef.current
            if (ws?.readyState === WebSocket.OPEN && (!prev || prev.cols !== term.cols || prev.rows !== term.rows)) {
              lastSentDimsRef.current = { cols: term.cols, rows: term.rows }
              ws.send(JSON.stringify({ type: "resize", cols: term.cols, rows: term.rows }))
            }
          }
        } catch {
          // fit() can throw if element is not visible
        }
      })
    }
    const observer = new ResizeObserver(debouncedFit)
    observer.observe(containerRef.current)

    const runStartupRecovery = (syncServer = false) => {
      if (startupRafRef.current) cancelAnimationFrame(startupRafRef.current)
      startupRafRef.current = requestAnimationFrame(() => {
        startupRafRef.current = null
        connectWhenReady()
        localRefit(syncServer)
      })
    }

    // Refresh reloads and BFCache restores can leave xterm mounted before the
    // final viewport size is stable. Use localRefit (not server SIGWINCH redraw)
    // so focusing the window never resets an active TUI prompt mid-stream.
    const queueStartupRecovery = (syncServer = false) => {
      startupTimersRef.current.forEach(clearTimeout)
      startupTimersRef.current = [0, 150, 500].map((delay) =>
        window.setTimeout(() => runStartupRecovery(syncServer), delay)
      )
    }
    queueStartupRecovery()

    // VisualViewport resize — safety net for mobile browsers where the
    // visible viewport changes (Safari address bar, Android toolbar) but
    // ResizeObserver on the container doesn't fire quickly enough.
    const vv = window.visualViewport
    if (vv) vv.addEventListener("resize", debouncedFit)

    const onVisibilityChange = () => {
      if (document.visibilityState === "visible") queueStartupRecovery(true)
    }
    const onPageShow = () => queueStartupRecovery(true)
    const onWindowFocus = () => runStartupRecovery(true)
    const onFontsReady = () => runStartupRecovery(false)
    window.addEventListener("pageshow", onPageShow)
    document.addEventListener("visibilitychange", onVisibilityChange)
    window.addEventListener("focus", onWindowFocus)

    if ("fonts" in document) {
      void (document.fonts as FontFaceSet).ready.then(onFontsReady).catch(() => {})
    }

    // Post-layout verification — on slow devices (Tesla kiosk, low-end
    // tablets), the grid+flex layout may not settle before the initial fit
    // or ResizeObserver fires. We verify the fit at increasing intervals
    // and re-fit if the container dimensions don't match xterm's row/col
    // count. Stops as soon as a check finds no mismatch.
    const verifyFit = () => {
      const el = containerRef.current
      if (!el || !term.element) return false
      const core = (term as unknown as { _core: { _renderService: { dimensions: { css: { cell: { width: number; height: number } } } } } })._core
      const cellH = core?._renderService?.dimensions?.css?.cell?.height
      const cellW = core?._renderService?.dimensions?.css?.cell?.width
      if (!cellH || !cellW) return false
      const expectedRows = Math.floor(el.clientHeight / cellH)
      const expectedCols = Math.floor(el.clientWidth / cellW)
      if (expectedRows > 0 && expectedCols > 0 &&
          (Math.abs(expectedRows - term.rows) > 1 || Math.abs(expectedCols - term.cols) > 1)) {
        debouncedFit()
        return true // mismatch found, keep checking
      }
      return false // dimensions match
    }
    const verifyTimers = [500, 1000, 2000].map((delay) =>
      setTimeout(() => { verifyFit() }, delay)
    )

    let lastY = 0
    let distance = 0
    const onTouchStart = (event: TouchEvent) => {
      lastY = event.touches[0].clientY
      distance = 0
    }
    const onTouchMove = (event: TouchEvent) => {
      if (event.touches.length !== 1) return
      const y = event.touches[0].clientY
      distance += lastY - y
      lastY = y
      if (event.cancelable) event.preventDefault()
      event.stopPropagation()
      const rowHeight = (term.options.fontSize ?? fontSize) * 1.2
      const tracking = term.modes.mouseTrackingMode
      const step = tracking !== "none" && tracking !== "x10" ? rowHeight * 2
        : term.buffer.active.type === "alternate" ? Math.max(72, rowHeight * 6) : rowHeight
      const lines = Math.trunc(distance / step)
      if (lines) {
        scrollLines(lines)
        distance -= lines * step
      }
    }

    const screenEl = containerRef.current
    screenEl.addEventListener("touchstart", onTouchStart, { passive: true, capture: true })
    screenEl.addEventListener("touchmove", onTouchMove, { passive: false, capture: true })

    return () => {
      intentionalCloseRef.current = true
      if (reconnectRef.current.timer) clearTimeout(reconnectRef.current.timer)
      if (pendingFitRef.current) cancelAnimationFrame(pendingFitRef.current)
      if (startupRafRef.current) cancelAnimationFrame(startupRafRef.current)
      startupTimersRef.current.forEach(clearTimeout)
      startupTimersRef.current = []
      wsRef.current?.close()
      observer.disconnect()
      if (vv) vv.removeEventListener("resize", debouncedFit)
      window.removeEventListener("pageshow", onPageShow)
      document.removeEventListener("visibilitychange", onVisibilityChange)
      window.removeEventListener("focus", onWindowFocus)
      verifyTimers.forEach(clearTimeout)
      screenEl.removeEventListener("touchstart", onTouchStart, true)
      screenEl.removeEventListener("touchmove", onTouchMove, true)
      term.dispose()
      termRef.current = null
      fitRef.current = null
      wsRef.current = null
    }
  })

  const attachContainer = useCallback((node: HTMLDivElement | null) => {
    containerRef.current = node
    const term = termRef.current
    if (node && term && term.options.fontSize !== fontSize) {
      term.options.fontSize = fontSize
      fitRef.current?.fit()
    }
  }, [fontSize])

  const controls = (
    <>
      <ScrollButton direction={-1} scrollLines={scrollLines} />
      <ScrollButton direction={1} scrollLines={scrollLines} />
      {!isAtBottom && (
          <button
            className={`w-10 h-10 rounded-lg text-sm flex items-center justify-center backdrop-blur-sm touch-manipulation ${
              hasNewOutput
                ? "bg-blue-600/90 hover:bg-blue-500 text-white animate-pulse"
                : "bg-gray-700/80 hover:bg-gray-600 text-gray-300"
            }`}
            onClick={scrollToBottom}
            aria-label="Scroll to bottom"
            title="Scroll to bottom"
          >
            ⬇
          </button>
        )}
    </>
  )

  return (
    <div className={`flex flex-col w-full h-full min-h-0 relative ${className}`}>
      <div
        ref={attachContainer}
        className="w-full flex-1 min-h-0 overflow-hidden"
        style={{ backgroundColor: XTERM_THEME.background }}
        onClick={() => {
          if (onTextInput && typeHelper) onTextInput()
          else termRef.current?.focus()
        }}
      />
      {onTextInput ? (
        <TerminalKeyBar sendToTerminal={sendToTerminal} activateTextInput={onTextInput} scrollControls={controls} />
      ) : (
        <div className="absolute right-2 bottom-2 flex flex-col gap-1 z-10" onClick={(e) => e.stopPropagation()}>
          {controls}
        </div>
      )}
    </div>
  )
}

function ScrollButton({ direction, scrollLines }: {
  direction: 1 | -1
  scrollLines: (lines: number) => void
}) {
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null)
  const stop = useCallback(() => {
    if (timer.current !== null) clearTimeout(timer.current)
    timer.current = null
  }, [])
  useMountEffect(() => stop)

  const press = (event: ReactPointerEvent<HTMLButtonElement>) => {
    if (!event.isPrimary || event.button !== 0) return
    event.preventDefault()
    event.currentTarget.setPointerCapture(event.pointerId)
    stop()
    scrollLines(direction * 3)
    const repeat = () => {
      scrollLines(direction * 3)
      timer.current = setTimeout(repeat, 110)
    }
    timer.current = setTimeout(repeat, 360)
  }
  const label = direction < 0 ? "Scroll up" : "Scroll down"
  return (
    <button
      type="button"
      className="flex h-11 w-10 items-center justify-center rounded-lg bg-gray-700/90 text-sm text-gray-200 touch-none select-none active:bg-blue-600"
      onPointerDown={press}
      onPointerUp={stop}
      onLostPointerCapture={stop}
      onPointerCancel={stop}
      onClick={(event) => { if (event.detail === 0) scrollLines(direction * 3) }}
      onContextMenu={(event) => event.preventDefault()}
      aria-label={label}
      title={label}
    >
      {direction < 0 ? "▲" : "▼"}
    </button>
  )
}

// Standalone toolbar for terminal actions
type TerminalMode = "embedded" | "fullscreen" | "minimized"

export function TerminalToolbar(props: TerminalToolbarProps) {
  const project = useProjectStore((s) => s.currentProject)
  return <ProjectToolbar key={project} {...props} />
}

interface TerminalToolbarProps {
  project: string
  sessionId: string
  connected: boolean
  onRestart: () => void
  onDisconnect: () => void
  onKill: () => void
  onOpenContext?: () => void
  onReset?: () => void
  mode?: TerminalMode
  onModeChange?: (mode: TerminalMode) => void
}

function ProjectToolbar({
  project,
  connected,
  onRestart,
  onDisconnect,
  onKill,
  onReset,
  onOpenContext,
  mode = "embedded",
  onModeChange,
}: TerminalToolbarProps) {
  const fileInputRef = useRef<HTMLInputElement>(null)
  const currentProject = useProjectStore((s) => s.currentProject)
  const toast = useUIStore((s) => s.toast)
  const setTab = useUIStore((s) => s.setTab)
  const [ctxCount, setCtxCount] = useState(0)

  // Load attachment count
  useMountEffect(() => {
    const params = new URLSearchParams({ limit: "100" })
    if (currentProject) params.set("project", currentProject)
    GET<{ id: string }[]>(`/context?${params}`)
      .then((list) => setCtxCount(list.length))
      .catch(() => {})
  })

  const handleUpload = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0]
    if (!file) return
    e.target.value = ""
    const form = new FormData()
    form.append("file", file)
    if (currentProject) form.append("project", currentProject)
    try {
      const res = await api<{ id: string; path: string }>("/context/upload", {
        method: "POST",
        body: form,
      })
      await navigator.clipboard.writeText(res.path).catch(() => {})
      toast(`Uploaded — path copied: ${res.path}`, "success")
      setCtxCount((c) => c + 1)
    } catch {
      toast("Upload failed", "error")
    }
  }

  const handleOpenAttachments = () => {
    setTab("attachments" as TabId)
  }

  return (
    <div className="flex flex-wrap items-center justify-between gap-1 px-3 py-1.5 bg-gray-800 flex-shrink-0">
      <div className="flex items-center gap-2">
        <span
          className={`w-2 h-2 rounded-full ${connected ? "bg-green-500" : "bg-red-500"}`}
        />
        <span className="text-sm font-medium text-gray-200 truncate">{project}</span>
      </div>
      <div className="flex flex-wrap items-center gap-1">
        {/* Attachment / Context buttons */}
        <input
          ref={fileInputRef}
          type="file"
          accept="*/*"
          className="hidden"
          onChange={handleUpload}
        />
        <button
          className="px-2 py-0.5 text-xs rounded bg-gray-600 hover:bg-gray-500 text-white"
          onClick={() => fileInputRef.current?.click()}
          title="Upload file to context"
        >
          📎
        </button>
        <button
          className="relative px-2 py-0.5 text-xs rounded bg-gray-600 hover:bg-gray-500 text-white"
          onClick={onOpenContext ?? handleOpenAttachments}
          title="View attachments"
        >
          Ctx
          {ctxCount > 0 && (
            <span className="absolute -top-1.5 -right-1.5 min-w-[16px] h-4 px-1 rounded-full bg-blue-500 text-[10px] text-white flex items-center justify-center leading-none">
              {ctxCount}
            </span>
          )}
        </button>
        <span className="w-px h-4 bg-gray-600" />

        {/* Mode buttons */}
        {onModeChange && (
          <>
            {mode !== "embedded" && (
              <button
                className="px-2 py-0.5 text-xs rounded bg-gray-600 hover:bg-gray-500 text-white"
                onClick={() => onModeChange("embedded")}
                title="Embed"
              >
                Embed
              </button>
            )}
            {mode !== "fullscreen" && (
              <button
                className="px-2 py-0.5 text-xs rounded bg-gray-600 hover:bg-gray-500 text-white"
                onClick={() => onModeChange("fullscreen")}
                title="Fullscreen"
              >
                Full
              </button>
            )}
            <span className="w-px h-4 bg-gray-600" />
          </>
        )}
        {onReset && (
          <button
            className="px-2 py-0.5 text-xs rounded bg-gray-600 hover:bg-gray-500 text-white"
            onClick={onReset}
            title="Redraw terminal display (fix garbled output)"
          >
            Redraw
          </button>
        )}
        <button
          className="px-2 py-0.5 text-xs rounded bg-yellow-600 hover:bg-yellow-700 text-white"
          onClick={onRestart}
          title="Restart"
        >
          Restart
        </button>
        <button
          className="px-2 py-0.5 text-xs rounded bg-orange-600 hover:bg-orange-700 text-white"
          onClick={onDisconnect}
          title="Minimize"
        >
          Min
        </button>
        <button
          className="px-2 py-0.5 text-xs rounded bg-red-600 hover:bg-red-700 text-white"
          onClick={onKill}
          title="Kill"
        >
          Kill
        </button>
      </div>
    </div>
  )
}
