import { useState } from "react"
import { useChannelStore, type Channel } from "@/stores/channel-store"
import { useProjectStore } from "@/stores/project-store"
import { useUIStore } from "@/stores/ui-store"
import { CollectionPicker } from "@/components/collection-picker"
import { PATCH, POST, DELETE as DEL } from "@/lib/api"
import { SettingsDialog } from "@/components/settings-dialog"
import { Button } from "@/components/ui/button"
import { moveProject, refreshAssignments } from "@/lib/project-assignment"

export function SettingsGear() {
  return (
    <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <circle cx="12" cy="12" r="3" />
      <path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 1 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06A1.65 1.65 0 0 0 4.68 15a1.65 1.65 0 0 0-1.51-1H3a2 2 0 1 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06A1.65 1.65 0 0 0 9 4.68a1.65 1.65 0 0 0 1-1.51V3a2 2 0 1 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06A1.65 1.65 0 0 0 19.4 9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 1 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z" />
    </svg>
  )
}

export function ChannelSettings({ channelId, onClose }: { channelId: string; onClose: () => void }) {
  const channel = useChannelStore((s) => s.channels.find((c) => c.id === channelId))
  return channel ? <WorkstreamSettings key={channelId} channel={channel} onClose={onClose} /> : null
}

function WorkstreamSettings({ channel, onClose }: { channel: Channel; onClose: () => void }) {
  const projects = useProjectStore((s) => s.projects)
  const collections = useProjectStore((s) => s.collections)
  const toast = useUIStore((s) => s.toast)
  const [name, setName] = useState(channel.name)
  const [creating, setCreating] = useState(false)
  const [destination, setDestination] = useState("")
  const [selected, setSelected] = useState("")
  const [pending, setPending] = useState("")
  const [error, setError] = useState("")
  const current = channel.collection_id || "general"
  const target = destination || current
  const moving = target !== current
  const linked = channel.project_names || []
  const available = projects.filter((p) => !linked.includes(p.name) && (p.collection_id || "general") === current)
  const normalized = name.trim().replace(/^#+/, "").trim()
  const path = `/channels/${channel.id}`
  const system = channel.type === "system"

  const run = async (action: string, change: () => Promise<void>) => {
    setPending(action)
    setError("")
    try {
      await change()
    } catch {
      setError(action === "move" && linked.length
        ? "Move incomplete. Some projects may have moved. Check the project links before retrying."
        : `Could not ${action}. Try again.`)
    } finally {
      setPending("")
    }
  }

  const reload = async () => {
    await useChannelStore.getState().loadChannels()
    const { activeChannelId, channels } = useChannelStore.getState()
    if (activeChannelId === channel.id) {
      const names = channels.find((ch) => ch.id === channel.id)?.project_names || []
      const store = useProjectStore.getState()
      if (!names.includes(store.currentProject || "")) store.selectProject(names[0] ?? null)
    }
  }

  const move = async () => {
    if (linked.length && !confirm(`Move ${channel.name} and ${linked.join(", ")} to ${collections.find((c) => c.id === target)?.name}? Other shared workstreams may lose links to these projects.`)) return
    try {
      if (!linked.length) {
        await PATCH(path, { collection_id: target })
      } else {
        for (const project of linked) await moveProject(project, target)
        // Only the last project stays linked when the server moves a shared workstream.
        for (const project of linked.slice(0, -1)) await POST(`${path}/projects`, { project_name: project })
      }
      setDestination("")
      setSelected("")
      toast("Workstream moved", "success")
    } finally {
      await refreshAssignments()
    }
  }

  return (
    <SettingsDialog title="Workstream settings" onClose={onClose} busy={!!pending}>
      {error && <p role="alert" className="px-4 py-2 text-xs text-red-400">{error}</p>}
      <fieldset disabled={!!pending} className="min-w-0 overflow-y-auto overscroll-contain p-4 space-y-5 text-sm">
        <form className="flex items-end gap-2" onSubmit={(e) => {
          e.preventDefault()
          if (!normalized || `#${normalized}` === channel.name) return
          void run("rename workstream", async () => {
            await PATCH(path, { name: `#${normalized}` })
            setName(`#${normalized}`)
            await reload()
            toast("Workstream renamed", "success")
          })
        }}>
          <label className="min-w-0 flex-1">Name
            <input className="input-cls mt-1" value={name} onChange={(e) => setName(e.target.value)} />
          </label>
          <Button variant="action" size="toolbar" disabled={!normalized || `#${normalized}` === channel.name}>Rename</Button>
        </form>

        {!system && <>
          <section className="space-y-2">
            <h3>Collection</h3>
            <CollectionPicker collections={collections} value={target} onChange={setDestination} onCreatingChange={setCreating} />
            {moving && !creating && <>
              <p className="text-xs text-gray-400">{linked.length
                ? "Linked projects move too. To move only this workstream, cancel and unlink its projects first."
                : "Move this workstream to link projects from the selected collection."}</p>
              <div className="flex gap-2">
                <Button variant="action" size="toolbar" disabled={!collections.some((c) => c.id === target)} onClick={() => run("move", move)}>
                  {pending === "move" ? "Moving…" : "Move workstream"}
                </Button>
                <Button variant="utility" size="toolbar" onClick={() => setDestination("")}>Cancel</Button>
              </div>
            </>}
          </section>
          <section className="space-y-2">
            <h3>Linked projects</h3>
            {!linked.length && <p className="text-xs text-gray-400">No projects linked.</p>}
            {linked.map((project) => (
              <div key={project} className="flex items-center justify-between gap-2 rounded bg-gray-700/50 pl-3">
                <span className="min-w-0 break-words">{project}</span>
                <Button size="toolbar" variant="utility" disabled={moving} aria-label={`Unlink ${project}`} onClick={() => run("unlink project", async () => {
                  await DEL(`${path}/projects/${encodeURIComponent(project)}`)
                  await reload()
                })}>Unlink</Button>
              </div>
            ))}
            {!moving && (available.length ? (
              <div className="flex items-center gap-2">
                <select className="input-cls min-w-0" aria-label="Project to link" value={selected} onChange={(e) => setSelected(e.target.value)}>
                  <option value="">Choose a project…</option>
                  {available.map((p) => <option key={p.name}>{p.name}</option>)}
                </select>
                <Button variant="action" size="toolbar" disabled={!available.some((p) => p.name === selected)} onClick={() => run("link project", async () => {
                  await POST(`${path}/projects`, { project_name: selected })
                  setSelected("")
                  await reload()
                })}>Link project</Button>
              </div>
            ) : <p className="text-xs text-gray-400">No more projects available. Only projects in this collection can be linked.</p>)}
          </section>
        </>}

        <div className="flex items-center justify-between gap-2 border-t border-gray-700 pt-3">
          <div>Auto-mode<p className="text-xs text-gray-400">Skip approvals for file edits and commands.</p></div>
          <Button size="toolbar" variant="toggle" aria-label="Auto-mode" aria-pressed={channel.auto_mode}
            onClick={() => run("change auto-mode", () => useChannelStore.getState().toggleAutoMode(channel.id))}>
            {channel.auto_mode ? "On" : "Off"}
          </Button>
        </div>
        <dl className="grid grid-cols-2 gap-1 text-xs text-gray-400">
          <dt>Type</dt><dd>{channel.type}</dd>
          <dt>Created</dt><dd>{new Date(channel.created_at).toLocaleDateString()}</dd>
          <dt>Tokens spent</dt><dd>{channel.token_spent.toLocaleString()}</dd>
          {channel.token_budget != null && <><dt>Token budget</dt><dd>{channel.token_budget.toLocaleString()}</dd></>}
        </dl>
        {!system && <div className="flex gap-2 border-t border-gray-700 pt-3">
          <Button size="toolbar" variant="utility" onClick={() => {
            if (confirm(`Archive ${channel.name}? Its messages will be kept.`)) void run("archive workstream", async () => {
              await useChannelStore.getState().archiveChannel(channel.id)
              onClose()
            })
          }}>Archive</Button>
          <Button size="toolbar" variant="destructive" onClick={() => {
            if (confirm(`Permanently delete ${channel.name} and all its messages?`)) void run("delete workstream", async () => {
              await useChannelStore.getState().deleteChannel(channel.id)
              onClose()
            })
          }}>Delete workstream</Button>
        </div>}
      </fieldset>
    </SettingsDialog>
  )
}
