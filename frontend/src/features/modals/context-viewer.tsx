import { useRef, useState } from "react"
import { createPortal } from "react-dom"
import { File, X } from "lucide-react"
import { BLOB, GET } from "@/lib/api"
import { useMountEffect } from "@/hooks/use-mount-effect"
import { useUIStore } from "@/stores/ui-store"
import { contextName, copyContextPath, deleteContext, isImage, type ContextSnapshot } from "@/lib/attachments"

interface A11yNode {
  role: string
  name?: string
  children?: A11yNode[]
}

// Image tags cannot send RDC's authorization header. Load only visible previews.
export function ContextImage({ ctx, full = false }: { ctx: ContextSnapshot; full?: boolean }) {
  const host = useRef<HTMLDivElement>(null)
  const [src, setSrc] = useState("")
  const [failed, setFailed] = useState(false)
  const [zoom, setZoom] = useState(false)
  useMountEffect(() => {
    if (!host.current || !isImage(ctx)) return
    let active = true
    let url = ""
    const observer = new IntersectionObserver(([entry]) => {
      if (!entry.isIntersecting) return
      observer.disconnect()
      void BLOB(`/context/${encodeURIComponent(ctx.id)}/screenshot`).then(blob => {
        if (!active) return
        url = URL.createObjectURL(blob)
        setSrc(url)
      }).catch(() => { if (active) setFailed(true) })
    })
    observer.observe(host.current)
    return () => {
      active = false
      observer.disconnect()
      if (url) URL.revokeObjectURL(url)
    }
  })
  return (
    <div ref={host} className="h-full w-full overflow-auto bg-black/40 text-gray-400">
      {failed || !isImage(ctx) ? (
        <div className="flex h-full flex-col items-center justify-center gap-2 text-sm">
          <File aria-hidden="true" />
          {full && (failed ? "Preview unavailable" : "No image preview for this file")}
        </div>
      ) : !src ? (
        <div className="h-full animate-pulse bg-gray-700" aria-label="Loading preview" />
      ) : full ? (
        <button type="button" aria-label={zoom ? "Fit image" : "Zoom in"} onClick={() => setZoom(!zoom)}
          className={zoom ? "block w-max cursor-zoom-out" : "block h-full w-full cursor-zoom-in"}>
          <img src={src} alt={contextName(ctx)} onError={() => setFailed(true)}
            className={zoom ? "max-w-none min-w-[160vw]" : "h-full w-full object-contain"} />
        </button>
      ) : <img src={src} alt="" onError={() => setFailed(true)} className="h-full w-full object-contain" />}
    </div>
  )
}

interface ViewerProps {
  contextId: string
  onClose: () => void
  onDeleted?: () => void
  onPick?: (ctx: ContextSnapshot) => void
}

export function ContextViewerModal(props: ViewerProps) {
  return createPortal(<Viewer key={props.contextId} {...props} />, document.body)
}

function Viewer({ contextId, onClose, onDeleted, onPick }: ViewerProps) {
  const dialog = useRef<HTMLDialogElement>(null)
  const toast = useUIStore((s) => s.toast)
  const [detail, setDetail] = useState<ContextSnapshot & { a11y?: A11yNode[] } | null>(null)
  const [failed, setFailed] = useState(false)
  useMountEffect(() => {
    const node = dialog.current!
    node.showModal()
    void GET<ContextSnapshot>(`/context/${encodeURIComponent(contextId)}`).then(setDetail).catch(() => setFailed(true))
    return () => node.close()
  })

  const remove = async () => {
    try {
      if (!detail || !await deleteContext(detail)) return
      onDeleted?.()
      onClose()
      toast("Attachment deleted", "success")
    } catch {
      toast("Could not delete attachment", "error")
    }
  }

  return (
    <dialog ref={dialog} onCancel={onClose} aria-label="Attachment preview"
      className="m-auto h-app w-full max-h-none max-w-none bg-gray-900 text-gray-200 backdrop:bg-black/80 sm:h-[92dvh] sm:w-[94vw] sm:rounded-xl">
      <div className="flex h-full flex-col">
        <div className="flex shrink-0 items-center gap-2 border-b border-gray-700 px-3 py-1">
          <div className="min-w-0 flex-1">
            <h2 className="truncate text-sm font-medium">{detail ? contextName(detail) : "Preview"}</h2>
            {detail && <p className="truncate text-xs text-gray-400">{detail.project || "Unassigned"} · {new Date(detail.timestamp).toLocaleString()}</p>}
          </div>
          <button aria-label="Close preview" className="grid size-11 place-items-center" onClick={onClose}><X /></button>
        </div>
        <div className="min-h-0 flex-1">
          {detail ? <ContextImage ctx={detail} full /> :
            <p className="p-4 text-sm">{failed ? "Could not load attachment" : "Loading…"}</p>}
        </div>
        {detail && (
          <>
            {(detail.url || Array.isArray(detail.a11y)) && (
              <details className="max-h-[30vh] overflow-auto px-3 py-2 text-xs">
                <summary className="cursor-pointer">Capture details</summary>
                <p className="break-all">{detail.url}</p>
                {Array.isArray(detail.a11y) && renderA11yTree(detail.a11y, 0)}
              </details>
            )}
            <div className="flex shrink-0 flex-wrap items-center gap-2 border-t border-gray-700 p-2 pb-[max(8px,env(safe-area-inset-bottom))] text-sm">
              <button className="min-h-11 px-2 text-red-400" onClick={remove}>Delete</button>
              <button className="ml-auto min-h-11 px-2 text-blue-300" onClick={() => copyContextPath(detail)}>Copy path</button>
              {onPick && <button className="min-h-11 rounded-lg bg-blue-600 px-3 text-white" onClick={() => onPick(detail)}>Insert</button>}
            </div>
          </>
        )}
      </div>
    </dialog>
  )
}

function renderA11yTree(nodes: A11yNode[], depth: number): React.ReactNode[] {
  return nodes.flatMap((node, i) => {
    const items: React.ReactNode[] = [
      <div
        key={`${depth}-${i}`}
        className="text-[10px] text-gray-300"
        style={{ paddingLeft: `${depth * 12}px` }}
      >
        <span className="text-purple-400">{node.role}</span>
        {node.name && <span className="text-gray-400 ml-1">"{node.name}"</span>}
      </div>,
    ]
    if (node.children) {
      items.push(...renderA11yTree(node.children, depth + 1))
    }
    return items
  })
}
