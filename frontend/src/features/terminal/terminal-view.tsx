import { readTerminalLog, readSelectionSnapshot, type SelectionReader } from "./read-terminal-log"
import { describeTerminalTab } from "./terminal-label"
import { useStateStore } from "@/stores/state-store"
import { scrollTarget } from "./scroll-target"
import { submitDictation } from "./submit-dictation"
import { TerminalKeyBar } from "./terminal-key-bar"
import { useImperativeHandle, useRef, useCallback, useState, type PointerEvent as ReactPointerEvent } from "react"
import { Terminal } from "@xterm/xterm"
import { FitAddon } from "@xterm/addon-fit"
import { WebLinksAddon } from "@xterm/addon-web-links"
import { Unicode11Addon } from "@xterm/addon-unicode11"
import { SerializeAddon } from "@xterm/addon-serialize"
import { useProjectStore } from "@/stores/project-store"
import { useUIStore } from "@/stores/ui-store"
import { useTerminalStore } from "@/stores/terminal-store"
import { useMountEffect } from "@/hooks/use-mount-effect"
import { api, GET } from "@/lib/api"
import { createAuthenticatedWebSocket } from "@/lib/ws"
import type { TabId } from "@/types"
import "@xterm/xterm/css/xterm.css"
import "@fontsource/jetbrains-mono/latin-400.css"
import "@fontsource/jetbrains-mono/latin-700.css"
import "@fontsource/jetbrains-mono/extra-400.css"
import "@fontsource/jetbrains-mono/extra-700.css"

const SYSTEM_MONO = 'Menlo, Monaco, "Courier New", monospace'
const KIOSK_FONT = '"JetBrains Mono"'
const KIOSK_FONT_SIZE = 14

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
  selectionRef?: React.RefObject<SelectionReader | null>
  readLogRef?: React.RefObject<(() => string) | null>
  sessionId: string
  project: string
  touchInput?: boolean
  openInputRef?: React.RefObject<(() => void) | null>
  onDisconnect?: () => void
  onSendReady?: (send: (data: string) => boolean) => void
  onRedrawReady?: (redraw: () => void) => void
  className?: string
  fontSize?: number
}

export function TerminalView(props: TerminalViewProps) {
  const kiosk = useUIStore((s) => s.layout === "kiosk")
  return kiosk ? <KioskTerminal {...props} /> : <TerminalSession key={props.sessionId} {...props} />
}

function KioskTerminal(props: TerminalViewProps) {
  const [family, setFamily] = useState<string | null>(null)

  // xterm caches character widths at open. Never swap fonts under a live grid.
  useMountEffect(() => {
    let active = true
    const finish = (font: string) => {
      if (!active) return
      active = false
      clearTimeout(timeout)
      setFamily(font)
    }
    const timeout = window.setTimeout(() => finish("monospace"), 1500)
    if (!document.fonts) finish("monospace")
    else {
      void Promise.all([400, 700].map((weight) =>
        document.fonts.load(`${weight} ${KIOSK_FONT_SIZE}px ${KIOSK_FONT}`, "Wi0─")
      )).then((faces) => {
        finish(faces.every((group) => group.length > 0) ? KIOSK_FONT + ", monospace" : "monospace")
      }).catch(() => finish("monospace"))
    }
    return () => { active = false; clearTimeout(timeout) }
  })

  if (!family) return <div className="flex-1 min-h-0" aria-busy="true" />
  return <TerminalSession key={props.sessionId} {...props} fontFamily={family} fontSize={KIOSK_FONT_SIZE} />
}

