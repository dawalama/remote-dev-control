import { useRef, useState } from "react"
import { RefreshCw, Upload } from "lucide-react"
import { useMountEffect } from "@/hooks/use-mount-effect"
import { useProjectStore } from "@/stores/project-store"
import { useChannelStore } from "@/stores/channel-store"
import { useUIStore } from "@/stores/ui-store"
import { GET, PATCH, api } from "@/lib/api"
import { ContextImage, ContextViewerModal } from "@/features/modals/context-viewer"
import { contextName, copyContextPath, deleteContext, type ContextSnapshot } from "@/lib/attachments"

interface Props {
  defaultExpanded?: boolean
  project?: string
  onPick?: (ctx: ContextSnapshot) => void
}

export function ContextsCard({ defaultExpanded, project, onPick }: Props) {
  const current = useProjectStore(s => s.currentProject)
  const names = useChannelStore(s => s.channels.find(c => c.id === s.activeChannelId)?.project_names)
  const projects = project ? [project] : names?.length ? names : current ? [current] : []
  const [expanded, setExpanded] = useState(defaultExpanded ?? false)
  return (
    <div className="min-w-0 space-y-2">
      {!defaultExpanded && (
        <button className="min-h-11 text-sm text-gray-200" onClick={() => setExpanded(!expanded)} aria-expanded={expanded}>
          Attachments {expanded ? "▲" : "▼"}
        </button>
      )}
      {(defaultExpanded || expanded) && <Library key={JSON.stringify(projects)} scope={projects} onPick={onPick} />}
    </div>
  )
}

const field = "min-h-11 min-w-0 rounded-lg border border-gray-600 bg-gray-900 px-2 text-sm text-gray-100"

