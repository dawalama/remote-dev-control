import { useRef, useState } from "react"
import { useMountEffect } from "@/hooks/use-mount-effect"
import { Button } from "@/components/ui/button"
import { SettingsDialog } from "@/components/settings-dialog"
import { moveImpact, moveProject, refreshAssignments } from "@/lib/project-assignment"
import { GET, POST, PATCH, PUT } from "@/lib/api"
import { useProjectStore } from "@/stores/project-store"
import { useChannelStore } from "@/stores/channel-store"
import { useUIStore } from "@/stores/ui-store"
import { useProcessStore } from "@/stores/process-store"
import { useTerminalPresetsStore } from "@/stores/terminal-presets-store"
import { CollectionPicker } from "@/components/collection-picker"
import { CollectionsManagerModal } from "./collections-manager"
import type { Collection, ProjectKind, ProjectProfile } from "@/types"

interface ProjectDetail {
  name: string
  path: string
  description?: string
  kind?: ProjectKind
  collection_id?: string
  config?: ProjectConfig
}

const PROJECT_KIND_OPTIONS: Array<{ id: ProjectKind; label: string; hint: string }> = [
  { id: "code", label: "💻 Code", hint: "Software repo — coding recipes & git worktrees" },
  { id: "writing", label: "✍️ Writing", hint: "Articles & docs — Draft, Edit, Research, Repurpose" },
  { id: "video", label: "🎬 Video", hint: "Video production — Script, Produce, Review (direct workspace)" },
  { id: "general", label: "📁 General", hint: "Non-coding workspace — Task, Plan, Research" },
]

interface ProjectConfig {
  terminal_command?: string
  [key: string]: unknown
}

interface ProcessDef {
  name: string
  command: string
  port?: number | null
  cwd?: string | null
  description?: string | null
  discovered_by?: string
  kind?: string
}

type Section = "general" | "profile" | "terminal" | "processes" | "danger"

export function ProjectSettingsModal(props: React.ComponentProps<typeof ProjectSettings>) {
  const [attempt, setAttempt] = useState(0)
  return <ProjectSettings key={`${props.projectName}-${attempt}`} {...props} retry={() => setAttempt(attempt + 1)} />
}

