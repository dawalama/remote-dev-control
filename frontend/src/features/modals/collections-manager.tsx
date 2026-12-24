import { useState } from "react"
import { ChevronDown, ChevronRight } from "lucide-react"
import { SettingsDialog } from "@/components/settings-dialog"
import { Button } from "@/components/ui/button"
import { GET, POST, PATCH, DELETE as DEL } from "@/lib/api"
import { moveImpact, moveProject, refreshAssignments } from "@/lib/project-assignment"
import { useProjectStore } from "@/stores/project-store"
import { useUIStore } from "@/stores/ui-store"
import { useMountEffect } from "@/hooks/use-mount-effect"
import type { Collection, Project } from "@/types"

type Agent = { id: string; label: string; ready: boolean }

export function CollectionsManagerModal({ onClose, startNew = false }: { onClose: () => void; startNew?: boolean }) {
  const toast = useUIStore((s) => s.toast)
  const [collections, setCollections] = useState<Collection[]>([])
  const [projects, setProjects] = useState<Project[]>([])
  const [agents, setAgents] = useState<Agent[]>([])
  const [expanded, setExpanded] = useState<string | null>(null)
  const [draft, setDraft] = useState<Collection | null>(startNew ? { id: "", name: "" } : null)
  const [loading, setLoading] = useState(true)
  const [failed, setFailed] = useState(false)
  const [busy, setBusy] = useState(false)

  const load = async () => {
    setFailed(false)
    try {
      const [colls, projs, agentData] = await Promise.all([
        GET<Collection[]>("/collections?include_archived=true"),
        GET<Project[]>("/projects"),
        GET<{ providers: Agent[] }>("/settings/agent-providers").catch(() => null),
      ])
      setCollections(colls)
      setProjects(projs)
      setAgents(agentData?.providers || [])
    } catch {
      setFailed(true)
    } finally {
      setLoading(false)
    }
  }

  useMountEffect(() => { void load() })

  const update = async (action: () => Promise<unknown>, message: string, assignments = false) => {
    setBusy(true)
    try {
      await action()
      setDraft(null)
      await Promise.all([load(), assignments ? refreshAssignments() : useProjectStore.getState().loadCollections()])
      toast(message, "success")
    } catch {
      toast("Could not save collection changes. Try again.", "error")
    } finally {
      setBusy(false)
    }
  }

  const save = () => {
    if (!draft?.name.trim()) return
    const fields = {
      name: draft.name.trim(), description: draft.description?.trim() || "",
      role: draft.role || "unsorted", default_agent_id: draft.default_agent_id || "",
    }
    if (draft.id) {
      const original = collections.find((c) => c.id === draft.id)
      const agentChanged = (original?.default_agent_id || "") !== fields.default_agent_id
      void update(() => PATCH(`/collections/${draft.id}`, {
        ...fields, default_agent_id: agentChanged ? fields.default_agent_id : undefined,
      }), "Collection updated")
    } else {
      void update(() => POST("/collections", { ...fields, default_agent_id: fields.default_agent_id || null }), "Collection created")
    }
  }

  const remove = (c: Collection) => {
    if (confirm(`Delete “${c.name}” and move its projects to Unclassified? Shared workstreams may lose project links.`)) {
      void update(() => DEL(`/collections/${c.id}`), "Collection deleted", true)
    }
  }

  const active = collections.filter((c) => !c.archived_at)
  const archived = collections.filter((c) => c.archived_at)
  return (
    <SettingsDialog title="Collections" onClose={onClose} busy={busy}>
      <fieldset disabled={busy} className="min-w-0 overflow-y-auto overscroll-contain p-4 space-y-3 text-sm">
        {draft ? (
          <form className="space-y-3" onSubmit={(e) => { e.preventDefault(); save() }}>
            <h3 className="font-semibold">{draft.id ? "Edit collection" : "New collection"}</h3>
            <label className="block">Name
              <input className="input-cls mt-1" autoFocus required disabled={draft.id === "general"} value={draft.name}
                onChange={(e) => setDraft({ ...draft, name: e.target.value })} />
            </label>
            <label className="block">Description (optional)
              <input className="input-cls mt-1" value={draft.description || ""}
                onChange={(e) => setDraft({ ...draft, description: e.target.value })} />
            </label>
            <label className="block">Role
              <select className="input-cls mt-1" disabled={draft.id === "general"} value={draft.role || "unsorted"}
                onChange={(e) => setDraft({ ...draft, role: e.target.value as Collection["role"] })}>
                <option value="unsorted">Unsorted</option>
                <option value="client">Client</option>
                <option value="own">Own</option>
                <option value="personal">Personal</option>
              </select>
            </label>
            <label className="block">Default agent
              <select className="input-cls mt-1" value={draft.default_agent_id || ""}
                onChange={(e) => setDraft({ ...draft, default_agent_id: e.target.value })}>
                <option value="">Machine default</option>
                {draft.default_agent_id && !agents.some((a) => a.id === draft.default_agent_id) &&
                  <option value={draft.default_agent_id}>{draft.default_agent_id} (unavailable)</option>}
                {agents.map((a) => <option key={a.id} value={a.id}>{a.label}{a.ready ? "" : " (not ready)"}</option>)}
              </select>
            </label>
            <div className="flex justify-end gap-2">
              <Button type="button" variant="utility" size="toolbar" onClick={() => setDraft(null)}>Cancel</Button>
              <Button variant="action" size="toolbar" disabled={!draft.name.trim()}>{busy ? "Saving…" : draft.id ? "Save changes" : "Create collection"}</Button>
            </div>
          </form>
        ) : loading ? <p>Loading collections…</p> : failed ? (
          <div role="alert">Could not load collections. <Button variant="utility" size="toolbar" onClick={load}>Retry</Button></div>
        ) : (
          <>
            <div className="flex flex-wrap items-center justify-between gap-2">
              <p className="text-xs text-gray-400">Expand a collection to manage projects and defaults.</p>
              <Button size="toolbar" variant="action" onClick={() => setDraft({ id: "", name: "" })}>New collection</Button>
            </div>
            {active.map((c) => {
              const open = expanded === c.id
              const members = projects.filter((p) => (p.collection_id || "general") === c.id)
              const targets = active.filter((other) => other.id !== c.id)
              return (
                <div key={c.id} className="rounded-lg border border-gray-700">
                  <button className="w-full flex items-center gap-2 p-3 text-left hover:bg-gray-700/30" aria-expanded={open}
                    onClick={() => setExpanded(open ? null : c.id)}>
                    {open ? <ChevronDown size={16} /> : <ChevronRight size={16} />}
                    <span className="flex-1 min-w-0 break-words font-medium">{c.name}</span>
                    <span className="text-xs text-gray-400">{members.length} {members.length === 1 ? "project" : "projects"}</span>
                  </button>
                  {open && (
                    <div className="border-t border-gray-700 p-3 space-y-3">
                      {c.description && <p className="break-words">{c.description}</p>}
                      <p className="text-xs text-gray-400 capitalize">{c.role || "unsorted"} · {agents.find((a) => a.id === c.default_agent_id)?.label || c.default_agent_id || "Machine default"}</p>
                      <div className="flex flex-wrap gap-1">
                        <Button variant="utility" size="toolbar" onClick={() => setDraft(c)}>Edit</Button>
                        {c.id !== "general" && <>
                          <Button variant="utility" size="toolbar" onClick={() => {
                            if (confirm(`Archive “${c.name}”? Its projects and workstreams will be hidden until you restore it here.`)) {
                              void update(() => POST(`/collections/${c.id}/archive`, {}), "Collection archived")
                            }
                          }}>Archive</Button>
                          <Button variant="utility" size="toolbar" className="text-red-400" onClick={() => remove(c)}>Delete</Button>
                        </>}
                      </div>
                      {!members.length && <p className="text-xs text-gray-400">No projects in this collection.</p>}
                      {members.map((p) => (
                        <label key={p.name} className="grid sm:grid-cols-2 gap-2 items-center text-xs">
                          <span className="break-words">{p.name}</span>
                          <select className="input-cls min-w-0" value="" disabled={!targets.length} aria-label={`Move ${p.name} to collection`}
                            onChange={(e) => {
                              const target = targets.find((t) => t.id === e.target.value)
                              if (target && confirm(`Move “${p.name}” to “${target.name}”?\n\n${moveImpact}`)) {
                                void update(() => moveProject(p.name, target.id), `Moved ${p.name} to ${target.name}`, true)
                              }
                            }}>
                            <option value="">{targets.length ? "Move to…" : "Create another collection to move"}</option>
                            {targets.map((t) => <option key={t.id} value={t.id}>{t.name}</option>)}
                          </select>
                        </label>
                      ))}
                    </div>
                  )}
                </div>
              )
            })}
            {!!archived.length && <h3 className="font-semibold">Archived</h3>}
            {archived.map((c) => (
              <div key={c.id} className="flex flex-wrap items-center gap-1">
                <span className="flex-1 break-words min-w-0">{c.name}</span>
                <Button variant="utility" size="toolbar" onClick={() => update(() => POST(`/collections/${c.id}/unarchive`, {}), "Collection restored")}>Restore</Button>
                <Button variant="utility" size="toolbar" className="text-red-400" onClick={() => remove(c)}>Delete</Button>
              </div>
            ))}
          </>
        )}
      </fieldset>
    </SettingsDialog>
  )
}
