import { useRef, useState } from "react"
import { Button } from "@/components/ui/button"
import { useMountEffect } from "@/hooks/use-mount-effect"
import { useUIStore } from "@/stores/ui-store"
import type { SelectionReader } from "./read-terminal-log"

type Snapshot = ReturnType<SelectionReader>

export function TerminalSelect({ reader, className }: {
  reader: React.RefObject<SelectionReader | null>
  className: string
}) {
  const [snapshot, setSnapshot] = useState<Snapshot | null>(null)
  const toast = useUIStore((s) => s.toast)

  const open = () => {
    const text = reader.current?.()
    if (!text || !(text.before + text.current).trim()) {
      toast("No terminal text to select yet", "info")
      return
    }
    setSnapshot(text)
  }

  return (
    <>
      <button type="button" className={className} onClick={open} aria-haspopup="dialog">
        Select
      </button>
      {snapshot && <SelectionDialog snapshot={snapshot} close={() => setSnapshot(null)} />}
    </>
  )
}

function SelectionDialog({ snapshot, close }: { snapshot: Snapshot; close: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null)
  const text = useRef<HTMLPreElement>(null)
  const current = useRef<HTMLSpanElement>(null)
  const [selected, setSelected] = useState("")
  const [message, setMessage] = useState("")

  useMountEffect(() => {
    const modal = dialog.current!
    const output = text.current!
    modal.showModal()
    if (snapshot.atBottom) output.scrollTop = output.scrollHeight
    else current.current?.scrollIntoView({ block: "start" })

    const update = () => {
      const selection = window.getSelection()
      const inside = selection && output.contains(selection.anchorNode) && output.contains(selection.focusNode)
      setSelected(inside ? selection.toString() : "")
      setMessage("")
    }
    document.addEventListener("selectionchange", update)
    return () => {
      document.removeEventListener("selectionchange", update)
      modal.close()
    }
  })

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(selected || snapshot.before + snapshot.current)
      setMessage(selected ? "Selection copied" : "Terminal text copied")
    } catch {
      setMessage("Long-press the text and choose Copy from your device menu.")
    }
  }

  return (
    <dialog ref={dialog} aria-label="Select terminal text" onCancel={close}
      className="m-0 h-dvh max-h-none w-full max-w-none bg-gray-950 text-gray-100 open:flex open:flex-col">
      <div className="flex shrink-0 items-center gap-2 bg-gray-800 px-3 py-2 select-none">
        <span className="flex-1 text-sm font-medium">Select text</span>
        <Button variant="utility" size="toolbar" onPointerDown={e => e.preventDefault()} onClick={copy}>
          {selected ? "Copy selection" : "Copy all"}
        </Button>
        <Button variant="action" size="toolbar" onClick={close}>Done</Button>
      </div>
      <p role="status" className="shrink-0 bg-gray-900 px-3 py-2 text-xs text-gray-300 select-none">
        {message || "Long-press and drag to select. The terminal keeps running."}
      </p>
      <pre ref={text}
        className="terminal-log relative min-h-0 flex-1 overflow-auto overscroll-contain whitespace-pre-wrap p-3 pb-[env(safe-area-inset-bottom)] select-text [overflow-wrap:anywhere]"
      >{snapshot.before}<span ref={current}>{snapshot.current}</span></pre>
    </dialog>
  )
}
