import type { submitDictation } from "./submit-dictation"
import { TypeHelperToggle } from "@/components/type-helper-toggle"
import { useState } from "react"
import { HoldToTalk } from "@/components/hold-to-talk"
import { useUIStore } from "@/stores/ui-store"

const VIRTUAL_KEYS = [
  { label: "↑", data: "\x1b[A" },
  { label: "↓", data: "\x1b[B" },
  { label: "←", data: "\x1b[D" },
  { label: "→", data: "\x1b[C" },
  { label: "Enter", data: "\r" },
  { label: "PgUp", data: "\x1b[5~" },
  { label: "PgDn", data: "\x1b[6~" },
  { label: "Tab", data: "\t" },
  { label: "Esc", data: "\x1b" },
  { label: "C-c", data: "\x03" },
  { label: "y", data: "y" },
  { label: "n", data: "n" },
]

interface Props {
  scrollControls: React.ReactNode
  onSubmitDraft: (text: string) => ReturnType<typeof submitDictation>
  sendArrow: (key: string) => boolean
  sendToTerminal: (data: string) => boolean
  activateTextInput: () => void
}

export function TerminalKeyBar({ onSubmitDraft, sendArrow, sendToTerminal, activateTextInput, scrollControls }: Props) {
  const [more, setMore] = useState(false)
  const toast = useUIStore((s) => s.toast)
  const [draft, setDraft] = useState<string | null>(null)

  const [submitting, setSubmitting] = useState(false)

  const submitDraft = async () => {
    if (!draft?.trim() || submitting) return
    setSubmitting(true)
    try {
      const result = await onSubmitDraft(draft)
      if (result === "sent") setDraft(null)
      else if (result === "offline") toast("Waiting for terminal connection", "warning")
      else toast("Connection lost before Enter. Check the terminal before retrying.", "warning")
    } catch {
      toast("Could not submit. Check the terminal before retrying.", "error")
    } finally {
      setSubmitting(false)
    }
  }

  const key = ({ label, data }: typeof VIRTUAL_KEYS[number]) => (
    <button key={label} type="button" className="flex-1 min-w-0 h-11 rounded-lg bg-gray-700 text-sm text-gray-200 active:bg-blue-600"
      onClick={() => {
        const sent = "↑↓←→".includes(label) ? sendArrow(data) : sendToTerminal(data)
        if (!sent) toast("Waiting for terminal connection", "warning")
      }}>
      {label}
    </button>
  )
  return (
    <div className="@container relative shrink-0 border-t border-gray-700 bg-gray-800 pb-[env(safe-area-inset-bottom)]">
      {draft !== null ? (
        <div className="flex flex-col gap-2 p-2">
          <textarea
            data-no-global-intercept
            aria-label="Review terminal dictation"
            className="w-full resize-none rounded-md bg-gray-950 p-2 text-base text-gray-100"
            rows={3}
            readOnly={submitting}
            value={draft}
            onChange={(event) => setDraft(event.target.value)}
          />
          <div className="flex justify-end gap-2 text-sm">
            <button type="button" className="px-3 py-2 text-gray-300" disabled={submitting} onClick={() => setDraft(null)}>
              Cancel
            </button>
            <button
              type="button"
              disabled={submitting || !draft.trim()}
              className="rounded-md bg-blue-600 px-4 py-2 text-white disabled:opacity-50"
              onClick={submitDraft}
            >
              {submitting ? "Submitting…" : "Submit to terminal"}
            </button>
          </div>
        </div>
      ) : (
        <>
          {more && (
            <div className="absolute z-20 bottom-full inset-x-0 space-y-1 border-y border-gray-700 bg-gray-800 p-2 shadow-xl">
              <div className="grid grid-cols-4 @lg:grid-cols-6 gap-1">
                {VIRTUAL_KEYS.filter(({ label }) => label !== "Enter" && label !== "Esc").map(key)}
                <button type="button" className="rounded-lg bg-gray-700 text-sm" onClick={activateTextInput}>Txt</button>
                <button type="button" className="rounded-lg bg-gray-700 text-sm" onClick={async () => {
                  try {
                    const text = await navigator.clipboard.readText()
                    if (text) { sendToTerminal(text); return }
                  } catch { /* Use manual input when clipboard access is unavailable. */ }
                  activateTextInput()
                }}>Paste</button>
              </div>
              <TypeHelperToggle />
            </div>
          )}
          <div className="flex items-center gap-1 px-1.5 py-1.5">
            {scrollControls}
            <div className="hidden @2xl:flex flex-[4] gap-1">
              {!more && VIRTUAL_KEYS.slice(0, 4).map(key)}
            </div>
            {VIRTUAL_KEYS.filter(({ label }) => label === "Esc" || label === "Enter").map(key)}
            <button type="button" aria-expanded={more} onClick={() => setMore(!more)}
              className="h-11 rounded-lg bg-gray-700 px-2 text-xs text-gray-200 aria-expanded:bg-blue-600">
              {more ? "Less" : "More"}
            </button>
            <HoldToTalk dictation onTranscript={(text) => { setMore(false); setDraft(text) }} />
          </div>
        </>
      )}
    </div>
  )
}
