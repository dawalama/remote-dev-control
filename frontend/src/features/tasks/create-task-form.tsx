import { useState } from "react"
import { createPortal } from "react-dom"
import { useMountEffect } from "@/hooks/use-mount-effect"
import { useProjectStore } from "@/stores/project-store"
import { useUIStore } from "@/stores/ui-store"
import { GET, POST } from "@/lib/api"
import type { Recipe } from "@/types"

export interface ModelOption {
  id: string
  label: string
  provider?: string
  tags?: string[]
  cost_tier?: string
  context_length?: number
  prompt_cost?: number
  completion_cost?: number
  has_reasoning?: boolean
  has_tools?: boolean
  has_vision?: boolean
  tag_str?: string
  source?: string
  interactive?: boolean
  variant?: string
}

export interface ModelRecommendationPick {
  id: string
  label: string
  reason: string
}

const SOURCE_LABELS: Record<string, string> = {
  openrouter: "OpenRouter",
  tinfoil: "Tinfoil",
  ollama: "Ollama",
}

export function modelSource(model: ModelOption): string {
  if (model.id.includes("::")) return model.id.split("::", 1)[0]
  if (model.source && model.source !== "cloud") return model.source
  if (model.id.startsWith("tinfoil/") || model.provider === "tinfoil") return "tinfoil"
  if (model.id.startsWith("ollama/") || model.provider === "ollama") return "ollama"
  return "openrouter"
}

// Built-in recipes — always available even if /recipes API fails
const BUILTIN_RECIPES: Recipe[] = [
  {
    id: "code-audit",
    name: "Code Audit",
    description: "Security-focused code audit with structured scoring across 5 categories",
    tags: ["security", "audit", "quality"],
    model: "opus-4.6",
    builtin: true,
  },
]

// Fallback if /models endpoint is unavailable
const FALLBACK_MODELS: ModelOption[] = [
  { id: "", label: "Default" },
  { id: "opus-4.6", label: "Claude 4.6 Opus" },
  { id: "sonnet-4.6", label: "Claude 4.6 Sonnet" },
]

// Shared cache so multiple components don't re-fetch
let _modelsCache: ModelOption[] | null = null
let _modelsFetchPromise: Promise<ModelOption[]> | null = null

export function fetchModels(refresh = false): Promise<ModelOption[]> {
  if (_modelsCache && !refresh) return Promise.resolve(_modelsCache)
  if (_modelsFetchPromise && !refresh) return _modelsFetchPromise

  _modelsFetchPromise = GET<ModelOption[]>(refresh ? "/models?refresh=true" : "/models")
    .then((models) => {
      _modelsCache = models && models.length > 0 ? models : FALLBACK_MODELS
      _modelsFetchPromise = null
      return _modelsCache
    })
    .catch(() => {
      _modelsCache = FALLBACK_MODELS
      _modelsFetchPromise = null
      return _modelsCache
    })

  return _modelsFetchPromise
}

/** Hook to get the available models list. Fetches once from /models. */
export function useModels() {
  const [models, setModels] = useState<ModelOption[]>(_modelsCache || FALLBACK_MODELS)

  useMountEffect(() => {
    void fetchModels().then(setModels)
  })

  const refresh = () => fetchModels(true).then(setModels)

  return { models, refresh }
}

// Backward compat — other files import MODELS
export const MODELS = FALLBACK_MODELS

/**
 * Shared task creation form used by both desktop (modal) and mobile (sheet).
 * When a recipe is selected, its prompt_template fills the description textarea
 * so the user can review/edit before submitting.
 */