function TerminalSession({
  readLogRef,
  selectionRef,
  touchInput,
  openInputRef,
  onDisconnect,
  sessionId,
  className = "",
  fontSize = 13,
  fontFamily = SYSTEM_MONO,
  onSendReady,
  onRedrawReady,
}: TerminalViewProps & { fontFamily?: string }) {
  const typeHelper = useUIStore((s) => s.typeHelper)
  const containerRef = useRef<HTMLDivElement>(null)
  const termRef = useRef<Terminal | null>(null)
  const fitRef = useRef<FitAddon | null>(null)
  const serializeRef = useRef<SerializeAddon | null>(null)
  const wsRef = useRef<WebSocket | null>(null)
  // This session is keyed by terminal ID. A retry can use its reconnected
  // socket, while submitDictation pins each paste + Enter to one connection.
  const openInput = useCallback((draft = "") => {
    useUIStore.getState().openTextInput({
      label: "Terminal",
      initialValue: draft,
      action: "Submit to terminal",
      submit: async (text) => {
        const result = await submitDictation(wsRef.current, text, !!termRef.current?.modes.bracketedPasteMode)
        if (result === "offline") return "Terminal offline. Reconnect before submitting."
        if (result === "interrupted") return "Connection lost before Enter. Check the terminal before retrying."
      },
    })
  }, [])
  useImperativeHandle(openInputRef, () => openInput, [openInput])

  const reconnectRef = useRef<{ timer: ReturnType<typeof setTimeout> | null; attempts: number }>({
    timer: null,
    attempts: 0,
  })
  const intentionalCloseRef = useRef(false)
  const isAtBottomRef = useRef(true)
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

  const resolveScroll = useCallback((term: Terminal, source: "button" | "swipe") => {
    const { active } = term.buffer
    const { mouseTrackingMode, applicationCursorKeysMode } = term.modes
    // Inline agents may repaint the normal buffer without ever creating scrollback.
    const tab = active.type === "normal" && !active.baseY
      ? useStateStore.getState().terminals.find(t => t.id === sessionId)
      : undefined
    return scrollTarget(active, mouseTrackingMode, source,
      applicationCursorKeysMode || Boolean(tab && describeTerminalTab(tab).isAgent))
  }, [sessionId])

  const sendArrow = (key: string) => {
    const term = termRef.current
    if (!term) return false
    const sent = sendToTerminal(term.modes.applicationCursorKeysMode ? key.replace("[", "O") : key)
    if (sent && term.buffer.active.viewportY !== term.buffer.active.baseY) scrollToBottom()
    return sent
  }

  const scrollLines = useCallback((lines: number, source: "button" | "swipe" = "button") => {
    const term = termRef.current
    if (!term || !lines) return
    const target = resolveScroll(term, source)
    if (target === "wheel" && term.element) {
      // Let xterm encode the wheel event using the application's mouse protocol.
      const rect = term.element.getBoundingClientRect()
      term.element.dispatchEvent(new WheelEvent("wheel", {
        bubbles: true, cancelable: true, deltaMode: WheelEvent.DOM_DELTA_LINE,
        deltaY: Math.sign(lines), clientX: rect.left + rect.width / 2, clientY: rect.top + rect.height / 2,
      }))
    } else if (target === "page") {
      sendToTerminal(lines < 0 ? "\x1b[5~" : "\x1b[6~")
    } else {
      term.scrollLines(lines)
    }
  }, [resolveScroll, sendToTerminal])

  const syncGrid = useCallback((force = false) => {
    const container = containerRef.current
    const term = termRef.current
    const fit = fitRef.current
    if (!container?.clientWidth || !container.clientHeight || !term || !fit) return false
    const dims = fit.proposeDimensions()
    if (!dims || !(dims.cols > 2 && dims.rows > 1)) return false
    if (term.cols !== dims.cols || term.rows !== dims.rows) {
      term.resize(dims.cols, dims.rows)
      // The DOM renderer rounds the entire row to CSS pixels. Recheck once
      // with the new cell width before sending a resize to the PTY.
      fit.fit()
    }
    if (force) term.refresh(0, term.rows - 1)

    const ws = wsRef.current
    const prev = lastSentDimsRef.current
    if (ws?.readyState === WebSocket.OPEN &&
        (force || !prev || prev.cols !== term.cols || prev.rows !== term.rows)) {
      lastSentDimsRef.current = { cols: term.cols, rows: term.rows }
      useTerminalStore.getState().setViewportDims(term.cols, term.rows)
      ws.send(JSON.stringify({ type: "resize", cols: term.cols, rows: term.rows }))
    }
    return true
  }, [])

  useMountEffect(() => {
    onRedrawReady?.(() => {
      if (!syncGrid(true)) return
      const ws = wsRef.current
      if (ws?.readyState === WebSocket.OPEN) ws.send(JSON.stringify({ type: "redraw" }))
    })
  })

  function retryConnection() {
    const state = reconnectRef.current
    if (intentionalCloseRef.current || state.timer) return
    if (state.attempts >= 10) {
      connectStartedRef.current = true
      termRef.current?.write("\r\n\x1b[31m● Could not reconnect after 10 attempts.\x1b[0m\r\n")
      return
    }
    const delay = Math.min(1000 * 2 ** state.attempts, 8000)
    state.attempts++
    state.timer = setTimeout(() => {
      state.timer = null
      connectWs()
    }, delay)
  }

  async function connectWs() {
    if (!sessionId || connectStartedRef.current) return
    connectStartedRef.current = true

    let ws: WebSocket
    try {
      ws = await createAuthenticatedWebSocket(`/terminals/${encodeURIComponent(sessionId)}/ws`)
    } catch {
      connectStartedRef.current = false
      retryConnection()
      return
    }
    if (intentionalCloseRef.current) { ws.close(); return }
    ws.binaryType = "arraybuffer"

    let snapshotInterval: number | undefined
    let needsSnapshot = false
    ws.onopen = () => {
      reconnectRef.current.attempts = 0

      lastSentDimsRef.current = null
      syncGrid()

      // Periodically send screen snapshots to server so other clients
      // (or reconnects at different dimensions) can restore cleanly.
      // Only visible screen + small scrollback; sent every 15s to limit bandwidth.
      snapshotInterval = window.setInterval(() => {
        if (!needsSnapshot || ws.readyState !== WebSocket.OPEN || ws.bufferedAmount) return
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
            needsSnapshot = false
          }
        } catch {}
      }, 15000)

      // Bind the sender to this connection so a closed terminal cannot receive input.
      onSendReady?.((data: string) => {
        if (ws.readyState !== WebSocket.OPEN) return false
        ws.send(data)
        return true
      })
    }

    ws.onmessage = (event) => {
      needsSnapshot = true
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
      clearInterval(snapshotInterval)
      // A stopped session must stay closed even if its pane resizes.
      if (wsRef.current !== ws) return
      wsRef.current = null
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
      connectStartedRef.current = false
      retryConnection()
    }

    wsRef.current = ws
  }

  // Initialize xterm
  useMountEffect(() => {
    if (!containerRef.current) return

    // Reset on re-run so reconnect logic works after effect cleanup/re-init
    intentionalCloseRef.current = false
    connectStartedRef.current = false

    const term = new Terminal({
      fontSize,
      fontFamily,
      allowProposedApi: true,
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
    term.loadAddon(new Unicode11Addon())
    term.unicode.activeVersion = "11"
    term.loadAddon(fitAddon)
    term.loadAddon(serializeAddon)
    term.loadAddon(new WebLinksAddon())

    term.open(containerRef.current)

    termRef.current = term
    if (selectionRef) selectionRef.current = () => readSelectionSnapshot(term.buffer.active)
    if (readLogRef) readLogRef.current = () => readTerminalLog(term.buffer.active)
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

    // Coalesce viewport, cell-size and focus changes into a single fit per frame.
    let pendingFit = 0
    let restore = false
    const scheduleFit = () => {
      if (pendingFit) return
      pendingFit = requestAnimationFrame(() => {
        pendingFit = 0
        if (!syncGrid(restore)) return
        restore = false
        if (!connectStartedRef.current && !reconnectRef.current.timer) {
          if (!touchInput) term.focus()
          connectWs()
        }
      })
    }
    const resume = () => {
      if (document.visibilityState !== "visible") return
      restore = true
      scheduleFit()
    }
    const observer = new ResizeObserver(scheduleFit)
    observer.observe(containerRef.current)
    const grid = term.element?.querySelector(".xterm-screen")
    // Observe the available space only. Fitting changes the grid itself.
    window.addEventListener("resize", scheduleFit)
    const vv = window.visualViewport
    vv?.addEventListener("resize", scheduleFit)
    window.addEventListener("pageshow", resume)
    document.addEventListener("visibilitychange", resume)
    window.addEventListener("focus", resume)
    scheduleFit()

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
      const rowHeight = grid?.clientHeight ? grid.clientHeight / term.rows : fontSize * 1.2
      const target = resolveScroll(term, "swipe")
      const step = target === "wheel" ? rowHeight * 2
        : target === "page" ? Math.max(72, rowHeight * 6) : rowHeight
      const lines = Math.trunc(distance / step)
      if (lines) {
        scrollLines(lines, "swipe")
        distance -= lines * step
      }
    }

    const screenEl = containerRef.current
    screenEl.addEventListener("touchstart", onTouchStart, { passive: true, capture: true })
    screenEl.addEventListener("touchmove", onTouchMove, { passive: false, capture: true })

    return () => {
      intentionalCloseRef.current = true
      if (reconnectRef.current.timer) clearTimeout(reconnectRef.current.timer)
      reconnectRef.current.timer = null
      cancelAnimationFrame(pendingFit)
      wsRef.current?.close()
      observer.disconnect()
      window.removeEventListener("resize", scheduleFit)
      vv?.removeEventListener("resize", scheduleFit)
      window.removeEventListener("pageshow", resume)
      document.removeEventListener("visibilitychange", resume)
      window.removeEventListener("focus", resume)
      screenEl.removeEventListener("touchstart", onTouchStart, true)
      screenEl.removeEventListener("touchmove", onTouchMove, true)
      if (readLogRef) readLogRef.current = null
      if (selectionRef) selectionRef.current = null
      term.dispose()
      termRef.current = null
      fitRef.current = null
      serializeRef.current = null
      wsRef.current = null
    }
  })

  const attachContainer = useCallback((node: HTMLDivElement | null) => {
    containerRef.current = node
    const term = termRef.current
    if (node && term && term.options.fontSize !== fontSize) {
      term.options.fontSize = fontSize
      syncGrid()
    }
  }, [fontSize, syncGrid])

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
          if (touchInput && typeHelper) openInput()
          else termRef.current?.focus()
        }}
      />
      {touchInput ? (
        <TerminalKeyBar
          sendArrow={sendArrow}
          sendToTerminal={sendToTerminal}
          activateTextInput={openInput}
          scrollControls={controls}
        />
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
  children?: React.ReactNode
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
  children,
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
      <div className="flex min-w-0 items-center gap-2">
        {children}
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