function ProjectSettings({
  retry,
  projectName,
  onClose,
  fullPage = false,
  initialSection,
}: {
  retry?: () => void
  projectName: string
  onClose: () => void
  fullPage?: boolean
  initialSection?: Section
}) {
  const toast = useUIStore((s) => s.toast)
  const deleteProject = useProjectStore((s) => s.deleteProject)
  const collections = useProjectStore((s) => s.collections)

  const [section, setSection] = useState<Section>(initialSection || "general")
  const contentRef = useRef<HTMLDivElement>(null)
  const [project, setProject] = useState<ProjectDetail | null>(null)
  const [processes, setProcesses] = useState<ProcessDef[] | null>(null)
  const [loading, setLoading] = useState(true)
  const [currentName, setCurrentName] = useState(projectName)

  useMountEffect(() => {
    let cancelled = false
    Promise.all([
      GET<ProjectDetail>(`/projects/${encodeURIComponent(projectName)}`),
      GET<ProcessDef[]>(`/projects/${encodeURIComponent(projectName)}/actions`).catch(() => null),
    ]).then(([proj, procs]) => {
      if (cancelled) return
      setProject(proj)
      setProcesses(procs)
    }).catch(() => {
      if (!cancelled) toast("Failed to load project", "error")
    }).finally(() => {
      if (!cancelled) setLoading(false)
    })
    return () => { cancelled = true }
  })

  const sections: { id: Section; label: string }[] = [
    { id: "general", label: "General" },
    { id: "profile", label: "Profile" },
    { id: "terminal", label: "Terminal" },
    { id: "processes", label: "Actions" },
    { id: "danger", label: "Danger" },
  ]

  const content = (
    <>
      {fullPage && (
        <div className="flex items-center gap-3 px-4 py-2 border-b border-gray-700 shrink-0">
          <Button variant="utility" size="toolbar" onClick={onClose}>← Back</Button>
          <h2 className="text-sm font-semibold truncate">Project settings · {currentName}</h2>
        </div>
      )}

      {/* Section tabs */}
      <div className="flex flex-wrap border-b border-gray-700 shrink-0 px-1 sm:px-2">
        {sections.map((s) => (
          <button
            key={s.id}
            aria-pressed={section === s.id}
            className={`flex-1 sm:flex-none px-1 sm:px-3 py-3 text-xs transition-colors whitespace-nowrap ${
              section === s.id
                ? "text-white border-b-2 border-blue-500"
                : s.id === "danger"
                  ? "text-red-400 hover:text-red-300"
                  : "text-gray-400 hover:text-gray-200"
            }`}
            onClick={() => {
              setSection(s.id)
              contentRef.current?.scrollTo(0, 0)
            }}
          >
            {s.label}
          </button>
        ))}
      </div>

      {/* Content */}
      <div ref={contentRef} className="flex-1 min-h-0 overflow-auto p-4 max-w-2xl w-full mx-auto">
        {loading ? (
          <p className="text-xs text-gray-500 animate-pulse">Loading...</p>
        ) : !project ? (
          <p className="text-xs text-red-400">Failed to load project. <Button variant="utility" size="toolbar" onClick={retry}>Retry</Button></p>
        ) : (
          <>
            <div hidden={section !== "general"}>
              <GeneralSection
                project={project}
                collections={collections}
                currentName={currentName}
                toast={toast}
                onUpdate={(p) => { setProject(p); setCurrentName(p.name) }}
              />
            </div>
            <div hidden={section !== "profile"}>
              <ProfileSection
                project={project}
                currentName={currentName}
                toast={toast}
                onUpdate={(cfg) => setProject((p) => p ? { ...p, config: cfg } : p)}
              />
            </div>
            <div hidden={section !== "terminal"}>
              <TerminalSection
                project={project}
                currentName={currentName}
                toast={toast}
                onUpdate={(cfg) => setProject((p) => p ? { ...p, config: cfg } : p)}
              />
            </div>
            <div hidden={section !== "processes"}>
              {processes === null ? (
                <div role="alert" className="text-sm">Could not load actions.
                  <Button variant="utility" size="toolbar" onClick={() => {
                    void GET<ProcessDef[]>(`/projects/${encodeURIComponent(currentName)}/actions`)
                      .then(setProcesses).catch(() => toast("Could not load actions", "error"))
                  }}>Retry</Button>
                </div>
              ) : (
                <ProcessesSection
                  processes={processes}
                  currentName={currentName}
                  toast={toast}
                  onUpdate={setProcesses}
                />
              )}
            </div>
            {section === "danger" && (
              <DangerSection
                currentName={currentName}
                deleteProject={deleteProject}
                toast={toast}
                onClose={onClose}
              />
            )}
          </>
        )}
      </div>
    </>
  )

  if (fullPage) {
    return (
      <div className="fixed inset-0 h-app z-50 bg-gray-900 flex flex-col">
        {content}
      </div>
    )
  }

  return (
    <SettingsDialog title={`Project settings · ${currentName}`} onClose={onClose}>{content}</SettingsDialog>
  )
}

// ─── General ──────────────────────────────────────────────────────────