export function CreateTaskForm({ onClose }: { onClose: () => void }) {
  const projects = useProjectStore((s) => s.projects)
  const currentProject = useProjectStore((s) => s.currentProject)
  const toast = useUIStore((s) => s.toast)

  const { models, refresh: refreshModels } = useModels()
  const [project, setProject] = useState(!currentProject ? (projects[0]?.name || "") : currentProject)
  const [description, setDescription] = useState("")
  const [model, setModel] = useState("")
  const [submitting, setSubmitting] = useState(false)
  const [recipes, setRecipes] = useState<Recipe[]>(BUILTIN_RECIPES)
  const [selectedRecipe, setSelectedRecipe] = useState("")

  useMountEffect(() => {
    void GET<Recipe[]>("/recipes")
      .then((r) => {
        if (Array.isArray(r) && r.length > 0) {
          setRecipes(r)
        }
      })
      .catch(() => {})
  })

  const handleRecipeChange = (recipeId: string) => {
    setSelectedRecipe(recipeId)
    if (recipeId) {
      const recipe = recipes.find((r) => r.id === recipeId)
      if (recipe?.prompt_template) {
        setDescription(recipe.prompt_template)
      }
      setModel(recipe?.model || "")
    } else {
      setDescription("")
      setModel("")
    }
  }

  const handleSubmit = async () => {
    if (!description.trim()) return
    if (!project) return
    setSubmitting(true)
    try {
      await POST("/tasks", {
        project,
        description: description.trim(),
        recipe_id: selectedRecipe || undefined,
        model: model || undefined,
      })
      toast("Task created", "success")
      onClose()
    } catch {
      toast("Failed to create task", "error")
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <div className="space-y-3">
      {recipes.length > 0 && (
        <div>
          <label className="block text-sm text-gray-400 mb-1">Recipe</label>
          <select
            className="w-full bg-gray-900 border border-gray-600 rounded px-3 py-2 text-sm text-gray-200 outline-none focus:border-blue-500"
            value={selectedRecipe}
            onChange={(e) => handleRecipeChange(e.target.value)}
          >
            <option value="">None — custom task</option>
            {recipes.map((r) => (
              <option key={r.id} value={r.id}>
                {r.name}{r.model ? ` (${r.model})` : ""}
              </option>
            ))}
          </select>
        </div>
      )}

      <div>
        <label className="block text-sm text-gray-400 mb-1">Project</label>
        <select
          className="w-full bg-gray-900 border border-gray-600 rounded px-3 py-2 text-sm text-gray-200 outline-none focus:border-blue-500"
          value={project}
          onChange={(e) => setProject(e.target.value)}
        >
          {projects.map((p) => (
            <option key={p.name} value={p.name}>{p.name}</option>
          ))}
        </select>
      </div>

      <div>
        <label className="block text-sm text-gray-400 mb-1">Description</label>
        <textarea
          className="w-full bg-gray-900 border border-gray-600 rounded px-3 py-2 text-sm text-gray-200 outline-none focus:border-blue-500 min-h-[120px] resize-y font-mono text-[12px]"
          value={description}
          onChange={(e) => setDescription(e.target.value)}
          placeholder="Describe what the task should do..."
          autoFocus={!selectedRecipe}
        />
        {selectedRecipe && (
          <p className="text-[10px] text-gray-500 mt-1">
            Placeholders like {"{project_name}"}, {"{stack}"}, {"{project_path}"} will be filled automatically.
          </p>
        )}
      </div>

      <ModelSelector
        models={models}
        value={model}
        onChange={setModel}
        onRefresh={refreshModels}
      />

      <div className="flex justify-end gap-2 pt-2">
        <button
          className="px-3 py-1.5 text-sm rounded bg-gray-600 hover:bg-gray-500 text-gray-200"
          onClick={onClose}
        >
          Cancel
        </button>
        <button
          className="px-3 py-1.5 text-sm rounded bg-blue-600 hover:bg-blue-700 text-white disabled:opacity-50"
          onClick={handleSubmit}
          disabled={submitting || !description.trim() || !project}
        >
          {submitting ? "Creating..." : "Create Task"}
        </button>
      </div>
    </div>
  )
}


const tierColors: Record<string, string> = {
  free: "bg-green-700 text-green-200",
  cheap: "bg-blue-700 text-blue-200",
  moderate: "bg-yellow-700 text-yellow-200",
  expensive: "bg-orange-700 text-orange-200",
  premium: "bg-red-700 text-red-200",
  local: "bg-green-700 text-green-200",
}

const tagColors: Record<string, string> = {
  reasoning: "bg-purple-700 text-purple-200",
  tools: "bg-cyan-700 text-cyan-200",
  vision: "bg-pink-700 text-pink-200",
  "long-context": "bg-indigo-700 text-indigo-200",
  private: "bg-emerald-800 text-emerald-100",
}

const CAP_FILTERS = [
  { id: "reasoning", label: "Reasoning" },
  { id: "tools", label: "Tools" },
  { id: "vision", label: "Vision" },
  { id: "long-context", label: "Long context" },
] as const

const COST_FILTERS = ["free", "cheap", "moderate", "expensive", "premium"] as const

function badgeClass(tag: string): string {
  return tierColors[tag] || tagColors[tag] || "bg-gray-600 text-gray-300"
}

function chipClass(on: boolean): string {
  return on
    ? "px-2 py-0.5 text-[10px] rounded-full bg-blue-600 text-white"
    : "px-2 py-0.5 text-[10px] rounded-full bg-gray-800 text-gray-300 border border-gray-600 hover:border-gray-400"
}

function modelHasCap(model: ModelOption, cap: string): boolean {
  if (model.tags?.includes(cap)) return true
  if (cap === "reasoning") return !!model.has_reasoning
  if (cap === "tools") return !!model.has_tools
  if (cap === "vision") return !!model.has_vision
  return false
}

function formatTokenPrice(perToken: number): string {
  const perMillion = perToken * 1_000_000
  if (perMillion === 0) return "$0"
  if (perMillion < 0.01) return `$${perMillion.toFixed(3)}`
  if (perMillion < 10) return `$${perMillion.toFixed(2)}`
  return `$${Math.round(perMillion)}`
}

function formatModelPrice(model: ModelOption): string | null {
  if (model.prompt_cost == null && model.completion_cost == null) return null
  const input = model.prompt_cost || 0
  const output = model.completion_cost || 0
  if (input === 0 && output === 0) return null
  return `${formatTokenPrice(input)} in · ${formatTokenPrice(output)} out / 1M`
}

function formatContext(tokens?: number): string | null {
  if (!tokens) return null
  if (tokens >= 1_000_000) {
    const millions = tokens / 1_000_000
    return `${Number.isInteger(millions) ? millions : millions.toFixed(1)}M context`
  }
  return `${Math.round(tokens / 1000)}K context`
}

function ModelBadges({ tags }: { tags?: string[] }) {
  if (!tags || tags.length === 0) return null
  return (
    <span className="flex flex-wrap gap-1">
      {tags.map((tag) => (
        <span key={tag} className={`text-[9px] px-1.5 py-0.5 rounded ${badgeClass(tag)}`}>
          {tag}
        </span>
      ))}
    </span>
  )
}

/** Reusable model picker. Opens a filterable list so names stay readable. */
export function ModelSelector({
  models,
  value,
  onChange,
  onRefresh,
  className,
  source,
  recommended,
  tierCriteria,
  hideLabel,
  compact,
}: {
  models: ModelOption[]
  value: string
  onChange: (id: string) => void
  onRefresh?: () => void
  className?: string
  /** Lock the list to one host. Omit to let the dialog switch among hosts. */
  source?: string
  /** Top auto-router picks for this slot, used to explain Default and highlight choices. */
  recommended?: ModelRecommendationPick[]
  /** Human-readable criteria for this tier, e.g. "tool calling · ≤ $0.5/M · ≥ 32K context". */
  tierCriteria?: string
  /** Hide the built-in "Model" label when the caller renders its own header. */
  hideLabel?: boolean
  /** Compact button layout for dense grids (fewer badges, shows Pinned vs Auto). */
  compact?: boolean
}) {
  const [search, setSearch] = useState("")
  const [open, setOpen] = useState(false)
  const [host, setHost] = useState("")
  const [vendor, setVendor] = useState("")
  const [cost, setCost] = useState("")
  const [caps, setCaps] = useState<string[]>([])
  const [showNonInteractive, setShowNonInteractive] = useState(false)

  const named = models.filter((model) => model.id)
  const activeSource = source || host
  const availableSources = Array.from(new Set(named.map(modelSource))).map((id) => ({
    id,
    label: SOURCE_LABELS[id] || id,
  }))
  const scoped = named.filter((model) => !activeSource || modelSource(model) === activeSource)
  const vendorQuery = vendor.trim().toLowerCase()
  const query = search.trim().toLowerCase()
  const showAliases = vendorQuery.startsWith("~") || query.includes("~")
  const includeNonInteractive = showNonInteractive || query.includes(":batch") || query.includes(":free") || cost === "free"
  const nonInteractiveCount = scoped.filter((model) => model.interactive === false).length
  const catalog = scoped.filter((model) => (
    (showAliases || !model.provider?.startsWith("~")) &&
    (includeNonInteractive || model.interactive !== false)
  ))
  const vendorCount = new Set(
    catalog.map((model) => model.provider).filter((name): name is string => !!name && !name.startsWith("~")),
  ).size
  const costs = COST_FILTERS.filter((tier) =>
    scoped.some((model) => model.cost_tier === tier || model.tags?.includes(tier)),
  )
  const filtersActive = !!host || !!vendorQuery || !!cost || caps.length > 0 || !!query || showNonInteractive

  const filtered = catalog.filter((model) => {
    if (vendorQuery && !model.provider?.toLowerCase().includes(vendorQuery)) return false
    if (cost && model.cost_tier !== cost && !model.tags?.includes(cost)) return false
    if (caps.some((cap) => !modelHasCap(model, cap))) return false
    if (!query) return true
    return (
      model.label.toLowerCase().includes(query) ||
      model.id.toLowerCase().includes(query) ||
      model.provider?.toLowerCase().includes(query) ||
      model.cost_tier?.toLowerCase().includes(query) ||
      model.tags?.some((tag) => tag.includes(query))
    )
  }).sort((a, b) => a.label.localeCompare(b.label))

  const selected = models.find((model) => model.id === value)
  const topPick = recommended?.[0]
  const recommendedIds = new Set((recommended || []).map((pick) => pick.id))
  const showRecommended = !filtersActive && (recommended?.length || 0) > 0
  const showDefault = !query || "default".startsWith(query) || "automatic".startsWith(query)

  const close = () => {
    setOpen(false)
    setSearch("")
    setHost("")
    setVendor("")
    setCost("")
    setCaps([])
    setShowNonInteractive(false)
  }

  const pick = (id: string) => {
    onChange(id)
    close()
  }

  const clearFilters = () => {
    setSearch("")
    setHost("")
    setVendor("")
    setCost("")
    setCaps([])
    setShowNonInteractive(false)
  }

  const toggleCap = (id: string) => {
    setCaps((current) => (current.includes(id) ? current.filter((cap) => cap !== id) : [...current, id]))
  }

  return (
    <div className={className}>
      {!hideLabel && (
        <label className="block text-sm text-gray-400 mb-1">
          Model
          {onRefresh && (
            <button
              type="button"
              className="ml-2 text-[10px] text-blue-400 hover:text-blue-300"
              onClick={onRefresh}
            >
              refresh
            </button>
          )}
        </label>
      )}

      <div className="w-full bg-gray-900 border border-gray-700 hover:border-gray-500 rounded px-3 py-2 text-left transition-colors">
        <div className="flex items-start justify-between gap-2">
          <button
            type="button"
            className="min-w-0 flex-1 text-left outline-none"
            onClick={() => setOpen(true)}
          >
            <div className="text-xs font-medium text-gray-100 truncate">
              {selected?.label || (topPick ? `Auto → ${topPick.label}` : "Default")}
            </div>
            <div className="text-[10px] text-gray-500 font-mono truncate mt-0.5">
              {selected?.id || (topPick ? topPick.id : "Automatic selection")}
            </div>
          </button>
          <div className="flex items-center gap-1.5 shrink-0 pt-0.5">
            {value && (
              <button
                type="button"
                onClick={() => onChange("")}
                className="text-[10px] text-gray-400 hover:text-gray-200 px-1.5 py-0.5 rounded bg-gray-800 hover:bg-gray-700"
                title="Reset to automatic selection"
              >
                Auto
              </button>
            )}
            <button
              type="button"
              onClick={() => setOpen(true)}
              className="text-[11px] text-blue-400 hover:text-blue-300"
            >
              Choose
            </button>
          </div>
        </div>
        {!compact && selected?.tags && selected.tags.length > 0 && (
          <div className="mt-1.5">
            <ModelBadges tags={selected.tags} />
          </div>
        )}
        {compact && selected && (
          <div className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-0.5 text-[10px] text-gray-400">
            {selected.cost_tier && (
              <span className="text-gray-300">{selected.cost_tier}</span>
            )}
            {formatModelPrice(selected) && <span>{formatModelPrice(selected)}</span>}
            {formatContext(selected.context_length) && (
              <span className="text-gray-500">{formatContext(selected.context_length)}</span>
            )}
          </div>
        )}
      </div>

      {open && createPortal(
        <div
          className="fixed inset-0 z-[200] flex items-start justify-center bg-black/60 p-4 pt-10"
          onClick={close}
        >
          <div
            className="w-full max-w-xl max-h-[min(42rem,calc(100vh-5rem))] flex flex-col bg-gray-900 border border-gray-600 rounded-lg shadow-2xl"
            role="dialog"
            aria-label="Choose a model"
            onClick={(event) => event.stopPropagation()}
          >
            <div className="flex items-center justify-between px-3 py-2 border-b border-gray-700">
              <div className="text-sm font-medium text-gray-100">Choose a model</div>
              <button type="button" className="text-xs text-gray-400 hover:text-gray-200" onClick={close}>
                Close
              </button>
            </div>

            <div className="px-3 py-2 border-b border-gray-800 space-y-2">
              <input
                className="input-cls"
                placeholder="Search by name, id, or provider"
                value={search}
                onChange={(event) => setSearch(event.target.value)}
                autoFocus
              />
              {!source && availableSources.length > 1 && (
                <div className="flex flex-wrap gap-1" role="group" aria-label="Filter by host">
                  <button type="button" className={chipClass(host === "")} onClick={() => setHost("")}>
                    All
                  </button>
                  {availableSources.map((item) => (
                    <button
                      key={item.id}
                      type="button"
                      className={chipClass(host === item.id)}
                      onClick={() => setHost(host === item.id ? "" : item.id)}
                    >
                      {item.label}
                    </button>
                  ))}
                </div>
              )}
              {vendorCount > 8 && (
                <input
                  className="input-cls text-xs"
                  placeholder="Vendor, such as anthropic or deepseek"
                  value={vendor}
                  onChange={(event) => setVendor(event.target.value)}
                  aria-label="Filter by vendor"
                />
              )}
              {costs.length > 0 && (
                <div className="flex flex-wrap gap-1" role="group" aria-label="Filter by cost">
                  {costs.map((tier) => (
                    <button
                      key={tier}
                      type="button"
                      className={chipClass(cost === tier)}
                      onClick={() => setCost(cost === tier ? "" : tier)}
                    >
                      {tier}
                    </button>
                  ))}
                </div>
              )}
              <div className="flex flex-wrap items-center gap-1" role="group" aria-label="Filter by capability">
                {CAP_FILTERS.map((cap) => (
                  <button
                    key={cap.id}
                    type="button"
                    className={chipClass(caps.includes(cap.id))}
                    onClick={() => toggleCap(cap.id)}
                  >
                    {cap.label}
                  </button>
                ))}
                {filtersActive && (
                  <button
                    type="button"
                    className="px-2 py-0.5 text-[10px] text-gray-400 hover:text-gray-200"
                    onClick={clearFilters}
                  >
                    Clear
                  </button>
                )}
              </div>
              <div className="flex flex-wrap items-center justify-between gap-2 text-[10px] text-gray-500">
                <span>
                  {filtered.length} model{filtered.length === 1 ? "" : "s"}
                  {tierCriteria ? ` · ${tierCriteria}` : ""}
                </span>
                {nonInteractiveCount > 0 && (
                  <button
                    type="button"
                    className="text-gray-400 hover:text-gray-200"
                    onClick={() => setShowNonInteractive((v) => !v)}
                  >
                    {showNonInteractive ? "Hide batch/free" : `Show ${nonInteractiveCount} batch/free`}
                  </button>
                )}
              </div>
            </div>

            <div className="overflow-y-auto flex-1">
              {showDefault && (
                <button
                  type="button"
                  className={`w-full text-left px-3 py-2 border-b border-gray-800 hover:bg-gray-800 ${value === "" ? "bg-gray-800" : ""}`}
                  onClick={() => pick("")}
                >
                  <div className="text-sm text-gray-100">
                    {topPick ? `Default (Auto → ${topPick.label})` : "Default"}
                  </div>
                  <div className="text-[10px] text-gray-500 mt-0.5">
                    {topPick ? `${topPick.id} · ${topPick.reason}` : "Automatic selection for this slot"}
                  </div>
                </button>
              )}
              {showRecommended && recommended && (
                <div className="border-b border-gray-700 bg-blue-950/20">
                  <div className="px-3 pt-2 pb-1 text-[10px] uppercase tracking-wide text-blue-300">
                    Recommended for this tier
                  </div>
                  {recommended.map((rec) => {
                    const model = catalog.find((m) => m.id === rec.id)
                    const price = model ? formatModelPrice(model) : null
                    const context = model ? formatContext(model.context_length) : null
                    return (
                      <button
                        key={rec.id}
                        type="button"
                        className={`w-full text-left px-3 py-2 border-t border-gray-800/70 hover:bg-gray-800 ${rec.id === value ? "bg-gray-800" : ""}`}
                        onClick={() => pick(rec.id)}
                      >
                        <div className="flex items-center justify-between gap-2">
                          <span className="text-sm text-gray-100 break-words">{rec.label}</span>
                          <span className="text-[10px] text-blue-300 shrink-0">{rec.reason}</span>
                        </div>
                        <div className="text-[10px] font-mono text-gray-500 break-all mt-0.5">{rec.id}</div>
                        {model && (
                          <div className="flex flex-wrap items-center gap-x-2 gap-y-1 mt-1.5">
                            <ModelBadges tags={model.tags} />
                            {price && <span className="text-[10px] text-gray-400">{price}</span>}
                            {context && <span className="text-[10px] text-gray-500">{context}</span>}
                          </div>
                        )}
                      </button>
                    )
                  })}
                </div>
              )}
              {filtered.filter((model) => !showRecommended || !recommendedIds.has(model.id)).map((model) => {
                const price = formatModelPrice(model)
                const context = formatContext(model.context_length)
                return (
                  <button
                    key={model.id}
                    type="button"
                    className={`w-full text-left px-3 py-2 border-b border-gray-800 hover:bg-gray-800 ${model.id === value ? "bg-gray-800" : ""}`}
                    onClick={() => pick(model.id)}
                  >
                    <div className="text-sm text-gray-100 break-words">{model.label}</div>
                    <div className="text-[10px] font-mono text-gray-500 break-all mt-0.5">{model.id}</div>
                    <div className="flex flex-wrap items-center gap-x-2 gap-y-1 mt-1.5">
                      <ModelBadges tags={model.tags} />
                      {price && <span className="text-[10px] text-gray-400">{price}</span>}
                      {context && <span className="text-[10px] text-gray-500">{context}</span>}
                    </div>
                  </button>
                )
              })}
              {filtered.length === 0 && (
                <div className="px-3 py-4 text-xs text-gray-500">
                  No models match these filters.
                </div>
              )}
            </div>
          </div>
        </div>,
        document.body,
      )}
    </div>
  )
}