function Library({ scope, onPick }: { scope: string[]; onPick?: Props["onPick"] }) {
  const toast = useUIStore(s => s.toast)
  const projects = useProjectStore(s => s.projects)
  const [destination, setDestination] = useState(scope[0] || "")
  const [items, setItems] = useState<ContextSnapshot[]>([])
  const [viewId, setViewId] = useState("")
  const [editId, setEditId] = useState("")
  const [query, setQuery] = useState("")
  const [sort, setSort] = useState("new")
  const [limit, setLimit] = useState(30)
  const [more, setMore] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState(false)
  const input = useRef<HTMLInputElement>(null)

  const load = async (count = limit) => {
    setBusy(true)
    setError(false)
    try {
      const groups = await Promise.all((scope.length ? scope : [""]).map(project => {
        const params = new URLSearchParams({ limit: String(count), project })
        return GET<ContextSnapshot[]>(`/context?${params}`)
      }))
      setItems([...new Map(groups.flat().map(ctx => [ctx.id, ctx])).values()])
      setMore(groups.some(group => group.length === count))
      setLimit(count)
    } catch {
      setError(true)
    } finally {
      setBusy(false)
    }
  }
  useMountEffect(() => { void load() })

  const upload = async (file: File) => {
    const form = new FormData()
    form.append("file", file)
    form.append("project", destination)
    setBusy(true)
    try {
      const uploaded = await api<{ path: string }>("/context/upload", { method: "POST", body: form })
      const copied = !onPick && await navigator.clipboard?.writeText(uploaded.path).then(() => true, () => false)
      setQuery("")
      setSort("new")
      await load()
      toast(copied ? "Uploaded and copied path" : "Uploaded", "success")
    } catch {
      toast("Upload failed", "error")
      setBusy(false)
    }
  }

  const remove = async (ctx: ContextSnapshot) => {
    try {
      if (!await deleteContext(ctx)) return
      setItems(list => list.filter(item => item.id !== ctx.id))
      toast("Attachment deleted", "success")
    } catch {
      toast("Could not delete attachment", "error")
    }
  }

  const filter = query.trim().toLowerCase()
  const visible = items.filter(ctx =>
    [ctx.title, ctx.description, ctx.url, ctx.project].some(value => value?.toLowerCase().includes(filter)) || !filter
  ).sort((a, b) => sort === "name" ? contextName(a).localeCompare(contextName(b))
    : sort === "old" ? a.timestamp.localeCompare(b.timestamp) : b.timestamp.localeCompare(a.timestamp))

  return (
    <div className="space-y-2">
      <div className="flex items-center gap-2">
        <input ref={input} type="file" className="hidden" onChange={e => {
          const file = e.target.files?.[0]
          if (file) void upload(file)
          e.target.value = ""
        }} />
        <button disabled={busy || !destination} onClick={() => input.current?.click()}
          className="flex min-h-11 items-center gap-2 rounded-lg bg-blue-600 px-3 text-sm text-white disabled:opacity-50">
          <Upload size={16} /> Upload
        </button>
        {scope.length === 1 ? (
          <span className="min-w-0 flex-1 truncate text-xs text-gray-400">to {destination}</span>
        ) : (
          <select aria-label="Upload to project" className={`${field} flex-1`} value={destination} onChange={e => setDestination(e.target.value)}>
            <option value="" disabled>Choose project</option>
            {(scope.length ? scope : projects.map(p => p.name)).map(name => <option key={name}>{name}</option>)}
          </select>
        )}
        <button aria-label="Refresh attachments" disabled={busy} className="grid size-11 place-items-center text-gray-300" onClick={() => load()}>
          <RefreshCw className={busy ? "animate-spin" : ""} size={18} />
        </button>
      </div>
      <div className="flex gap-2">
        <input data-no-global-intercept className={`${field} flex-1`} type="search" placeholder="Search attachments" aria-label="Search attachments"
          value={query} onChange={e => setQuery(e.target.value)} />
        <select className={field} aria-label="Sort attachments" value={sort} onChange={e => setSort(e.target.value)}>
          <option value="new">Newest</option><option value="old">Oldest</option><option value="name">Name</option>
        </select>
      </div>
      {error && <p role="alert" className="text-sm text-red-300">Could not load attachments. Try refreshing.</p>}
      {!busy && !error && !visible.length && <p className="py-4 text-center text-sm text-gray-400">{filter ? "No matches" : "No attachments yet"}</p>}
      {visible.map(ctx => (
        <div key={ctx.id} className="rounded-xl border border-gray-700 bg-gray-900 p-2">
          <button className="flex w-full items-center gap-3 text-left" onClick={() => setViewId(ctx.id)} aria-label={`Preview ${contextName(ctx)}`}>
            <div className="h-20 w-24 shrink-0 overflow-hidden rounded-lg sm:w-36"><ContextImage ctx={ctx} /></div>
            <div className="min-w-0 flex-1">
              <p className="line-clamp-2 break-all text-sm text-gray-100">{contextName(ctx)}</p>
              <p className="truncate text-xs text-gray-400">{ctx.project || "Unassigned"} · {new Date(ctx.timestamp).toLocaleDateString()}</p>
              <span className="text-xs text-blue-300">Preview</span>
            </div>
          </button>
          {editId === ctx.id ? (
            <EditAttachment ctx={ctx} close={() => setEditId("")} saved={() => { setEditId(""); void load() }} />
          ) : (
            <div className="mt-1 flex flex-wrap items-center gap-2 text-sm">
              <button className="min-h-11 px-1 text-gray-200" onClick={() => setEditId(ctx.id)}>Edit</button>
              <button className="min-h-11 px-1 text-red-400" onClick={() => remove(ctx)}>Delete</button>
              {onPick ? (
                <button className="ml-auto min-h-11 rounded-lg bg-blue-600 px-3 text-white" onClick={() => onPick(ctx)}>Insert</button>
              ) : (
                <button className="ml-auto min-h-11 px-1 text-blue-300" onClick={() => copyContextPath(ctx)}>Copy path</button>
              )}
            </div>
          )}
        </div>
      ))}
      {more && <button className="min-h-11 w-full text-sm text-blue-300" disabled={busy} onClick={() => load(limit + 30)}>Load older attachments</button>}
      {viewId && <ContextViewerModal contextId={viewId} onPick={onPick} onClose={() => setViewId("")} onDeleted={() => load()} />}
    </div>
  )
}

function EditAttachment({ ctx, close, saved }: { ctx: ContextSnapshot; close: () => void; saved: () => void }) {
  const projects = useProjectStore(s => s.projects)
  const toast = useUIStore(s => s.toast)
  const [title, setTitle] = useState(contextName(ctx))
  const [project, setProject] = useState(ctx.project || "")
  const [saving, setSaving] = useState(false)
  const names = new Set(projects.map(p => p.name))
  if (ctx.project) names.add(ctx.project)
  const save = async () => {
    setSaving(true)
    try {
      await PATCH(`/context/${encodeURIComponent(ctx.id)}`, { title: title.trim(), project: project || undefined })
      toast("Attachment updated", "success")
      saved()
    } catch {
      toast("Could not update attachment", "error")
      setSaving(false)
    }
  }
  return (
    <form className="mt-2 grid gap-2 text-sm text-gray-300" onSubmit={e => { e.preventDefault(); void save() }}>
      <label className="grid gap-1">Name
        <input className={field} data-no-global-intercept required maxLength={200} value={title} onChange={e => setTitle(e.target.value)} />
      </label>
      <label className="grid gap-1">Project
        <select aria-label="Project" className={field} value={project} onChange={e => setProject(e.target.value)}>
          {!ctx.project && <option value="">Unassigned</option>}
          {[...names].sort().map(name => <option key={name}>{name}</option>)}
        </select>
      </label>
      <div className="flex justify-end gap-3">
        <button disabled={saving} type="button" onClick={close}>Cancel</button>
        <button disabled={saving || !title.trim()} className="min-h-11 rounded-lg bg-blue-600 px-4 text-white">Save</button>
      </div>
    </form>
  )
}