function GeneralSection({
  project,
  collections,
  currentName,
  toast,
  onUpdate,
}: {
  project: ProjectDetail
  collections: Collection[]
  currentName: string
  toast: (msg: string, type?: "info" | "success" | "error" | "warning") => void
  onUpdate: (p: ProjectDetail) => void
}) {
  const [name, setName] = useState(project.name)
  const [description, setDescription] = useState(project.description || "")
  const [path, setPath] = useState(project.path)
  const [kind, setKind] = useState<ProjectKind>(project.kind || "code")
  const storedCollection = useProjectStore((s) => s.projects.find((p) => p.name === currentName)?.collection_id)
  const savedCollection = storedCollection || project.collection_id || "general"
  const [draftCollection, setDraftCollection] = useState("")
  const [creating, setCreating] = useState(false)
  const collectionId = draftCollection || savedCollection
  const moving = collectionId !== savedCollection
  const [saving, setSaving] = useState(false)
  const [showCollectionsModal, setShowCollectionsModal] = useState(false)

  const [uploadTitle, setUploadTitle] = useState("")
  const [uploadText, setUploadText] = useState("")
  const [uploading, setUploading] = useState(false)

  const [ruleSlug, setRuleSlug] = useState("")
  const [ruleTitle, setRuleTitle] = useState("")
  const [ruleBody, setRuleBody] = useState("")
  const [proposing, setProposing] = useState(false)
  const [proposal, setProposal] = useState({ collection: "", path: "" })
  const proposedRelpath = proposal.collection === savedCollection ? proposal.path : ""
  const setProposedRelpath = (path: string) => setProposal({ collection: savedCollection, path })

  const handleUpload = async () => {
    if (!uploadTitle.trim() || !uploadText.trim()) return
    setUploading(true)
    try {
      await POST(`/collections/${collectionId}/knowledge/notes`, {
        title: uploadTitle.trim(),
        text: uploadText.trim(),
        project: currentName,
      })
      toast("Knowledge note uploaded", "success")
      setUploadTitle("")
      setUploadText("")
    } catch {
      toast("Failed to upload note", "error")
    }
    setUploading(false)
  }

  const handleProposeRule = async () => {
    if (!ruleSlug.trim() || !ruleTitle.trim() || !ruleBody.trim()) return
    setProposing(true)
    try {
      const res = await POST<{ relpath: string }>(`/collections/${collectionId}/knowledge/rules`, {
        slug: ruleSlug.trim(),
        title: ruleTitle.trim(),
        body: ruleBody.trim(),
        project: currentName,
      })
      toast("Rule proposed", "success")
      setProposedRelpath(res.relpath)
    } catch {
      toast("Failed to propose rule", "error")
    }
    setProposing(false)
  }

  const handleConfirmRule = async () => {
    if (!proposedRelpath) return
    try {
      await POST(`/collections/${collectionId}/knowledge/rules/confirm`, {
        relpath: proposedRelpath,
        confirmed_by: "operator",
      })
      toast("Rule confirmed", "success")
      setProposedRelpath("")
      setRuleSlug("")
      setRuleTitle("")
      setRuleBody("")
    } catch {
      toast("Failed to confirm rule", "error")
    }
  }

  const save = async () => {
    if (!name.trim()) { toast("Name is required", "error"); return }
    if (!path.trim()) { toast("Path is required", "error"); return }
    if (moving && !confirm(`Move “${currentName}” to “${collections.find((c) => c.id === collectionId)?.name}”?\n\n${moveImpact}`)) return
    setSaving(true)
    let moved = false
    let renamed = false
    try {
      if (moving) {
        await moveProject(currentName, collectionId)
        moved = true
        onUpdate({ ...project, collection_id: collectionId })
      }
      const result = await PATCH<ProjectDetail>(
        `/projects/${encodeURIComponent(currentName)}`,
        { name: name.trim(), description, path: path.trim(), kind }
      )
      onUpdate({ ...project, ...result, collection_id: collectionId })
      renamed = result.name !== currentName
      setName(result.name)
      setPath(result.path)
      if (result.name !== currentName && useProjectStore.getState().currentProject === currentName) {
        useProjectStore.getState().selectProject(result.name)
      }
      toast("General settings saved", "success")
    } catch {
      toast(moved ? "Project moved, but other settings could not be saved." : "Could not save project settings.", "error")
    } finally {
      if (moved || renamed) await refreshAssignments()
      else await useProjectStore.getState().loadProjects().catch(() => toast("Could not refresh projects", "error"))
      if (moved) setDraftCollection("")
    }
    setSaving(false)
  }

  return (
    <div className="space-y-3">
      <fieldset disabled={saving} className="min-w-0 space-y-3">
        <div>
          <Label>Name</Label>
          <input aria-label="Project name" className="input-cls" value={name} onChange={(e) => setName(e.target.value)} />
        </div>
        <div>
          <Label>Description</Label>
          <textarea
            className="input-cls resize-none"
            rows={3}
            aria-label="Description" value={description}
            onChange={(e) => setDescription(e.target.value)}
            placeholder="What does this project do?"
          />
        </div>
        <div>
          <Label>Path</Label>
          <input aria-label="Project path" className="input-cls font-mono text-xs" value={path} onChange={(e) => setPath(e.target.value)} />
        </div>
        <div>
          <Label>Project Kind</Label>
          <div className="grid grid-cols-2 sm:grid-cols-4 gap-1.5">
            {PROJECT_KIND_OPTIONS.map((opt) => (
              <button
                key={opt.id}
                aria-pressed={kind === opt.id}
                type="button"
                onClick={() => setKind(opt.id)}
                title={opt.hint}
                className={`rounded border px-2 py-1.5 text-xs font-medium transition-colors ${
                  kind === opt.id
                    ? "border-blue-500 bg-blue-600/20 text-blue-200"
                    : "border-gray-700 bg-gray-900 text-gray-400 hover:border-gray-600 hover:text-gray-200"
                }`}
              >
                {opt.label}
              </button>
            ))}
          </div>
          <p className="mt-1 text-[10px] text-gray-500">
            {PROJECT_KIND_OPTIONS.find((o) => o.id === kind)?.hint} · Saved to <code>~/.rdc/projects/{name || currentName}.yaml</code>
          </p>
        </div>
        <div>
          <div className="flex items-center justify-between mb-1">
            <Label>Collection</Label>
            <button
              type="button"
              onClick={() => setShowCollectionsModal(true)}
              className="text-[11px] text-blue-400 hover:text-blue-300"
            >
              Manage collections
            </button>
          </div>
          <CollectionPicker
            value={collectionId}
            onChange={setDraftCollection}
            onCreatingChange={setCreating}
            collections={collections}
          />
        </div>
        {showCollectionsModal && (
          <CollectionsManagerModal onClose={() => setShowCollectionsModal(false)} />
        )}
        {moving && <p className="text-xs text-gray-400">{moveImpact}</p>}
        <div className="flex justify-end">
          <Button variant="action" size="toolbar" onClick={save}
            disabled={saving || creating || (moving && !collections.some((c) => c.id === collectionId))}>
            {saving ? "Saving…" : moving ? "Move and save" : "Save changes"}
          </Button>
        </div>
      </fieldset>
      <div hidden={moving || saving} className="pt-3 border-t border-gray-700/60 space-y-3">
        <h4 className="text-xs font-semibold text-gray-300">Collection knowledge · {collections.find((c) => c.id === savedCollection)?.name || savedCollection}</h4>

        {/* Upload note / doc */}
        <div className="p-2.5 rounded bg-gray-800/60 border border-gray-700/50 space-y-2">
          <span className="text-[11px] font-medium text-gray-300">Upload Knowledge Note</span>
          <div className="grid grid-cols-1 gap-2">
            <input
              className="input-cls text-xs"
              placeholder="Title (e.g. Billing spec)"
              value={uploadTitle}
              onChange={(e) => setUploadTitle(e.target.value)}
            />
            <textarea
              className="input-cls resize-none text-xs"
              rows={2}
              placeholder="Paste markdown content or text..."
              value={uploadText}
              onChange={(e) => setUploadText(e.target.value)}
            />
          </div>
          <div className="flex justify-end">
            <button
              type="button"
              className="px-2.5 py-1 text-xs rounded bg-gray-700 hover:bg-gray-600 text-gray-200 disabled:opacity-50"
              disabled={uploading || !uploadTitle.trim() || !uploadText.trim()}
              onClick={handleUpload}
            >
              {uploading ? "Uploading..." : "Upload Note"}
            </button>
          </div>
        </div>

        {/* Add Proposed Rule */}
        <div className="p-2.5 rounded bg-gray-800/60 border border-gray-700/50 space-y-2">
          <span className="text-[11px] font-medium text-gray-300">Propose Rule</span>
          <div className="grid grid-cols-2 gap-2">
            <input
              className="input-cls text-xs"
              placeholder="Slug (e.g. 00-friday-rule)"
              value={ruleSlug}
              onChange={(e) => setRuleSlug(e.target.value)}
            />
            <input
              className="input-cls text-xs"
              placeholder="Rule title"
              value={ruleTitle}
              onChange={(e) => setRuleTitle(e.target.value)}
            />
          </div>
          <textarea
            className="input-cls resize-none text-xs"
            rows={2}
            placeholder="Rule instruction body..."
            value={ruleBody}
            onChange={(e) => setRuleBody(e.target.value)}
          />
          <div className="flex items-center justify-between">
            {proposedRelpath ? (
              <div className="flex items-center gap-2">
                <span className="text-[11px] text-yellow-400">Proposed: {proposedRelpath}</span>
                <button
                  type="button"
                  className="px-2 py-0.5 text-[11px] rounded bg-green-700 hover:bg-green-600 text-white"
                  onClick={handleConfirmRule}
                >
                  Confirm Rule
                </button>
              </div>
            ) : <div />}
            <button
              type="button"
              className="px-2.5 py-1 text-xs rounded bg-gray-700 hover:bg-gray-600 text-gray-200 disabled:opacity-50"
              disabled={proposing || !ruleSlug.trim() || !ruleTitle.trim() || !ruleBody.trim()}
              onClick={handleProposeRule}
            >
              {proposing ? "Proposing..." : "Propose Rule"}
            </button>
          </div>
        </div>
      </div>
    </div>
  )
}

