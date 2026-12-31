import { Button } from "@/components/ui/button"
import { Mic } from "lucide-react"
import { usePushToTalk } from "@/hooks/use-push-to-talk"
import { useUIStore } from "@/stores/ui-store"

interface Props {
  onTranscript: (text: string) => void
  transcript?: string
  dictation?: boolean
  navigation?: boolean
}

export function HoldToTalk({ onTranscript, transcript, dictation, navigation }: Props) {
  const toast = useUIStore((s) => s.toast)
  const ptt = usePushToTalk({ onTranscript, onNotice: toast })
  return <HoldButton ptt={ptt} transcript={transcript} dictation={dictation} navigation={navigation} />
}

export function HoldButton({ ptt, transcript, dictation, navigation, editor }: Omit<Props, "onTranscript"> & {
  ptt: ReturnType<typeof usePushToTalk>
  editor?: boolean
}) {
  const recording = ptt.status === "recording"
  const busy = ptt.status === "transcribing"
  const label = dictation ? "Hold to dictate" : "Hold to talk"
  const hint = editor ? "Release to add text" : dictation ? "Release to review terminal text" : "Release to send to Control"
  const status = recording
    ? ptt.cancelling ? "Release to cancel" : `Listening · ${(ptt.durationMs / 1000).toFixed(1)}s · ${hint} · ← Slide to cancel`
    : busy ? "Transcribing…" : transcript

  const size = navigation ? "h-auto min-h-11 flex-col gap-1 text-[10px] px-1"
    : dictation ? "min-h-11 px-2" : "px-3"
  const color = recording ? ptt.cancelling ? "bg-amber-400 text-black" : "bg-red-700 text-white" : ""
  const shortLabel = navigation && recording ? ptt.cancelling ? "Cancel" : "Release" : "Hold"

  return (
    <>
      <Button variant={navigation ? "utility" : "action"} size="toolbar"
        type="button"
        {...ptt.buttonProps}
        aria-label={label}
        title={`${label} · ${hint} · Slide left to cancel`}
        disabled={busy}
        className={`touch-none select-none ${size} ${color}`}
      >
        <Mic className="w-4 h-4" />
        {!navigation && <span className="hidden sm:inline">{label}</span>}
        <span className={navigation ? "" : "sm:hidden"}>{shortLabel}</span>
      </Button>
      {status && (
        <div role="status" className={editor
          ? "absolute top-full inset-x-0 bg-gray-900 p-2 text-center text-xs text-gray-100"
          : "pointer-events-none fixed top-16 left-1/2 -translate-x-1/2 z-[100] max-w-[90vw] w-max text-center rounded-2xl bg-gray-900 border border-gray-700 px-4 py-2 text-xs text-gray-100 shadow-xl"}>
          {status}
        </div>
      )}
    </>
  )
}
