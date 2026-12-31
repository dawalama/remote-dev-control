import { useMountEffect } from "@/hooks/use-mount-effect"
import { useState, useRef } from "react"
import { X } from "lucide-react"
import { useUIStore, type TextInputRequest } from "@/stores/ui-store"
import { HoldButton } from "./hold-to-talk"
import { Button } from "./ui/button"
import { usePushToTalk } from "@/hooks/use-push-to-talk"

const SELF_ATTR = "data-global-text-input"
const TEXT_TYPES = new Set(["text", "search", "url", "email", "tel", "number", ""])


/**
 * Global floating text input bar — appears at the TOP of the screen.
 *
 * On kiosk/mobile layouts, intercepts taps on lower-screen text fields in the
 * page so the on-screen keyboard never pushes or hides content.  We use
 * pointerdown + preventDefault to stop focus from ever reaching the native
 * element, then open our own input bar at the top of the screen.
 */
export function GlobalTextInput() {
  const request = useUIStore((s) => s.textInput)
  const typeHelper = useUIStore((s) => s.typeHelper)
  const layout = useUIStore((s) => s.layout)
  const openTextInput = useUIStore((s) => s.openTextInput)
  return (
    <>
      <InputInterceptor key={layout + typeHelper} layout={layout} typeHelper={typeHelper} openTextInput={openTextInput} />
      {request && <InputBar request={request} />}
    </>
  )
}

function InputInterceptor({ layout, typeHelper, openTextInput }: {
  layout: string
  typeHelper: boolean
  openTextInput: ReturnType<typeof useUIStore.getState>["openTextInput"]
}) {
  // ── Auto-intercept taps on inputs for kiosk / mobile ────────────────
  useMountEffect(() => {
    if (!typeHelper || (layout !== "kiosk" && layout !== "mobile")) return

    const handler = (e: PointerEvent) => {
      // Walk from target up to find an input/textarea
      const el = (e.target as HTMLElement)?.closest?.("input, textarea") as
        | HTMLInputElement
        | HTMLTextAreaElement
        | null
      if (!el || el.disabled || el.readOnly || el.closest(".xterm")) return

      // Don't intercept our own input or elements that opt out
      if (el.hasAttribute(SELF_ATTR)) return
      if (el.hasAttribute("data-no-global-intercept")) return

      const tag = el.tagName
      if (tag !== "INPUT" && tag !== "TEXTAREA") return

      // Skip non-text inputs (checkboxes, radios, file pickers, etc.)
      if (tag === "INPUT" && !TEXT_TYPES.has((el as HTMLInputElement).type || "")) return

      // Skip if the input is in the top half of the viewport — keyboard won't cover it
      const rect = el.getBoundingClientRect()
      if (rect.top < window.innerHeight * 0.5) return

      // Prevent the native focus + keyboard from appearing
      e.preventDefault()

      // Determine label from placeholder or nearby context
      const hint =
        el.placeholder ||
        el.getAttribute("aria-label") ||
        el.closest("label")?.textContent?.trim() ||
        "Input"

      openTextInput({
        label: hint,
        initialValue: el.value,
        submit: (typed) => {
          if (!el.isConnected) throw new Error("Input closed")
          // Feed the value back through React's native input event path.
          const proto = tag === "TEXTAREA" ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype
          const setter = Object.getOwnPropertyDescriptor(proto, "value")?.set
          if (setter) setter.call(el, typed)
          else el.value = typed
          el.dispatchEvent(new Event("input", { bubbles: true }))
          el.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true }))
        },
      })
    }

    // Capture phase so we intercept before React synthetic events
    document.addEventListener("pointerdown", handler, true)
    return () => document.removeEventListener("pointerdown", handler, true)
  })

  return null
}

function resize(el: HTMLTextAreaElement | null) {
  if (!el) return
  el.style.height = "auto"
  el.style.height = el.scrollHeight + "px"
}

function InputBar({ request }: { request: TextInputRequest }) {
  const { label, action, initialValue = "" } = request
  const close = useUIStore((s) => s.closeTextInput)
  const layout = useUIStore((s) => s.layout)
  const [text, setText] = useState(initialValue)
  const [notice, setNotice] = useState("")
  const [sending, setSending] = useState(false)
  const dialog = useRef<HTMLDialogElement>(null)
  const input = useRef<HTMLTextAreaElement>(null)
  const ptt = usePushToTalk({
    onTranscript: (value) => {
      setNotice("")
      setText((prev) => prev + (prev && !/\s$/.test(prev) ? " " : "") + value)
    },
    onNotice: setNotice,
  })
  const busy = sending || ptt.status !== "idle"

  useMountEffect(() => {
    const el = dialog.current!
    el.showModal()
    resize(input.current)
    if (!action || !initialValue) {
      input.current?.focus()
      input.current?.setSelectionRange(initialValue.length, initialValue.length)
    }
    return () => el.close()
  })

  const send = async () => {
    if (busy || !text.trim()) return
    setSending(true)
    try {
      const error = await request.submit(text)
      if (error) setNotice(error)
      else if (useUIStore.getState().textInput === request) close()
    } catch {
      setNotice("Could not send. Check the destination before retrying.")
    } finally {
      setSending(false)
    }
  }

  return (
    <dialog
      ref={dialog}
      aria-label={label}
      data-global-text-input-bar
      onCancel={(event) => {
        event.preventDefault()
        if (!sending) close()
      }}
      className="fixed inset-x-0 top-0 bottom-auto m-0 w-full max-w-none overflow-visible bg-gray-800 px-2 py-2 text-gray-100 shadow-2xl backdrop:bg-black/30"
    >
      <div className="mx-auto max-w-6xl">
        <div className="flex items-center justify-between pl-1">
          <span className="truncate text-sm font-medium">{label}</span>
          <Button type="button" variant="utility" size="icon" aria-label="Cancel" disabled={sending} onClick={close}>
            <X />
          </Button>
        </div>
        <textarea
          ref={(el) => {
            input.current = el
            resize(el)
          }}
          aria-label={action ? "Terminal draft" : label}
          data-global-text-input
          readOnly={sending}
          value={text}
          onChange={(event) => setText(event.target.value)}
          onKeyDown={(event) => {
            if (!action && layout === "desktop" && event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
              event.preventDefault()
              void send()
            }
          }}
          placeholder="Type or hold the mic to dictate…"
          rows={1}
          className="block max-h-[40dvh] w-full resize-none rounded border border-gray-600 bg-gray-900 p-2 text-base focus:border-blue-500"
        />
        <div className="mt-2 flex flex-wrap items-center gap-1">
          {!sending && <HoldButton ptt={ptt} editor dictation />}
          <div className="flex-1" />
          {text && (
            <Button variant="utility" size="toolbar" disabled={busy} onClick={() => {
              setText("")
              setNotice("")
              input.current?.focus()
            }}>Clear</Button>
          )}
          <Button variant="action" size="toolbar" disabled={busy || !text.trim()} onClick={send}>
            {sending ? "Sending…" : action ?? "Send"}
          </Button>
        </div>
        {notice && !busy && <p role="alert" className="mt-2 text-xs text-amber-300">{notice}</p>}
      </div>
    </dialog>
  )
}