// ─── Terminal ─────────────────────────────────────────────────────────

function TerminalSection({
  project,
  currentName,
  toast,
  onUpdate,
}: {
  project: ProjectDetail
  currentName: string
  toast: (msg: string, type?: "info" | "success" | "error" | "warning") => void
  onUpdate: (cfg: ProjectConfig) => void
}) {
  const presets = useTerminalPresetsStore((s) => s.presets)
  const loadPresets = useTerminalPresetsStore((s) => s.load)

  useMountEffect(() => {
    loadPresets()
  })

  const current = project.config?.terminal_command ?? "cursor-agent"
  const isCustom = !presets.some((p) => p.command === current)
  const [presetChoice, setSelectedPreset] = useState<string | null>(null)
  const selectedPreset = presetChoice ?? (isCustom ? "__custom__" : current)
  const [customCommand, setCustomCommand] = useState(isCustom ? current : "")
  const [saving, setSaving] = useState(false)

  const resolvedCommand = selectedPreset === "__custom__" ? customCommand.trim() : selectedPreset

  const save = async () => {
    const cmd = resolvedCommand
    setSaving(true)
    try {
      await PATCH(`/projects/${encodeURIComponent(currentName)}/config`, {
        terminal_command: cmd,
      })
      onUpdate({ ...project.config, terminal_command: cmd })
      toast("Terminal settings saved", "success")
    } catch {
      toast("Failed to save", "error")
    }
    setSaving(false)
  }

  return (
    <div className="space-y-3">
      <div>
        <Label>Default Agent</Label>
        <select
          className="input-cls"
          aria-label="Default agent" value={selectedPreset}
          onChange={(e) => {
            setSelectedPreset(e.target.value)
            if (e.target.value !== "__custom__") setCustomCommand("")
          }}
        >
          {presets.map((p) => (
            <option key={p.id} value={p.command}>
              {p.label} {p.command ? `(${p.command})` : "(login shell)"}
            </option>
          ))}
          <option value="__custom__">Custom...</option>
        </select>
        <p className="text-[10px] text-gray-500 mt-1">
          The default agent launched via the "+" button in the terminal tab bar.
        </p>
        <p className="text-[10px] text-gray-500 mt-1">
          The starter list in the "+" menu is configured in System Settings → Terminal.
        </p>
      </div>
      {selectedPreset === "__custom__" && (
        <div>
          <Label>Custom Command</Label>
          <input
            className="input-cls font-mono text-xs"
            value={customCommand}
            onChange={(e) => setCustomCommand(e.target.value)}
            placeholder="/path/to/agent"
          />
        </div>
      )}

      <div className="flex justify-end">
        <Button variant="action" size="toolbar" onClick={save} disabled={saving || (selectedPreset === "__custom__" && !resolvedCommand)}>
          {saving ? "Saving…" : "Save changes"}
        </Button>
      </div>
    </div>
  )
}

