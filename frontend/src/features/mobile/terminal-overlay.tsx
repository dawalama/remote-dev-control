import { TerminalSelect } from "@/features/terminal/terminal-select"
import type { SelectionReader } from "@/features/terminal/read-terminal-log"
import { useState, useRef, useCallback } from "react"
import { ContextsCard } from "./contexts-card"
import { TerminalView } from "@/features/terminal/terminal-view"
import { TerminalLogView, TerminalViewToggle } from "@/features/terminal/terminal-log-view"
import { useTerminalStore } from "@/stores/terminal-store"
import { useStateStore } from "@/stores/state-store"
import { useUIStore } from "@/stores/ui-store"
import { isImage, type ContextSnapshot } from "@/lib/attachments"
import { Sheet } from "./sheet"

export function TerminalOverlay({
  sessionId,
  onClose,
  onSwitch,
}: {
  sessionId: string
  onClose: () => void
  onSwitch?: (newSessionId: string) => void
}) {
  const killTerminal = useTerminalStore((s) => s.killTerminal)
  const restartTerminal = useTerminalStore((s) => s.restartTerminal)
  const toast = useUIStore((s) => s.toast)
  const layout = useUIStore((s) => s.layout)
  const terminals = useStateStore((s) => s.terminals)
  const isWaiting = terminals.find((t) => t.id === sessionId)?.waiting_for_input
  const openInputRef = useRef<(() => void) | null>(null)
  const sendRef = useRef<((data: string) => boolean) | null>(null)
  const redrawRef = useRef<(() => void) | null>(null)
  const [contextPickerOpen, setContextPickerOpen] = useState(false)
  const [switcherOpen, setSwitcherOpen] = useState(false)
  const selectionRef = useRef<SelectionReader | null>(null)
  const readLogRef = useRef<(() => string) | null>(null)
  const [showLog, setShowLog] = useState(false)
  const longPressTimer = useRef<ReturnType<typeof setTimeout> | null>(null)

  const handleSendReady = useCallback((send: (data: string) => boolean) => {
    sendRef.current = send
  }, [])

  const handleRedrawReady = useCallback((redraw: () => void) => {
    redrawRef.current = redraw
  }, [])

  const sendToTerminal = useCallback((data: string) => {
    return sendRef.current?.(data) ?? false
  }, [])

  const handleContextPick = (ctx: ContextSnapshot) => {
    // Send file paths directly — the agent reads them without MCP.
    const screenshotPath = ctx.screenshot_path || `~/.rdc/contexts/${ctx.id}.png`
    let instruction: string
    if (ctx.url) {
      // Browser capture — point to screenshot and mention the a11y/meta files
      const basePath = screenshotPath.replace(/\.[^.]+$/, "")
      instruction = `Look at the screenshot at ${screenshotPath} — it shows ${ctx.url}${ctx.title ? ` ("${ctx.title}")` : ""}. The accessibility tree is at ${basePath}.a11y.json and page metadata at ${basePath}.meta.json`
    } else {
      instruction = isImage(ctx) ? `Look at the image at ${screenshotPath}` : `Read the file at ${screenshotPath}`
    }
    if (!sendToTerminal(instruction + "\r")) {
      toast("Terminal disconnected. Try again after reconnecting.", "error")
      return
    }
    toast("Context injected", "success")
    setContextPickerOpen(false)
  }

  return (
    <div
      className="fixed inset-0 h-app z-[100] bg-gray-900 flex flex-col overflow-hidden"
    >
      {/* Header */}
      <div className={`flex items-center justify-between bg-gray-800 border-b border-gray-700 flex-shrink-0 ${layout === "kiosk" ? "px-4 py-3" : "px-3 py-2"}`}>
        <button
          className={`shrink-0 text-blue-400 btn-touch ${layout === "kiosk" ? "text-base px-3 py-2" : "text-sm"}`}
          onClick={onClose}
          onPointerDown={() => {
            longPressTimer.current = setTimeout(() => setSwitcherOpen(true), 400)
          }}
          onPointerUp={() => {
            if (longPressTimer.current) clearTimeout(longPressTimer.current)
          }}
          onPointerCancel={() => {
            if (longPressTimer.current) clearTimeout(longPressTimer.current)
          }}
        >
          ← Back
        </button>
        <button
          className={`min-w-0 text-gray-300 font-medium truncate mx-2 ${layout === "kiosk" ? "text-base" : "text-sm"}`}
          onClick={() => setSwitcherOpen((o) => !o)}
        >
          {(() => {
            const t = terminals.find((t) => t.id === sessionId)
            return t?.project ? `${t.project} ▾` : `Terminal ▾`
          })()}
        </button>
        <TerminalViewToggle showLog={showLog} onChange={setShowLog} />
      </div>
      {!showLog && (
        <div className="flex shrink-0 flex-wrap justify-end gap-1 bg-gray-800 px-2 pb-1">
          <button
            className={`rounded btn-touch bg-gray-600 text-gray-300 ${layout === "kiosk" ? "px-4 py-2 text-sm" : "flex-1 min-h-10 px-1 text-xs"}`}
            onClick={() => openInputRef.current?.()}
            title="Text input mode"
          >
            Txt
          </button>
          <TerminalSelect key={sessionId} reader={selectionRef}
            className={`rounded bg-gray-600 text-gray-300 btn-touch ${layout === "kiosk" ? "px-4 py-2 text-sm" : "flex-1 min-h-10 px-1 text-xs"}`}
          />
          <button
            className={`rounded bg-gray-600 text-gray-300 btn-touch ${layout === "kiosk" ? "px-4 py-2 text-sm" : "flex-1 min-h-10 px-1 text-xs"}`}
            onClick={() => setContextPickerOpen(true)}
            title="Insert context"
          >
            Ctx
          </button>
          <button
            className={`rounded bg-gray-600 text-gray-300 btn-touch ${layout === "kiosk" ? "px-4 py-2 text-sm" : "flex-1 min-h-10 px-1 text-xs"}`}
            onClick={() => {
              redrawRef.current?.()
              toast("Terminal redrawn", "success")
            }}
            title="Redraw terminal display (fix garbled output)"
          >
            Redraw
          </button>
          <button
            className={`rounded bg-yellow-600 text-white btn-touch ${layout === "kiosk" ? "px-4 py-2 text-sm" : "flex-1 min-h-10 px-1 text-xs"}`}
            onClick={async () => {
              await restartTerminal(sessionId)
              toast("Restarted", "success")
            }}
          >
            Restart
          </button>
          <button
            className={`rounded bg-red-600 text-white btn-touch ${layout === "kiosk" ? "px-4 py-2 text-sm" : "flex-1 min-h-10 px-1 text-xs"}`}
            onClick={async () => {
              if (
                !window.confirm(
                  "Close and kill this terminal? Any running session will be terminated.",
                )
              ) {
                return
              }
              await killTerminal(sessionId)
              toast("Killed", "info")
              onClose()
            }}
          >
            Kill
          </button>
        </div>
      )}

      {/* Terminal switcher dropdown */}
      {switcherOpen && (
        <div className="bg-gray-800 border-b border-gray-700 px-3 py-2 max-h-[40vh] overflow-auto flex-shrink-0">
          <div className="text-[10px] text-gray-500 uppercase tracking-wider mb-1.5">Open Terminals</div>
          <div className="space-y-1">
            {terminals.map((t) => (
              <button
                key={t.id}
                className={`w-full flex items-center gap-2 px-3 py-2 rounded text-left text-sm transition-colors ${
                  t.id === sessionId
                    ? "bg-blue-600/30 text-blue-300 border border-blue-500/40"
                    : "bg-gray-700/50 text-gray-300 hover:bg-gray-700"
                }`}
                onClick={() => {
                  setSwitcherOpen(false)
                  if (t.id !== sessionId && onSwitch) {
                    onSwitch(t.id)
                  }
                }}
              >
                <span className={`w-2 h-2 rounded-full flex-shrink-0 ${
                  t.waiting_for_input ? "bg-yellow-400 animate-pulse" : "bg-green-500"
                }`} />
                <span className="font-medium truncate">{t.project || "shell"}</span>
                <span className="text-[10px] text-gray-500 ml-auto flex-shrink-0">{t.id.slice(0, 8)}</span>
              </button>
            ))}
          </div>
          {terminals.length === 0 && (
            <p className="text-xs text-gray-500 py-2 text-center">No terminals open</p>
          )}
        </div>
      )}

      {/* Waiting for input banner */}
      {isWaiting && (
        <div className="px-3 py-1.5 bg-yellow-900/60 border-b border-yellow-700/50 flex items-center gap-2 flex-shrink-0">
          <span className="w-2 h-2 rounded-full bg-yellow-400 animate-pulse" />
          <span className="text-xs text-yellow-300">Waiting for input</span>
        </div>
      )}

      {/* Terminal or selectable log view */}
      <div className="flex-1 min-h-0 flex flex-col">
        <div className={showLog ? "hidden" : "flex-1 min-h-0"}>
          <TerminalView
            selectionRef={selectionRef}
            readLogRef={readLogRef}
            sessionId={sessionId}
            project=""
            fontSize={11}
            touchInput
            openInputRef={openInputRef}
            onSendReady={handleSendReady}
            onRedrawReady={handleRedrawReady}
          />
        </div>
        {showLog && <TerminalLogView readLogRef={readLogRef} key={sessionId} sessionId={sessionId} />}
      </div>

      {/* Context picker sheet */}
      {contextPickerOpen && (
        <Sheet title="Attachments" onClose={() => setContextPickerOpen(false)}>
          <ContextsCard defaultExpanded project={terminals.find(t => t.id === sessionId)?.project} onPick={handleContextPick} />
        </Sheet>
      )}
    </div>
  )
}
