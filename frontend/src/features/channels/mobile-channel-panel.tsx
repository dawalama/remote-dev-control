import { useState, useRef } from "react"
import { api } from "@/lib/api"
import { useAuthStore } from "@/stores/auth-store"
import { useUIStore } from "@/stores/ui-store"
import { Camera, Ellipsis, Paperclip } from "lucide-react"
import { useChannelStore } from "@/stores/channel-store"
import { useOrchestrator } from "@/hooks/use-orchestrator"
import { useChannelSend } from "@/hooks/use-channel-send"
import { useFileUpload } from "@/hooks/use-file-upload"
import { MessageRenderer } from "./message-renderer"
import { isActivityLogMessage } from "./message-filter"
import { OrchestratorStatusBanner } from "./orchestrator-status-banner"
import type { ChannelMessage } from "@/stores/channel-store"

/**
 * Mobile channel panel — modes:
 * 1. Inline: full-height conversational stream embedded directly in the layout tab
 * 2. Fullscreen: full-screen modal overlay for back-and-forth interaction
 * 3. Compact: bottom bar with quick actions + input (tap to expand)
 */
export function MobileChannelPanel({
  onOpenTerminal,
  onCreateTask,
  onOpenBrowser,
  onOpenActivity,
  onOpenMenu,
  onEditProject,
  onSystemSettings,
  hideActions = false,
  startFullscreen = false,
  inline = false,
  channelType = "mobile",
  voiceButton,
  onClose,
}: {
  onOpenTerminal?: (project: string, terminalId?: string) => void
  onCreateTask?: () => void
  onOpenBrowser?: () => void
  onOpenActivity?: () => void
  onOpenMenu?: () => void
  onEditProject?: () => void
  onSystemSettings?: () => void
  hideActions?: boolean
  startFullscreen?: boolean
  inline?: boolean
  channelType?: "desktop" | "mobile"
  voiceButton?: React.ReactNode
  onClose?: () => void
}) {
  const [fullscreen, setFullscreen] = useState(startFullscreen)
  const channels = useChannelStore((s) => s.channels)
  const activeChannelId = useChannelStore((s) => s.activeChannelId)
  const messages = useChannelStore((s) => s.messages)
  const postMessage = useChannelStore((s) => s.postMessage)

  const channel = channels.find((c) => c.id === activeChannelId)
  const isHomebase = !activeChannelId || activeChannelId === "ch-system" || channel?.type === "system"
  const scopeLabel = isHomebase
    ? "HomeBase"
    : `#${channel?.name.replace(/^#/, "") || "workstream"}`
  const projectName = channel?.project_names?.[0] || channel?.name.replace(/^#/, "").split("/")[0] || ""

  const orchestrator = useOrchestrator({
    channel: channelType,
    onOpenTerminal,
    onCreateTask,
    onOpenBrowser,
    onOpenActivity,
    onOpenMenu,
    onEditProject,
    onSystemSettings,
  })

  const { handleSend: sendToChannel, handleRespond, sending, runStatus, retryLast, dismissStatus } = useChannelSend({
    activeChannelId,
    projectName,
    orchestrator,
    postMessage,
  })

  const { uploadMultiple } = useFileUpload()
  const [input, setInput] = useState("")
  const [showActivityLogs, setShowActivityLogs] = useState(false)
  const [showControlOptions, setShowControlOptions] = useState(false)
  const inputRef = useRef<HTMLInputElement>(null)
  const fullscreenInputRef = useRef<HTMLInputElement>(null)
  const fileInputRef = useRef<HTMLInputElement>(null)
  const cameraInputRef = useRef<HTMLInputElement>(null)
  const bottomRef = useRef<HTMLDivElement>(null)

  const canClear = useAuthStore((s) => s.hasPermission("sessions.control"))
  const [clearing, setClearing] = useState(false)
  const lastMessage = messages.at(-1)
  const clearLog = async () => {
    if (!activeChannelId || !lastMessage || lastMessage.channel_id !== activeChannelId || sending || clearing) return
    if (!window.confirm(`Clear the entire Control log for ${scopeLabel} for everyone? This permanently deletes chat and activity messages. Project memory, goals, files and terminals stay intact.`)) return
    setClearing(true)
    try {
      await api(`/channels/${encodeURIComponent(activeChannelId)}/messages`, {
        method: "DELETE",
        body: JSON.stringify({ through_id: lastMessage.id }),
      })
      const store = useChannelStore.getState()
      if (store.activeChannelId === activeChannelId) {
        const index = store.messages.findIndex((m) => m.id === lastMessage.id)
        if (index >= 0) useChannelStore.setState({ messages: store.messages.slice(index + 1) })
        await store.loadMessages(activeChannelId)
      }
    } catch {
      useUIStore.getState().toast("Could not clear this log. Refresh and try again.", "error")
    } finally {
      setClearing(false)
    }
  }
  const clearButton = canClear && lastMessage && (
    <button type="button" disabled={sending || clearing} onClick={clearLog}
      className="min-h-8 shrink-0 rounded-md px-2 text-xs text-gray-400 hover:text-red-300 disabled:opacity-50">
      {clearing ? "Clearing…" : "Clear log"}
    </button>
  )
  const chatMessages = messages.filter((m) => !isActivityLogMessage(m))
  const activityCount = messages.length - chatMessages.length
  const visibleMessages = showActivityLogs ? messages : chatMessages

  const handleSend = async () => {
    if (!input.trim()) return
    const msg = input.trim()
    setInput("")
    await sendToChannel(msg)
    bottomRef.current?.scrollIntoView({ behavior: "smooth" })
    requestAnimationFrame(() => {
      if (fullscreen) fullscreenInputRef.current?.focus()
      else inputRef.current?.focus()
    })
  }

  // ── Inline embedded view (Mobile & Kiosk tabs) ──
  if (inline) {
    const canBrief = !sending && visibleMessages.length > 0
    const hasClearAction = canClear && Boolean(lastMessage)
    const showUtilityStrip = Boolean(hasClearAction || activityCount > 0 || channel?.auto_mode || canBrief)

    return (
      <div className="flex-1 flex flex-col min-h-0 bg-gray-900 overflow-hidden">
        {showUtilityStrip && (
          <div className="flex items-center gap-2 px-3 py-1 border-b border-gray-800/80 bg-gray-950/50 flex-shrink-0">
            {channel?.auto_mode && (
              <span className="text-[10px] bg-yellow-600/30 text-yellow-400 px-2 py-0.5 rounded font-medium flex-shrink-0">
                Auto
              </span>
            )}
            <div className="ml-auto flex items-center gap-1.5">
              {canBrief && (
                <button
                  type="button"
                  disabled={sending}
                  onClick={() => { void sendToChannel("Brief me") }}
                  className="rounded-md px-2.5 py-1 text-[11px] text-gray-300 hover:bg-gray-800 hover:text-blue-300 whitespace-nowrap transition-colors"
                  title="Get an instant status brief"
                >
                  Brief
                </button>
              )}
              {(activityCount > 0 || hasClearAction) && (
                <div className="relative z-40">
                  <button
                    type="button"
                    aria-label="More Control options"
                    aria-expanded={showControlOptions}
                    onClick={() => setShowControlOptions((open) => !open)}
                    className="flex size-8 items-center justify-center rounded-md text-gray-400 hover:bg-gray-800 hover:text-gray-200 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-blue-500"
                    title="More Control options"
                  >
                    <Ellipsis className="size-4" />
                  </button>
                  {showControlOptions && (
                    <>
                      <button
                        type="button"
                        aria-label="Close Control options"
                        className="fixed inset-0 z-30 cursor-default"
                        onClick={() => setShowControlOptions(false)}
                      />
                      <div role="menu" className="absolute right-0 top-full z-40 mt-1 min-w-44 rounded-lg border border-gray-700 bg-gray-850 p-1.5 shadow-xl">
                        {activityCount > 0 && (
                          <button
                            type="button"
                            role="menuitem"
                            onClick={() => { setShowActivityLogs((show) => !show); setShowControlOptions(false) }}
                            className="w-full rounded-md px-2.5 py-2 text-left text-xs text-gray-200 hover:bg-gray-700"
                          >
                            {showActivityLogs ? "Hide activity logs" : "Show activity logs"}
                            <span className="ml-1 text-gray-400">({activityCount})</span>
                          </button>
                        )}
                        {hasClearAction && (
                          <button
                            type="button"
                            role="menuitem"
                            disabled={sending || clearing}
                            onClick={() => { setShowControlOptions(false); void clearLog() }}
                            className="w-full rounded-md px-2.5 py-2 text-left text-xs text-red-300 hover:bg-gray-700 disabled:opacity-50"
                          >
                            {clearing ? "Clearing log…" : "Clear Control log"}
                          </button>
                        )}
                      </div>
                    </>
                  )}
                </div>
              )}
            </div>
          </div>
        )}

        {/* Messages */}
        <div className="flex-1 overflow-y-auto px-4 py-3 space-y-3">
          {visibleMessages.length === 0 && (
            <div className="text-center py-10 space-y-3">
              <div>
                <p className="text-gray-300 text-sm font-medium">{scopeLabel}</p>
                <p className="text-gray-500 text-xs mt-1 max-w-xs mx-auto">
                  Ask about this workspace, get a quick brief, or coordinate goals.
                </p>
              </div>
              <div className="flex flex-wrap items-center justify-center gap-2 pt-1">
                <button
                  type="button"
                  disabled={sending}
                  onClick={() => { void sendToChannel("Brief me") }}
                  className="rounded-full border border-blue-500/40 bg-blue-500/10 px-3 py-1.5 text-xs font-medium text-blue-200 hover:bg-blue-500/20 disabled:opacity-50 min-h-[34px]"
                >
                  📋 Brief me
                </button>
                <button
                  type="button"
                  disabled={sending}
                  onClick={() => { void sendToChannel("What needs me") }}
                  className="rounded-full border border-gray-700 bg-gray-800 px-3 py-1.5 text-xs font-medium text-gray-300 hover:border-amber-500/50 hover:text-amber-200 disabled:opacity-50 min-h-[34px]"
                >
                  🔔 What needs me
                </button>
              </div>
              {activityCount > 0 && !showActivityLogs && (
                <div>
                  <button
                    type="button"
                    onClick={() => setShowActivityLogs(true)}
                    className="text-xs text-gray-400 hover:text-gray-200 underline underline-offset-2"
                  >
                    Show {activityCount} background activity log{activityCount === 1 ? "" : "s"}
                  </button>
                </div>
              )}
            </div>
          )}
          {visibleMessages.map((msg) => (
            <FullscreenMessage key={msg.id} message={msg} onRespond={handleRespond} />
          ))}
          {runStatus && (
            <OrchestratorStatusBanner
              key={runStatus.startedAt}
              runStatus={runStatus}
              onRetry={retryLast}
              onDismiss={dismissStatus}
            />
          )}
          <div ref={bottomRef} />
        </div>

        {/* Quick action chips */}
        {!hideActions && (
          <div className="flex items-center gap-1.5 px-3 py-1.5 border-t border-gray-800 overflow-x-auto flex-shrink-0 scrollbar-none">
            <ActionButton label="+ Goal" onClick={onCreateTask} primary />
            <ActionButton label="+ Terminal" onClick={() => onOpenTerminal?.(projectName || "")} />
            <ActionButton label="Browser" onClick={onOpenBrowser} />
            <ActionButton label="Activity" onClick={onOpenActivity} />
            <ActionButton label="Menu" onClick={onOpenMenu} />
          </div>
        )}

        {/* Input */}
        <div className="flex items-center gap-1.5 px-3 py-2 border-t border-gray-800 flex-shrink-0 bg-gray-900">
          <input ref={fileInputRef} type="file" multiple className="hidden" onChange={(e) => { if (e.target.files?.length) uploadMultiple(e.target.files); e.target.value = "" }} />
          <input ref={cameraInputRef} type="file" accept="image/*" capture="environment" className="hidden" onChange={(e) => { if (e.target.files?.length) uploadMultiple(e.target.files); e.target.value = "" }} />
          <button
            type="button"
            onClick={() => cameraInputRef.current?.click()}
            className="w-8 h-8 rounded-full flex items-center justify-center text-gray-400 hover:text-gray-200 hover:bg-gray-800 flex-shrink-0"
            title="Snap photo"
            aria-label="Snap photo"
          >
            <Camera className="w-4 h-4" />
          </button>
          <button
            type="button"
            onClick={() => fileInputRef.current?.click()}
            className="w-8 h-8 rounded-full flex items-center justify-center text-gray-400 hover:text-gray-200 hover:bg-gray-800 flex-shrink-0"
            title="Attach file"
            aria-label="Attach file"
          >
            <Paperclip className="w-4 h-4" />
          </button>
          <input
            ref={fullscreenInputRef}
            data-no-global-intercept
            value={input}
            onChange={(e) => setInput(e.target.value)}
            onKeyDown={(e) => { if (e.key === "Enter") { e.preventDefault(); handleSend() } }}
            placeholder={isHomebase ? "Ask HomeBase…" : `Ask ${scopeLabel}…`}
            className="flex-1 min-w-0 px-4 py-2 text-sm bg-gray-800 border border-gray-700 rounded-full text-gray-200 outline-none focus:border-blue-500 focus:ring-1 focus:ring-blue-500"
            disabled={sending}
          />
          {voiceButton}
          <button
            onClick={handleSend}
            disabled={sending || !input.trim()}
            className="px-4 py-2 text-sm bg-blue-600 hover:bg-blue-500 disabled:opacity-40 rounded-full text-white font-medium flex-shrink-0 transition-colors"
          >
            {sending ? "..." : "Send"}
          </button>
        </div>
      </div>
    )
  }

  // ── Fullscreen chat view ──
  if (fullscreen) {
    return (
      <div className="fixed inset-0 z-[150] bg-gray-900 flex flex-col h-app">
        {/* Header */}
        <div className="flex items-center gap-3 px-4 py-2.5 border-b border-gray-800 flex-shrink-0">
          <button
            onClick={() => { setFullscreen(false); onClose?.() }}
            className="text-blue-400 text-sm"
          >
            ← Back
          </button>
          <div className="flex-1 min-w-0">
            <span className="text-sm font-medium text-gray-200 truncate">
              {channel?.name.replace(/^#/, "") || "Chat"}
            </span>
            {projectName && (
              <span className="text-[10px] text-gray-500 ml-2">{projectName}</span>
            )}
          </div>
          {channel?.auto_mode && (
            <span className="text-[9px] bg-yellow-600/30 text-yellow-400 px-1.5 py-0.5 rounded">Auto</span>
          )}
          {clearButton}
          {activityCount > 0 && (
            <button
              type="button"
              onClick={() => setShowActivityLogs((v) => !v)}
              className={`rounded-full border px-2 py-0.5 text-[10px] ${
                showActivityLogs
                  ? "border-blue-500/50 bg-blue-950/50 text-blue-200"
                  : "border-gray-700 bg-gray-800 text-gray-400"
              }`}
            >
              {showActivityLogs ? `Logs on (${activityCount})` : `Logs (${activityCount})`}
            </button>
          )}
        </div>

        {/* Messages */}
        <div className="flex-1 overflow-y-auto px-4 py-3 space-y-3">
          {visibleMessages.length === 0 && (
            <div className="text-center py-12 space-y-2">
              <p className="text-gray-400 text-sm">{scopeLabel}</p>
              <p className="text-gray-500 text-xs mt-1">
                Try &quot;Brief me&quot;, &quot;What needs me&quot;, or describe a goal to run.
              </p>
              {activityCount > 0 && !showActivityLogs && (
                <button
                  type="button"
                  onClick={() => setShowActivityLogs(true)}
                  className="text-xs text-gray-400 hover:text-gray-200 underline underline-offset-2"
                >
                  Show {activityCount} background activity log{activityCount === 1 ? "" : "s"}
                </button>
              )}
            </div>
          )}
          {visibleMessages.map((msg) => (
            <FullscreenMessage key={msg.id} message={msg} onRespond={handleRespond} />
          ))}
          {runStatus && (
            <OrchestratorStatusBanner
              key={runStatus.startedAt}
              runStatus={runStatus}
              onRetry={retryLast}
              onDismiss={dismissStatus}
            />
          )}
          <div ref={bottomRef} />
        </div>

        {/* Quick actions (hidden in kiosk where KioskActionBar handles this) */}
        {!hideActions && (
          <div className="flex items-center gap-1.5 px-3 py-1.5 border-t border-gray-800 overflow-x-auto flex-shrink-0">
            <ActionButton label="+ Task" onClick={onCreateTask} primary />
            <ActionButton label="+ Terminal" onClick={() => onOpenTerminal?.(projectName || "")} />
            <ActionButton label="Browser" onClick={onOpenBrowser} />
            <ActionButton label="Activity" onClick={onOpenActivity} />
            <ActionButton label="Menu" onClick={onOpenMenu} />
          </div>
        )}

        {/* Input */}
        <div className="flex items-center gap-1.5 px-3 py-2 border-t border-gray-800 flex-shrink-0">
          <input ref={fileInputRef} type="file" multiple className="hidden" onChange={(e) => { if (e.target.files?.length) uploadMultiple(e.target.files); e.target.value = "" }} />
          <input ref={cameraInputRef} type="file" accept="image/*" capture="environment" className="hidden" onChange={(e) => { if (e.target.files?.length) uploadMultiple(e.target.files); e.target.value = "" }} />
          <button type="button" onClick={() => cameraInputRef.current?.click()} className="p-1.5 text-gray-400 hover:text-gray-200 flex-shrink-0" title="Snap photo" aria-label="Snap photo"><Camera className="w-4 h-4" /></button>
          <button type="button" onClick={() => fileInputRef.current?.click()} className="p-1.5 text-gray-400 hover:text-gray-200 flex-shrink-0" title="Attach file" aria-label="Attach file"><Paperclip className="w-4 h-4" /></button>
          <input
            ref={fullscreenInputRef}
            autoFocus
            data-no-global-intercept
            value={input}
            onChange={(e) => setInput(e.target.value)}
            onKeyDown={(e) => { if (e.key === "Enter") { e.preventDefault(); handleSend() } }}
            placeholder={projectName ? `Message ${projectName}...` : "Type a message..."}
            className="flex-1 px-4 py-2 text-sm bg-gray-800 border border-gray-700 rounded-full text-gray-200 outline-none focus:border-blue-500"
            disabled={sending}
          />
          <button
            onClick={handleSend}
            disabled={sending || !input.trim()}
            className="px-4 py-2 text-sm bg-blue-600 hover:bg-blue-500 disabled:opacity-50 rounded-full text-white flex-shrink-0"
          >
            {sending ? "..." : "Send"}
          </button>
        </div>
      </div>
    )
  }

  // ── Compact bottom bar ──
  return (
    <div className="border-t border-gray-800 bg-gray-900 flex-shrink-0">
      {/* Quick actions */}
      {!hideActions && (
        <div className="flex items-center gap-1.5 px-3 py-1.5 overflow-x-auto">
          <ActionButton label="+ Task" onClick={onCreateTask} primary />
          <ActionButton label="+ Terminal" onClick={() => onOpenTerminal?.(projectName || "")} />
          <ActionButton label="Browser" onClick={onOpenBrowser} />
          <ActionButton label="Activity" onClick={onOpenActivity} />
          <ActionButton label="Menu" onClick={onOpenMenu} />
        </div>
      )}

      {/* Input bar — tap to go fullscreen */}
      <div className="flex items-center gap-2 px-3 py-2">
        {messages.length > 0 && (
          <button
            onClick={() => setFullscreen(true)}
            className="text-[10px] text-gray-500 flex-shrink-0 bg-gray-800 px-1.5 py-0.5 rounded"
          >
            {messages.length}
          </button>
        )}
        <input
          ref={inputRef}
          data-no-global-intercept
          value={input}
          onChange={(e) => setInput(e.target.value)}
          onFocus={() => setFullscreen(true)}
          placeholder={projectName ? `${projectName}...` : "Type a message..."}
          className="flex-1 px-3 py-1.5 text-sm bg-gray-800 border border-gray-700 rounded-full text-gray-200 outline-none"
          readOnly
        />
      </div>
    </div>
  )
}

// ── Components ──

function ActionButton({ label, onClick, primary }: { label: string; onClick?: () => void; primary?: boolean }) {
  return (
    <button
      onClick={onClick}
      className={`px-3 py-1.5 text-xs font-medium rounded-full whitespace-nowrap flex-shrink-0 transition-colors min-h-[32px] ${
        primary
          ? "bg-blue-600 text-white hover:bg-blue-500 shadow-sm"
          : "border border-gray-700 bg-gray-800 text-gray-300 hover:bg-gray-750 hover:text-white"
      }`}
    >
      {label}
    </button>
  )
}

function FullscreenMessage({ message, onRespond }: { message: ChannelMessage; onRespond?: (text: string) => void }) {
  const isUser = message.role === "user"
  const isSystem = message.role === "system"

  if (isSystem) {
    return (
      <div className="text-center text-[10px] text-gray-600 py-1">{message.content}</div>
    )
  }

  return (
    <div className={`flex ${isUser ? "justify-end" : "justify-start"}`}>
      <div className={`max-w-[85%] px-3 py-2 rounded-2xl ${
        isUser
          ? "bg-blue-600 text-white"
          : "bg-gray-800 text-gray-200"
      }`}>
        {!isUser && (
          <div className="text-[10px] text-gray-500 mb-0.5 font-medium">{message.role}</div>
        )}
        <MessageRenderer message={message} variant={isUser ? "user" : "default"} onRespond={onRespond} />
        <div className={`text-[9px] mt-1 ${isUser ? "text-blue-300" : "text-gray-600"}`}>
          {new Date(message.created_at).toLocaleTimeString()}
        </div>
      </div>
    </div>
  )
}