// ─── Processes ────────────────────────────────────────────────────────

function ProcessesSection({
  processes,
  currentName,
  toast,
  onUpdate,
}: {
  processes: ProcessDef[]
  currentName: string
  toast: (msg: string, type?: "info" | "success" | "error" | "warning") => void
  onUpdate: (procs: ProcessDef[]) => void
}) {
  const [local, setLocal] = useState<ProcessDef[]>(processes)
  const [saving, setSaving] = useState(false)
  const [rediscovering, setRediscovering] = useState(false)

  const updateField = (idx: number, field: keyof ProcessDef, value: unknown) => {
    setLocal((prev) => prev.map((p, i) => i === idx ? { ...p, [field]: value } : p))
  }

  const addProcess = () => {
    setLocal((prev) => [...prev, { name: "", command: "", port: null, cwd: null, description: null, discovered_by: "manual", kind: "command" }])
  }

  const removeProcess = (idx: number) => {
    setLocal((prev) => prev.filter((_, i) => i !== idx))
  }

  const save = async () => {
    const valid = local.filter((p) => p.name && p.command)
    if (valid.length !== local.length) {
      toast("Each action needs a name and command", "error")
      return
    }
    setSaving(true)
    try {
      await PUT(`/projects/${encodeURIComponent(currentName)}/actions`, local)
      const updated = await GET<ProcessDef[]>(`/projects/${encodeURIComponent(currentName)}/actions`).catch(() => local)
      setLocal(updated)
      onUpdate(updated)
      void useProcessStore.getState().loadProcesses()
      toast("Actions saved", "success")
    } catch {
      toast("Failed to save", "error")
    }
    setSaving(false)
  }

  const rediscover = async () => {
    setRediscovering(true)
    try {
      await POST(`/projects/${encodeURIComponent(currentName)}/detect-actions?force_rediscover=true`)
      const updated = await GET<ProcessDef[]>(`/projects/${encodeURIComponent(currentName)}/actions`).catch(() => [])
      setLocal(updated)
      onUpdate(updated)
      toast("Actions re-discovered", "success")
    } catch {
      toast("Discovery failed", "error")
    }
    setRediscovering(false)
  }

  return (
    <div className="space-y-3">
      <div className="flex gap-1">
        <button
          className="px-2 py-1 text-xs rounded bg-yellow-600 hover:bg-yellow-700 text-white disabled:opacity-50"
          onClick={rediscover}
          disabled={rediscovering}
        >
          {rediscovering ? "Scanning..." : "Re-discover"}
        </button>
        <button
          className="px-2 py-1 text-xs rounded bg-green-600 hover:bg-green-700 text-white"
          onClick={addProcess}
        >
          + Add Action
        </button>
      </div>

      {local.length === 0 ? (
        <p className="text-xs text-gray-500 text-center py-4">
          No actions configured. Click "Add Action" or "Re-discover" to get started.
        </p>
      ) : (
        <div className="space-y-2">
          {local.map((p, i) => (
            <div key={i} className="bg-gray-700 rounded p-2 space-y-1.5">
              <div className="flex items-center gap-1">
                <input
                  className="flex-1 bg-gray-900 border border-gray-600 rounded px-2 py-1 text-xs text-gray-200 outline-none"
                  value={p.name}
                  onChange={(e) => updateField(i, "name", e.target.value)}
                  placeholder="Name"
                />
                <input
                  type="number"
                  className="w-16 bg-gray-900 border border-gray-600 rounded px-2 py-1 text-xs text-gray-200 outline-none"
                  value={p.port ?? ""}
                  onChange={(e) => updateField(i, "port", e.target.value ? parseInt(e.target.value) : null)}
                  placeholder="Port"
                />
                <div className="flex rounded overflow-hidden border border-gray-600 flex-shrink-0">
                  <button
                    className={`px-1.5 py-0.5 text-[10px] font-medium ${
                      (p.kind || "service") === "service" ? "bg-blue-600 text-white" : "bg-gray-800 text-gray-400"
                    }`}
                    onClick={() => updateField(i, "kind", "service")}
                  >
                    Svc
                  </button>
                  <button
                    className={`px-1.5 py-0.5 text-[10px] font-medium ${
                      p.kind === "command" ? "bg-blue-600 text-white" : "bg-gray-800 text-gray-400"
                    }`}
                    onClick={() => updateField(i, "kind", "command")}
                  >
                    Cmd
                  </button>
                </div>
                <span className={`text-[10px] px-1.5 py-0.5 rounded ${
                  p.discovered_by === "manual" ? "bg-blue-900 text-blue-300" : "bg-gray-600 text-gray-400"
                }`}>
                  {p.discovered_by || "auto"}
                </span>
                <button
                  className="text-red-400 hover:text-red-300 text-sm px-1"
                  onClick={() => removeProcess(i)}
                  title="Delete"
                >
                  &times;
                </button>
              </div>
              <input
                className="w-full bg-gray-900 border border-gray-600 rounded px-2 py-1 text-xs text-gray-200 outline-none font-mono"
                value={p.command}
                onChange={(e) => updateField(i, "command", e.target.value)}
                placeholder="Command (e.g. npm run dev)"
              />
              <div className="flex gap-1">
                <input
                  className="flex-1 bg-gray-900 border border-gray-600 rounded px-2 py-1 text-xs text-gray-200 outline-none font-mono"
                  value={p.cwd || ""}
                  onChange={(e) => updateField(i, "cwd", e.target.value || null)}
                  placeholder="Working dir (optional)"
                />
                <input
                  className="flex-1 bg-gray-900 border border-gray-600 rounded px-2 py-1 text-xs text-gray-200 outline-none"
                  value={p.description || ""}
                  onChange={(e) => updateField(i, "description", e.target.value || null)}
                  placeholder="Description (optional)"
                />
              </div>
            </div>
          ))}
        </div>
      )}

      <div className="flex justify-end">
        <Button variant="action" size="toolbar" onClick={save} disabled={saving}>
          {saving ? "Saving…" : "Save changes"}
        </Button>
      </div>
    </div>
  )
}

