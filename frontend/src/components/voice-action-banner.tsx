import { AlertTriangle, X } from "lucide-react"
import { useVoiceActionStore } from "@/stores/voice-action-store"
import { useMountEffect } from "@/hooks/use-mount-effect"

/**
 * 2-second cancellable banner for stateful voice commands (e.g. approve, restart, stop).
 * Lets the user abort before execution with 1 tap or Escape.
 */
export function VoiceActionBanner() {
  const pending = useVoiceActionStore((s) => s.pending)
  const cancel = useVoiceActionStore((s) => s.cancel)
  const confirmNow = useVoiceActionStore((s) => s.confirmNow)

  useMountEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape" && useVoiceActionStore.getState().pending) {
        e.preventDefault()
        useVoiceActionStore.getState().cancel()
      }
    }
    window.addEventListener("keydown", onKeyDown)
    return () => window.removeEventListener("keydown", onKeyDown)
  })

  if (!pending) return null

  return (
    <div
      role="alert"
      className="fixed top-14 left-1/2 -translate-x-1/2 z-[120] w-[calc(100%-24px)] max-w-md rounded-xl bg-gray-900/95 border border-amber-500/60 shadow-2xl backdrop-blur-md px-3.5 py-2.5"
    >
      <div className="flex items-center justify-between gap-2.5">
        <div className="flex items-center gap-2 min-w-0">
          <AlertTriangle className="w-4 h-4 text-amber-400 flex-shrink-0" />
          <span className="text-xs font-medium text-gray-100 truncate">{pending.label}</span>
        </div>
        <div className="flex items-center gap-1.5 flex-shrink-0">
          <button
            type="button"
            onClick={confirmNow}
            className="px-2 py-1 rounded-md text-[11px] font-medium bg-amber-500/20 text-amber-300 hover:bg-amber-500/30 transition-colors"
          >
            Now
          </button>
          <button
            type="button"
            onClick={cancel}
            className="flex items-center gap-1 px-2.5 py-1 rounded-md text-[11px] font-semibold bg-red-600 text-white hover:bg-red-500 transition-colors"
          >
            <X className="w-3 h-3" />
            Cancel
          </button>
        </div>
      </div>
    </div>
  )
}
