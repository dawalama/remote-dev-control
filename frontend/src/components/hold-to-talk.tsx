import { Mic } from "lucide-react"
import { usePushToTalk } from "@/hooks/use-push-to-talk"
import { useUIStore } from "@/stores/ui-store"

interface Props {
  onTranscript: (text: string) => void
  transcript?: string
  dictation?: boolean
}

export function HoldToTalk({ onTranscript, transcript, dictation }: Props) {
  const toast = useUIStore((s) => s.toast)
  const ptt = usePushToTalk({ onTranscript, onNotice: toast })
  const recording = ptt.status === "recording"
  const busy = ptt.status === "transcribing"
  const label = dictation ? "Hold to dictate" : "Hold to talk"
  const hint = dictation ? "Release to review terminal text" : "Release to send to Control"
  const status = recording
    ? ptt.cancelling ? "Release to cancel" : `Listening · ${(ptt.durationMs / 1000).toFixed(1)}s · ${hint} · ← Slide to cancel`
    : busy ? "Transcribing…" : transcript

  return (
    <>
      <button
        type="button"
        {...ptt.buttonProps}
        aria-label={label}
        title={`${label} · ${hint} · Slide left to cancel`}
        disabled={busy}
        className={`flex shrink-0 items-center justify-center gap-1.5 rounded-lg border px-2 min-h-11 touch-none select-none text-xs font-medium ${recording
          ? ptt.cancelling ? "bg-amber-600 text-white border-amber-400" : "bg-red-600 text-white border-red-400"
          : "border-blue-500/40 bg-blue-500/10 text-blue-300 hover:bg-blue-500/20 disabled:opacity-60"}`}
      >
        <Mic className="w-4 h-4" />
        <span className="hidden sm:inline">{label}</span>
        <span className="sm:hidden">Hold</span>
      </button>
      {status && (
        <div role="status" className="pointer-events-none fixed top-16 left-1/2 -translate-x-1/2 z-[100] max-w-[90vw] w-max text-center rounded-2xl bg-gray-900 border border-gray-700 px-4 py-2 text-xs text-gray-100 shadow-xl">
          {status}
        </div>
      )}
    </>
  )
}