// ─── Profile ──────────────────────────────────────────────────────────

function ProfileSection({
  project,
  currentName,
  toast,
  onUpdate,
}: {
  project: ProjectDetail
  currentName: string
  toast: (msg: string, type?: "info" | "success" | "error" | "warning") => void
  onUpdate: (cfg: ProjectConfig) => void
}) {
  const loadProjects = useProjectStore((s) => s.loadProjects)
  const existing: ProjectProfile = (project.config as Record<string, unknown>)?.profile as ProjectProfile || {}
  const [purpose, setPurpose] = useState(existing.purpose || "")
  const [stack, setStack] = useState<string[]>(existing.stack || [])
  const [stackInput, setStackInput] = useState("")
  const [conventions, setConventions] = useState(existing.conventions || "")
  const [testCommand, setTestCommand] = useState(existing.test_command || "")
  const [sourceDir, setSourceDir] = useState(existing.source_dir || "")
  const [testDir, setTestDir] = useState(existing.test_dir || "")
  const [saving, setSaving] = useState(false)
  const [detecting, setDetecting] = useState(false)

  const addStack = () => {
    const tag = stackInput.trim().toLowerCase()
    if (tag && !stack.includes(tag)) {
      setStack((prev) => [...prev, tag])
    }
    setStackInput("")
  }

  const removeStack = (tag: string) => {
    setStack((prev) => prev.filter((s) => s !== tag))
  }

  const detect = async () => {
    setDetecting(true)
    try {
      const result = await POST<{ stack: string[]; test_command: string | null; source_dir: string | null; test_dir: string | null }>(
        `/projects/${encodeURIComponent(currentName)}/detect-stack`
      )
      if (result) {
        if (result.stack?.length) setStack(result.stack)
        if (result.test_command) setTestCommand(result.test_command)
        if (result.source_dir) setSourceDir(result.source_dir)
        if (result.test_dir) setTestDir(result.test_dir)
        toast("Stack detected", "success")
      }
    } catch {
      toast("Detection failed", "error")
    }
    setDetecting(false)
  }

  const save = async () => {
    setSaving(true)
    try {
      const profile: ProjectProfile = {
        purpose: purpose.trim() || undefined,
        stack: stack.length ? stack : undefined,
        conventions: conventions.trim() || undefined,
        test_command: testCommand.trim() || undefined,
        source_dir: sourceDir.trim() || undefined,
        test_dir: testDir.trim() || undefined,
      }
      await PATCH(`/projects/${encodeURIComponent(currentName)}/config`, { profile })
      onUpdate({ ...project.config, profile })
      loadProjects()
      toast("Profile saved", "success")
    } catch {
      toast("Failed to save", "error")
    }
    setSaving(false)
  }

  return (
    <div className="space-y-3">
      <div>
        <Label>Purpose</Label>
        <textarea
          className="input-cls resize-none"
          rows={2}
          value={purpose}
          onChange={(e) => setPurpose(e.target.value)}
          placeholder="e.g. FastAPI backend with React dashboard"
        />
      </div>

      <div>
        <div className="flex items-center justify-between mb-1">
          <Label>Stack</Label>
          <button
            className="text-[10px] text-yellow-400 hover:text-yellow-300 disabled:opacity-50"
            onClick={detect}
            disabled={detecting}
          >
            {detecting ? "Detecting..." : "Detect"}
          </button>
        </div>
        <div className="flex flex-wrap gap-1 mb-1.5">
          {stack.map((tag) => (
            <span
              key={tag}
              className="inline-flex items-center gap-1 px-2 py-0.5 text-[11px] rounded-full bg-blue-900/60 text-blue-300 border border-blue-700/40"
            >
              {tag}
              <button
                className="text-blue-400 hover:text-red-400 text-xs leading-none"
                onClick={() => removeStack(tag)}
              >
                &times;
              </button>
            </span>
          ))}
        </div>
        <div className="flex gap-1">
          <input
            className="flex-1 bg-gray-900 border border-gray-600 rounded px-2 py-1 text-xs text-gray-200 outline-none"
            value={stackInput}
            onChange={(e) => setStackInput(e.target.value)}
            onKeyDown={(e) => { if (e.key === "Enter") { e.preventDefault(); addStack() } }}
            placeholder="Add tag..."
          />
          <button
            className="px-2 py-1 text-xs rounded bg-gray-700 hover:bg-gray-600 text-gray-300"
            onClick={addStack}
          >
            +
          </button>
        </div>
      </div>

      <div>
        <Label>Conventions</Label>
        <textarea
          className="input-cls resize-none font-mono text-xs"
          rows={4}
          value={conventions}
          onChange={(e) => setConventions(e.target.value)}
          placeholder="Use Zustand for state. snake_case in Python..."
        />
      </div>

      <div>
        <Label>Test Command</Label>
        <input
          className="input-cls font-mono text-xs"
          value={testCommand}
          onChange={(e) => setTestCommand(e.target.value)}
          placeholder="pytest / npm test / vitest"
        />
      </div>

      <div className="grid grid-cols-2 gap-2">
        <div>
          <Label>Source Dir</Label>
          <input
            className="input-cls font-mono text-xs"
            value={sourceDir}
            onChange={(e) => setSourceDir(e.target.value)}
            placeholder="src"
          />
        </div>
        <div>
          <Label>Test Dir</Label>
          <input
            className="input-cls font-mono text-xs"
            value={testDir}
            onChange={(e) => setTestDir(e.target.value)}
            placeholder="tests"
          />
        </div>
      </div>

      <div className="flex justify-end">
        <Button variant="action" size="toolbar" onClick={save} disabled={saving}>
          {saving ? "Saving…" : "Save changes"}
        </Button>
      </div>
    </div>
  )
}

