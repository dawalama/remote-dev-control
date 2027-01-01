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
  { label: "Ctrl+C", data: "\x03" },
  { label: "y", data: "y" },
  { label: "n", data: "n" },
]

// PTYs encode Ctrl+A through Ctrl+Z as the single bytes 1 through 26.
const CTRL_KEYS = Array.from("ABCDEFGHIJKLMNOPQRSTUVWXYZ", (letter, index) => ({
  letter,
  data: String.fromCharCode(index + 1),
}))

interface Props {
  scrollControls: React.ReactNode
  sendArrow: (key: string) => boolean
  sendToTerminal: (data: string) => boolean
  activateTextInput: (draft?: string) => void
}

export function TerminalKeyBar({ sendArrow, sendToTerminal, activateTextInput, scrollControls }: Props) {
  const [palette, setPalette] = useState<"keys" | "ctrl" | null>(null)
  const more = palette !== null
  const toast = useUIStore((s) => s.toast)
  const inputOpen = useUIStore((s) => !!s.textInput)
  const compose = (draft?: string) => {
    setPalette(null)
    activateTextInput(draft)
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
      {more && (
        <div className="absolute z-20 bottom-full inset-x-0 max-h-[65dvh] overflow-y-auto overscroll-contain space-y-1 border-y border-gray-700 bg-gray-800 p-2 shadow-xl">
          {palette === "ctrl" ? (
            <>
              <div className="flex items-center justify-between gap-2 text-sm text-gray-200">
                <span>Ctrl + letter</span>
                <button type="button" className="min-h-11 px-3 text-blue-300" onClick={() => setPalette("keys")}>
                  Back to keys
                </button>
              </div>
              <div role="group" aria-label="Ctrl shortcuts" className="grid grid-cols-6 @lg:grid-cols-9 gap-1">
                {CTRL_KEYS.map(({ letter, data }) => (
                  <button key={letter} type="button" aria-label={`Ctrl+${letter}`}
                    className="h-11 rounded-lg bg-gray-700 text-sm font-medium text-gray-100 active:bg-blue-600"
                    onClick={() => {
                      if (sendToTerminal(data)) setPalette(null)
                      else toast("Waiting for terminal connection", "warning")
                    }}>
                    {letter}
                  </button>
                ))}
              </div>
            </>
          ) : (
            <>
              <div className="grid grid-cols-4 @lg:grid-cols-6 gap-1">
                {VIRTUAL_KEYS.filter(({ label }) => label !== "Enter" && label !== "Esc").map(key)}
                <button type="button" className="rounded-lg bg-gray-700 text-sm" onClick={() => compose()}>Txt</button>
                <button type="button" className="rounded-lg bg-gray-700 text-sm" onClick={async () => {
                  try {
                    const text = await navigator.clipboard.readText()
                    if (text) { sendToTerminal(text); return }
                  } catch { /* Use manual input when clipboard access is unavailable. */ }
                  compose()
                }}>Paste</button>
              </div>
              <div className="flex items-center gap-2">
                <button type="button" className="h-11 shrink-0 rounded-lg bg-gray-700 px-4 text-sm text-blue-200 active:bg-blue-600"
                  aria-label="Ctrl" onClick={() => setPalette("ctrl")}>
                  Ctrl + …
                </button>
                <TypeHelperToggle />
              </div>
            </>
          )}
        </div>
      )}
      <div className="flex items-center gap-1 px-1.5 py-1.5">
        {scrollControls}
        <div className="hidden @2xl:flex flex-[4] gap-1">
          {!more && VIRTUAL_KEYS.slice(0, 4).map(key)}
        </div>
        {VIRTUAL_KEYS.filter(({ label }) => label === "Esc" || label === "Enter").map(key)}
        <button type="button" aria-expanded={more} onClick={() => setPalette(more ? null : "keys")}
          className="h-11 rounded-lg bg-gray-700 px-2 text-xs text-gray-200 aria-expanded:bg-blue-600">
          {more ? "Less" : "More"}
        </button>
        {!inputOpen && <HoldToTalk dictation onTranscript={compose} />}
      </div>
    </div>
  )
}