// ─── Danger Zone ──────────────────────────────────────────────────────

function DangerSection({
  currentName,
  deleteProject,
  toast,
  onClose,
}: {
  currentName: string
  deleteProject: (name: string) => Promise<void>
  toast: (msg: string, type?: "info" | "success" | "error" | "warning") => void
  onClose: () => void
}) {
  const channels = useChannelStore((s) => s.channels)
  const deleteChannel = useChannelStore((s) => s.deleteChannel)

  const handleDisconnect = async () => {
    if (!confirm(`Disconnect project "${currentName}"? This removes it from RDC but does not delete files.`)) return
    const soleWorkstreams = channels.filter(
      (ch) => ch.type !== "system" && ch.project_names?.length === 1 && ch.project_names[0] === currentName,
    )
    let removeWorkstreams = false
    if (soleWorkstreams.length === 1) {
      removeWorkstreams = confirm(
        `Also delete workstream ${soleWorkstreams[0].name} and its messages?`,
      )
    } else if (soleWorkstreams.length > 1) {
      removeWorkstreams = confirm(
        `Also delete ${soleWorkstreams.length} workstreams that only belong to this project, and their messages?`,
      )
    }
    try {
      if (removeWorkstreams) {
        for (const ch of soleWorkstreams) {
          await deleteChannel(ch.id)
        }
      }
      await deleteProject(currentName)
      toast("Project disconnected", "success")
      onClose()
    } catch {
      toast("Failed to disconnect", "error")
    }
  }

  return (
    <div className="border border-red-500/30 rounded-lg p-4 space-y-3">
      <h4 className="text-xs font-semibold text-red-400">Danger Zone</h4>
      <div className="flex items-center justify-between">
        <div>
          <p className="text-xs text-gray-300">Disconnect Project</p>
          <p className="text-[10px] text-gray-500">
            Remove this project from the dashboard. Your files will NOT be deleted.
            A workstream that only belongs to this project can be removed too.
          </p>
        </div>
        <button
          className="px-3 py-1.5 text-xs rounded bg-red-900 hover:bg-red-800 text-red-200 border border-red-700"
          onClick={handleDisconnect}
        >
          Disconnect
        </button>
      </div>
    </div>
  )
}

// ─── Shared ───────────────────────────────────────────────────────────

function Label({ children }: { children: React.ReactNode }) {
  return <label className="block text-xs text-gray-400 mb-1">{children}</label>
}
