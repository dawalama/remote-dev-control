import { Button } from "@/components/ui/button"
import { PairInvitation } from "./pair-device"
import { useState, useCallback } from "react"
import { useMountEffect } from "@/hooks/use-mount-effect"
import { GET, POST, PATCH, DELETE, extractApiError } from "@/lib/api"
import { useAuthStore } from "@/stores/auth-store"
import { useUIStore } from "@/stores/ui-store"
import { useTerminalPresetsStore, type TerminalPreset } from "@/stores/terminal-presets-store"
import { useModels, fetchModels, ModelSelector, type ModelRecommendationPick } from "@/features/tasks/create-task-form"
import { ProviderSetup } from "@/features/sessions/provider-setup"

interface TTSConfig {
  provider: string
  voice: string
  fallback_provider: string
  fallback_voice: string
  elevenlabs_stability: number
  elevenlabs_similarity: number
}

interface NanobotConfig {
  model_fast: string
  model_mid: string
  word_threshold: number
  max_tokens: number
  compress_enabled: boolean
  compress_rate: number
  projects_base_path: string
  ollama_model: string
  llm_provider: string
  fallback_provider?: string
  routing_mode: "auto" | "manual"
  model_overrides: Record<string, string>
  provider_overrides?: Record<string, Record<string, string>>
}

interface NanobotModel {
  id: string
  name: string
  tier: string
}

interface LlmProviderRow {
  id: string
  label: string
  kind: string
  base_url: string | null
  secret_name: string | null
  builtin: boolean
  configured: boolean
}

interface TierRecommendation {
  tier: string
  criteria: string
  eligible_count: number
  picks: ModelRecommendationPick[]
}

interface RecommendationsResponse {
  provider: string
  model_count: number
  tiers: Record<string, TierRecommendation>
}

interface AdminSettings {
  secrets: string[]
  settings: Record<string, string>
}

interface PairedSession {
  id: string
  name: string
  role: string
  device_name: string | null
  created_at: string
  last_used_at: string | null
}

type Section = "voice" | "terminal" | "nanobot" | "providers" | "recipes" | "email" | "caddy" | "keys" | "sessions" | "info"

const SECTION_GROUPS: { label: string; sections: { id: Section; label: string; permission: string }[] }[] = [
  {
    label: "Assistant",
    sections: [
      { id: "providers", label: "Agent CLIs", permission: "config.write" },
      { id: "nanobot", label: "Orchestrator", permission: "config.write" },
      { id: "keys", label: "API Keys", permission: "system.control" },
      { id: "voice", label: "Voice", permission: "voice.control" },
      { id: "recipes", label: "Task recipes", permission: "projects.control" },
    ],
  },
  {
    label: "This machine",
    sections: [
      { id: "terminal", label: "Terminal", permission: "config.write" },
      { id: "caddy", label: "Previews", permission: "system.control" },
      { id: "info", label: "Server", permission: "system.control" },
    ],
  },
  {
    label: "Reach me",
    sections: [
      { id: "sessions", label: "Paired devices", permission: "status.read" },
      { id: "email", label: "Email", permission: "config.write" },
    ],
  },
]

const ROLE_BADGE_STYLES: Record<string, string> = {
  admin: "bg-emerald-500/15 text-emerald-300 border-emerald-500/30",
  operator: "bg-blue-500/15 text-blue-300 border-blue-500/30",
  viewer: "bg-gray-600/30 text-gray-300 border-gray-500/30",
  agent: "bg-purple-500/15 text-purple-300 border-purple-500/30",
}

const LAYOUTS = [
  { id: "desktop", label: "Desktop" },
  { id: "mobile", label: "Mobile" },
  { id: "kiosk", label: "Kiosk" },
]

export function SystemSettingsModal({ onClose }: { onClose: () => void }) {
  const toast = useUIStore((s) => s.toast)
  const layout = useUIStore((s) => s.layout)
  const setLayout = useUIStore((s) => s.setLayout)
  const role = useAuthStore((s) => s.role)
  const permissions = useAuthStore((s) => s.permissions)
  const [section, setSection] = useState<Section>("voice")

  const [ttsConfig, setTtsConfig] = useState<TTSConfig | null>(null)
  const [voiceDraft, setVoiceDraft] = useState<Partial<TTSConfig>>({})
  const [savingVoice, setSavingVoice] = useState(false)
  const [availableVoices, setAvailableVoices] = useState<Record<string, string[]>>({})
  const [nanobotConfig, setNanobotConfig] = useState<NanobotConfig | null>(null)
  const [nanobotModels, setNanobotModels] = useState<NanobotModel[]>([])
  const [adminSettings, setAdminSettings] = useState<AdminSettings | null>(null)
  const [loading, setLoading] = useState(true)

  const can = (perm: string) => role === "admin" || permissions.includes(perm)
  const visibleGroups = SECTION_GROUPS
    .map((group) => ({
      ...group,
      sections: group.sections.filter((s) => can(s.permission)),
    }))
    .filter((group) => group.sections.length > 0)
  const visibleSectionIds = visibleGroups.flatMap((g) => g.sections.map((s) => s.id))
  const activeSection: Section = visibleSectionIds.includes(section)
    ? section
    : (visibleSectionIds[0] ?? "sessions")

  const loadAll = useCallback(async () => {
    setLoading(true)
    if (!useAuthStore.getState().identityLoaded) {
      await useAuthStore.getState().loadIdentity()
    }
    const { hasPermission } = useAuthStore.getState()

    const tasks: Promise<void>[] = []

    if (hasPermission("voice.control")) {
      tasks.push(
        GET<{ config: TTSConfig; available_voices: Record<string, string[]> }>("/tts/config")
          .then((tts) => {
            if (tts) {
              setTtsConfig(tts.config)
              setAvailableVoices(tts.available_voices || {})
            }
          })
          .catch(() => {})
      )
    }

    if (hasPermission("system.control")) {
      tasks.push(
        GET<AdminSettings>("/admin/settings")
          .then((admin) => {
            if (admin) setAdminSettings(admin)
          })
          .catch(() => {})
      )
    }

    if (hasPermission("config.write")) {
      tasks.push(
        GET<{ config: NanobotConfig; available_models: NanobotModel[] }>("/config/nanobot")
          .then((nb) => {
            if (nb) {
              setNanobotConfig(nb.config)
              setNanobotModels(nb.available_models || [])
            }
          })
          .catch(() => {})
      )
    }

    await Promise.allSettled(tasks)
    setLoading(false)
  }, [])

  useMountEffect(() => { void loadAll() })

  const voiceChanged = ttsConfig && (Object.keys(voiceDraft) as (keyof TTSConfig)[]).some((key) => voiceDraft[key] !== ttsConfig[key])

  const saveTTS = async () => {
    if (!ttsConfig || !voiceChanged) return
    setSavingVoice(true)
    try {
      await POST("/tts/config", voiceDraft)
      setTtsConfig({ ...ttsConfig, ...voiceDraft })
      setVoiceDraft({})
      toast("Voice settings saved", "success")
    } catch {
      toast("Could not save voice settings. Try again.", "error")
    } finally {
      setSavingVoice(false)
    }
  }

  const testVoice = async () => {
    toast("Testing voice...", "info")
    try {
      const token = localStorage.getItem("rdc_token")
      const resp = await fetch("/tts/speak", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          ...(token ? { Authorization: `Bearer ${token}` } : {}),
        },
        body: JSON.stringify({ text: "Hello! This is a test of the current voice configuration." }),
      })
      if (!resp.ok) {
        let msg = `HTTP ${resp.status}`
        try {
          const body = (await resp.json()) as { detail?: string }
          if (body?.detail) msg = body.detail
        } catch {
          try {
            msg = (await resp.text()).slice(0, 200) || msg
          } catch {}
        }
        throw new Error(msg)
      }
      const blob = await resp.blob()
      if (!blob.size) throw new Error("Empty audio received from TTS service")
      const url = URL.createObjectURL(blob)
      const audio = new Audio(url)
      audio.onended = () => URL.revokeObjectURL(url)
      await audio.play()
      toast("Voice test played successfully", "success")
    } catch (err: unknown) {
      const message = err instanceof Error ? err.message : "Voice test failed"
      toast(message, "error")
    }
  }

  return (
    <div className="fixed inset-0 h-app bg-gray-900 z-50 flex flex-col text-gray-100">
      {/* Header */}
      <div className="flex flex-wrap gap-2 items-center justify-between px-4 py-3 border-b border-gray-700 flex-shrink-0">
        <div className="flex items-center gap-3">
          <button
            className="text-sm text-gray-400 hover:text-gray-200"
            disabled={savingVoice}
            onClick={() => { if (!voiceChanged || confirm("Discard unsaved voice changes?")) onClose() }}
          >
            ← Back
          </button>
          <h3 className="text-sm font-semibold">System Settings</h3>
          {role && (
            <span
              className={`px-2 py-0.5 text-[10px] font-medium uppercase tracking-wider rounded-full border ${
                ROLE_BADGE_STYLES[role] || ROLE_BADGE_STYLES.viewer
              }`}
              title={`Signed in with ${role} role`}
            >
              {role}
            </span>
          )}
        </div>
        <div className="flex items-center gap-3">
          <span className="text-xs text-gray-400">Layout</span>
          <div className="flex rounded-lg overflow-hidden border border-gray-600">
            {LAYOUTS.map((l) => (
              <button
                key={l.id}
                aria-pressed={layout === l.id}
                className={`px-3 py-1 text-xs font-medium ${
                  layout === l.id
                    ? "bg-blue-600 text-white"
                    : "bg-gray-700 text-gray-300"
                }`}
                onClick={() => setLayout(l.id)}
              >
                {l.label}
              </button>
            ))}
          </div>
        </div>
      </div>

      {/* Section tabs, grouped (filtered by current token permissions) */}
      {visibleGroups.length > 0 && <div className="px-4 py-2 xl:hidden">
        <select aria-label="Settings section" className="input-cls" value={activeSection}
          onChange={(e) => setSection(e.target.value as Section)}>
          {visibleGroups.map((group) => (
            <optgroup key={group.label} label={group.label}>
              {group.sections.map((s) => <option key={s.id} value={s.id}>{s.label}</option>)}
            </optgroup>
          ))}
        </select>
      </div>}
      <div className="hidden xl:flex border-b border-gray-700 flex-shrink-0 px-2 overflow-x-auto">
        {visibleGroups.map((group) => (
          <div key={group.label} className="flex items-end gap-0.5 pr-3 mr-1 border-r border-gray-800 last:border-r-0">
            <span className="px-1 pb-2 text-[10px] uppercase tracking-wide text-gray-600 whitespace-nowrap">{group.label}</span>
            {group.sections.map((s) => (
              <button
                key={s.id}
                aria-pressed={activeSection === s.id}
                className={`px-2.5 py-2 text-xs whitespace-nowrap transition-colors ${
                  activeSection === s.id
                    ? "text-white border-b-2 border-blue-500"
                    : "text-gray-400 hover:text-gray-200"
                }`}
                onClick={() => setSection(s.id)}
              >
                {s.label}
              </button>
            ))}
          </div>
        ))}
      </div>

      {/* Content */}
      <div key={activeSection} className="flex-1 min-h-0 overflow-auto p-4 max-w-2xl w-full mx-auto">
        {loading ? (
          <p className="text-xs text-gray-500 animate-pulse">Loading...</p>
        ) : !visibleGroups.length ? (
          <p className="text-sm text-gray-400">No settings are available for your role.</p>
        ) : (activeSection === "nanobot" && !nanobotConfig) || (activeSection === "voice" && !ttsConfig) || (["keys", "info"].includes(activeSection) && !adminSettings) ? (
          <div role="alert" className="text-sm">Could not load these settings. <Button variant="utility" size="toolbar" onClick={loadAll}>Retry</Button></div>
        ) : (
          <>
            {activeSection === "voice" && ttsConfig && (
              <VoiceSection
                config={{ ...ttsConfig, ...voiceDraft }}
                onChange={(patch) => setVoiceDraft((draft) => ({ ...draft, ...patch }))}
                dirty={!!voiceChanged}
                saving={savingVoice}
                voices={availableVoices}
                onSave={saveTTS}
                onTest={testVoice}
              />
            )}
            {activeSection === "terminal" && (
              <TerminalSectionGlobal />
            )}
            {activeSection === "providers" && (
              <div className="space-y-3">
                <p className="text-xs text-gray-400">
                  Configure the local coding agents (Claude Code, Codex, Cursor, Antigravity, or custom wrappers) that run Goals.
                </p>
                <ProviderSetup />
              </div>
            )}
            {activeSection === "nanobot" && (
              <NanobotSection
                config={nanobotConfig}
                models={nanobotModels}
                toast={toast}
                onReload={loadAll}
              />
            )}
            {activeSection === "recipes" && (
              <RecipesSection toast={toast} />
            )}
            {activeSection === "email" && (
              <EmailSection toast={toast} />
            )}
            {activeSection === "caddy" && (
              <CaddySection toast={toast} />
            )}
            {activeSection === "keys" && adminSettings && (
              <APIKeysSection secrets={adminSettings.secrets} />
            )}
            {activeSection === "sessions" && (
              <SessionsSection toast={toast} />
            )}
            {activeSection === "info" && adminSettings && (
              <ServerInfoSection settings={adminSettings.settings} />
            )}
          </>
        )}
      </div>
    </div>
  )
}

// ─── Voice & TTS ──────────────────────────────────────────────────────

const GOAL_CLI = new Set(["grok", "agy", "claude", "codex", "cursor", "cursor-agent"])

function starterCommandHead(command: string): string {
  const parts = command.trim().split(/\s+/)
  if (parts[0] === "rdc-launch") {
    const next = parts.slice(1).find((part) => part && !part.startsWith("-"))
    return next?.split("/").pop() || ""
  }
  return parts[0]?.split("/").pop() || ""
}

function starterRunsGoals(preset: TerminalPreset): boolean {
  if ((preset.goal_command || "").includes("{prompt}")) return true
  const head = starterCommandHead(preset.command)
  if (GOAL_CLI.has(head)) return true
  return Boolean(preset.runs_goals && preset.agent_id && head === preset.agent_id)
}

function TerminalSectionGlobal() {
  const loadPresets = useTerminalPresetsStore((s) => s.load)
  const savePresets = useTerminalPresetsStore((s) => s.save)
  const toast = useUIStore((s) => s.toast)
  const [saving, setSaving] = useState(false)
  const [editList, setEditList] = useState<TerminalPreset[]>([])

  useMountEffect(() => {
    void loadPresets().then((rows) => setEditList(rows))
  })

  const updateStarter = (idx: number, patch: Partial<(typeof editList)[0]>) => {
    setEditList((prev) => prev.map((p, i) => (i === idx ? { ...p, ...patch } : p)))
  }

  const removeStarter = (idx: number) => {
    setEditList((prev) => prev.filter((_, i) => i !== idx))
  }

  const moveStarter = (idx: number, dir: -1 | 1) => {
    setEditList((prev) => {
      const next = [...prev]
      const target = idx + dir
      if (target < 0 || target >= next.length) return prev
      ;[next[idx], next[target]] = [next[target], next[idx]]
      return next
    })
  }

  const addStarter = () => {
    setEditList((prev) => [
      ...prev,
      {
        id: `custom-${Date.now()}`,
        label: "New",
        command: "",
        icon: "•",
        description: "",
      },
    ])
  }

  const save = async () => {
    setSaving(true)
    try {
      const saved = await savePresets(editList)
      setEditList(saved)
      toast("Terminal starters saved", "success")
    } catch {
      toast("Failed to save terminal starters", "error")
    }
    setSaving(false)
  }

  return (
    <div className="space-y-3">
      <p className="text-[11px] text-gray-400">
        Each row is a terminal starter and an agent. grok, agy, Claude, Codex, and Cursor run goals.
        Any other command stays a terminal until you add a goal command that includes {"{prompt}"}.
      </p>
      <div className="space-y-2 border border-gray-700 rounded p-2 bg-gray-900/60">
        {editList.map((p, idx) => (
          <div key={p.id} className="space-y-1">
            <div className="flex flex-wrap items-center gap-2 text-xs">
              <input
                className="w-10 font-mono bg-gray-800 rounded px-1"
                value={p.icon}
                onChange={(e) => updateStarter(idx, { icon: e.target.value })}
                placeholder="icon"
              />
              <input
                className="w-24 bg-gray-800 rounded px-1"
                value={p.label}
                onChange={(e) => updateStarter(idx, { label: e.target.value })}
                placeholder="Label"
              />
              <input
                className="flex-1 min-w-0 font-mono bg-gray-800 rounded px-1"
                value={p.command}
                onChange={(e) => updateStarter(idx, { command: e.target.value })}
                placeholder="command"
              />
              <button type="button" className="text-gray-500 hover:text-gray-300 text-[10px]" onClick={() => moveStarter(idx, -1)} disabled={idx === 0} title="Move up">▲</button>
              <button type="button" className="text-gray-500 hover:text-gray-300 text-[10px]" onClick={() => moveStarter(idx, 1)} disabled={idx === editList.length - 1} title="Move down">▼</button>
              <button type="button" className="text-red-400 hover:text-red-300" onClick={() => removeStarter(idx)}>×</button>
            </div>
            {p.command.trim() && (starterRunsGoals(p) ? (
              <div className="pl-12 text-[10px] text-emerald-400/80">Runs goals</div>
            ) : (
              <input
                className="w-full font-mono bg-gray-800 rounded px-1 text-[11px]"
                value={p.goal_command ?? ""}
                onChange={(e) => updateStarter(idx, { goal_command: e.target.value })}
                placeholder="Goal command with {prompt} — empty keeps this terminal-only"
              />
            ))}
          </div>
        ))}
        <div className="flex gap-2">
          <button
            type="button"
            className="px-2 py-1 text-xs rounded bg-gray-700 hover:bg-gray-600"
            onClick={addStarter}
          >
            + Add
          </button>
          <button
            type="button"
            className="px-2 py-1 text-xs rounded bg-blue-600 hover:bg-blue-700 disabled:opacity-50"
            onClick={save}
            disabled={saving}
          >
            {saving ? "Saving..." : "Save starters"}
          </button>
        </div>
      </div>
    </div>
  )
}

function VoiceSection({
  config,
  voices,
  onChange,
  dirty,
  saving,
  onSave,
  onTest,
}: {
  config: TTSConfig
  voices: Record<string, string[]>
  onChange: (patch: Partial<TTSConfig>) => void
  dirty: boolean
  saving: boolean
  onSave: () => void
  onTest: () => void
}) {
  const primaryVoices = voices[config.provider] || []
  const fallbackVoices = voices[config.fallback_provider] || []

  return (
    <fieldset disabled={saving} className="min-w-0 space-y-4">
      <div className="grid grid-cols-2 gap-3">
        <div>
          <Label>Primary Provider</Label>
          <select
            className="input-cls"
            value={config.provider}
            onChange={(e) => {
              const newProv = e.target.value
              const options = voices[newProv] || []
              const voice = config.voice
              onChange({ provider: newProv, voice: options.includes(voice) ? voice : options[0] || "" })
            }}
          >
            <option value="deepgram">Deepgram (Fast &amp; Natural)</option>
            <option value="elevenlabs">ElevenLabs</option>
            <option value="openai">OpenAI</option>
          </select>
        </div>
        <div>
          <Label>Voice</Label>
          <select className="input-cls" value={config.voice} onChange={(e) => onChange({ voice: e.target.value })}>
            {primaryVoices.map((v) => <option key={v} value={v}>{v}</option>)}
          </select>
        </div>
        <div>
          <Label>Fallback Provider</Label>
          <select
            className="input-cls"
            value={config.fallback_provider}
            onChange={(e) => {
              const newProv = e.target.value
              const options = voices[newProv] || []
              const voice = config.fallback_voice
              onChange({ fallback_provider: newProv, fallback_voice: options.includes(voice) ? voice : options[0] || "" })
            }}
          >
            <option value="elevenlabs">ElevenLabs</option>
            <option value="deepgram">Deepgram</option>
            <option value="openai">OpenAI</option>
          </select>
          <p className="text-[10px] text-gray-500 mt-1">Automatic fallback when primary is unavailable</p>
        </div>
        <div>
          <Label>Fallback Voice</Label>
          <select className="input-cls" value={config.fallback_voice} onChange={(e) => onChange({ fallback_voice: e.target.value })}>
            {fallbackVoices.map((v) => <option key={v} value={v}>{v}</option>)}
          </select>
        </div>
      </div>

      {config.provider === "elevenlabs" && (
        <div className="border-t border-gray-700 pt-3">
          <h4 className="text-xs font-medium text-gray-300 mb-2">ElevenLabs Settings</h4>
          <div className="grid grid-cols-2 gap-3">
            <div>
              <Label>Stability: {config.elevenlabs_stability}</Label>
              <input
                type="range" min="0" max="1" step="0.1"
                value={config.elevenlabs_stability}
                onChange={(e) => onChange({ elevenlabs_stability: e.target.valueAsNumber })}
                className="w-full"
              />
              <p className="text-[10px] text-gray-500">Higher = more consistent</p>
            </div>
            <div>
              <Label>Similarity: {config.elevenlabs_similarity}</Label>
              <input
                type="range" min="0" max="1" step="0.1"
                value={config.elevenlabs_similarity}
                onChange={(e) => onChange({ elevenlabs_similarity: e.target.valueAsNumber })}
                className="w-full"
              />
              <p className="text-[10px] text-gray-500">Higher = closer to original voice</p>
            </div>
          </div>
        </div>
      )}

      <div className="flex flex-wrap items-center gap-2">
        <Button variant="action" size="toolbar" onClick={onSave} disabled={!dirty}>{saving ? "Saving…" : "Save changes"}</Button>
        <Button variant="utility" size="toolbar" onClick={onTest} disabled={dirty}>Test voice</Button>
        {dirty && <p className="text-xs text-gray-400">Save changes before testing.</p>}
      </div>
    </fieldset>
  )
}

// ─── Nanobot ──────────────────────────────────────────────────────────

function NanobotSection({
  config,
  models,
  toast,
  onReload,
}: {
  config: NanobotConfig | null
  models: NanobotModel[]
  toast: (msg: string, type?: "info" | "success" | "error" | "warning") => void
  onReload: () => void
}) {
  const { models: taskModels } = useModels()
  const [providers, setProviders] = useState<LlmProviderRow[]>([])
  const [addingProvider, setAddingProvider] = useState(false)
  const [providerDraft, setProviderDraft] = useState({ label: "", base_url: "", secret_name: "" })
  const [tierRecs, setTierRecs] = useState<Record<string, TierRecommendation>>({})

  const loadProviders = async () => {
    const data = await GET<{ providers: LlmProviderRow[] }>("/config/llm-providers")
    if (data?.providers) setProviders(data.providers)
  }

  const loadRecommendations = async (targetProvider: string) => {
    try {
      const data = await GET<RecommendationsResponse>(
        `/models/recommendations?provider=${encodeURIComponent(targetProvider)}`,
      )
      if (data?.tiers) setTierRecs(data.tiers)
    } catch {
      // recommendations are advisory
    }
  }

  const [local, setLocal] = useState<NanobotConfig>(
    config || {
      model_fast: "", model_mid: "",
      word_threshold: 12, max_tokens: 400,
      compress_enabled: false, compress_rate: 0.5,
      projects_base_path: "", ollama_model: "qwen3.5", llm_provider: "cloud",
      routing_mode: "auto", model_overrides: {},
    }
  )

  useMountEffect(() => {
    void loadProviders()
    const initialProvider = !local.llm_provider || local.llm_provider === "cloud" ? "openrouter" : local.llm_provider
    if (initialProvider !== "ollama") void loadRecommendations(initialProvider)
  })

  // Sync local state when config prop updates (e.g. after save + reload)
  const [prevConfig, setPrevConfig] = useState(config)
  if (config !== prevConfig) {
    setPrevConfig(config)
    if (config) setLocal(config)
  }

  const save = async () => {
    try {
      await PATCH("/config/nanobot", local)
      toast("Agent config saved", "success")
      onReload()
    } catch {
      toast("Failed to save", "error")
    }
  }

  if (!config && models.length === 0) {
    return <p className="text-xs text-gray-500">Agent configuration not available</p>
  }

  const providerId = !local.llm_provider || local.llm_provider === "cloud" ? "openrouter" : local.llm_provider
  const isOllama = providerId === "ollama"
  const isTinfoil = providerId === "tinfoil"
  const isAutoRouting = local.routing_mode === "auto"
  const tinfoilModels = taskModels.filter((model) => model.id.startsWith("tinfoil/") || model.provider === "tinfoil")
  const missingFields = isOllama
    ? !local.ollama_model
    : (isAutoRouting ? false : (!local.model_fast || !local.model_mid))

  const isDirty = config ? JSON.stringify(local) !== JSON.stringify(config) : false
  const providerList = providers.length ? providers : [
    { id: "openrouter", label: "OpenRouter", kind: "gateway", base_url: null, secret_name: "OPENROUTER_API_KEY", builtin: true, configured: false },
    { id: "tinfoil", label: "Tinfoil", kind: "enclave", base_url: null, secret_name: "TINFOIL_API_KEY", builtin: true, configured: false },
    { id: "ollama", label: "Ollama", kind: "local", base_url: null, secret_name: null, builtin: true, configured: true },
  ]
  const activeOverrides = (local.provider_overrides || {})[providerId] || local.model_overrides || {}

  const setOverride = (key: string, value: string) => {
    setLocal((p) => {
      const prevMap = (p.provider_overrides || {})[providerId] || {}
      return {
        ...p,
        provider_overrides: {
          ...(p.provider_overrides || {}),
          [providerId]: { ...prevMap, [key]: value },
        },
      }
    })
  }

  return (
    <div className="space-y-4">
      {missingFields && (
        <div className="bg-yellow-900/40 border border-yellow-700 rounded px-3 py-2 text-xs text-yellow-300">
          {isOllama
            ? "Please configure the Ollama model below."
            : "Please configure both models below to enable the orchestrator."}
        </div>
      )}

      <div>
        <div className="flex items-center justify-between mb-1.5">
          <Label>LLM Provider</Label>
          {!addingProvider && (
            <button
              type="button"
              className="text-[11px] text-blue-400 hover:text-blue-300"
              onClick={() => setAddingProvider(true)}
            >
              + Add provider
            </button>
          )}
        </div>
        <div className="grid grid-cols-2 sm:grid-cols-3 gap-2">
          {providerList.map((provider) => {
            const active = providerId === provider.id
            return (
              <div
                key={provider.id}
                className={`rounded border px-3 py-2 transition-colors ${
                  active ? "border-blue-500 bg-blue-950/30" : "border-gray-700 bg-gray-800/40 hover:border-gray-600"
                }`}
              >
                <div className="flex items-start justify-between gap-2">
                  <button
                    type="button"
                    className="text-left min-w-0 flex-1"
                    onClick={() => {
                      setLocal((current) => ({
                        ...current,
                        llm_provider: provider.id === "openrouter" ? "cloud" : provider.id,
                      }))
                      if (provider.id !== "ollama") void loadRecommendations(provider.id)
                    }}
                  >
                    <div className="flex items-center gap-1.5">
                      <span
                        className={`size-1.5 rounded-full shrink-0 ${
                          provider.configured ? "bg-green-500" : "bg-yellow-500"
                        }`}
                      />
                      <span className="text-xs font-medium text-gray-100 truncate">{provider.label}</span>
                    </div>
                    <div className="text-[10px] text-gray-500 truncate mt-0.5">
                      {provider.secret_name
                        ? (provider.configured ? "key set" : "no key")
                        : "local"}
                    </div>
                  </button>
                  {!provider.builtin && (
                    <button
                      type="button"
                      className="text-[10px] text-gray-400 hover:text-red-300 shrink-0"
                      onClick={() => {
                        void DELETE(`/config/llm-providers/${provider.id}`).then(() => loadProviders())
                      }}
                    >
                      Remove
                    </button>
                  )}
                </div>
              </div>
            )
          })}
        </div>
        {addingProvider && (
          <div className="mt-2 space-y-2 rounded border border-gray-700 bg-gray-800/40 p-3">
            <input
              className="input-cls"
              placeholder="Name, such as Groq"
              value={providerDraft.label}
              onChange={(event) => setProviderDraft((draft) => ({ ...draft, label: event.target.value }))}
            />
            <input
              className="input-cls font-mono"
              placeholder="https://api.example.com/v1"
              value={providerDraft.base_url}
              onChange={(event) => setProviderDraft((draft) => ({ ...draft, base_url: event.target.value }))}
            />
            <input
              className="input-cls font-mono"
              placeholder="GROQ_API_KEY"
              value={providerDraft.secret_name}
              onChange={(event) => setProviderDraft((draft) => ({ ...draft, secret_name: event.target.value }))}
            />
            <div className="flex gap-2">
              <button
                type="button"
                className="px-3 py-1.5 text-xs rounded bg-blue-600 text-white"
                onClick={() => {
                  void POST<LlmProviderRow>("/config/llm-providers", providerDraft).then(() => {
                    setProviderDraft({ label: "", base_url: "", secret_name: "" })
                    setAddingProvider(false)
                    void loadProviders()
                  }).catch(() => toast("Could not add that provider", "error"))
                }}
              >
                Add provider
              </button>
              <button
                type="button"
                className="px-3 py-1.5 text-xs rounded bg-gray-700 text-gray-200"
                onClick={() => setAddingProvider(false)}
              >
                Cancel
              </button>
            </div>
            <p className="text-[10px] text-gray-500">
              Then store the key with <code className="bg-gray-700 px-1 rounded">rdc config set-secret {providerDraft.secret_name || "KEY_NAME"}</code> and refresh models.
            </p>
          </div>
        )}
        {isTinfoil && tinfoilModels.length === 0 && (
          <p className="text-[10px] text-yellow-400 mt-1">
            No Tinfoil models loaded. Set the key under API Keys and press Refresh Available Models.
          </p>
        )}
      </div>

      {!isOllama && (
        <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 items-start">
          <div>
            <Label>Routing Mode</Label>
            <div className="flex rounded-lg overflow-hidden border border-gray-600 w-fit">
              <button
                className={`px-4 py-1.5 text-xs font-medium ${
                  isAutoRouting ? "bg-blue-600 text-white" : "bg-gray-700 text-gray-300"
                }`}
                onClick={() => setLocal((p) => ({ ...p, routing_mode: "auto" }))}
              >
                Auto
              </button>
              <button
                className={`px-4 py-1.5 text-xs font-medium ${
                  !isAutoRouting ? "bg-blue-600 text-white" : "bg-gray-700 text-gray-300"
                }`}
                onClick={() => setLocal((p) => ({ ...p, routing_mode: "manual" }))}
              >
                Manual
              </button>
            </div>
            <p className="text-[10px] text-gray-500 mt-1">
              {isAutoRouting
                ? "Auto-selects inside this provider by tier budget."
                : "Uses the fixed fast and mid models below."}
            </p>
          </div>
          <div>
            <Label>Fallback Provider</Label>
            <select
              className="input-cls"
              value={local.fallback_provider || ""}
              onChange={(e) => setLocal((p) => ({ ...p, fallback_provider: e.target.value }))}
            >
              <option value="">None</option>
              {providerList
                .filter((p) => p.id !== providerId)
                .map((p) => (
                  <option key={p.id} value={p.id}>
                    {p.label}{p.configured ? "" : " (no key)"}
                  </option>
                ))}
            </select>
            <p className="text-[10px] text-gray-500 mt-1">
              Used automatically if the primary provider errors or rate-limits
            </p>
          </div>
        </div>
      )}

      <RefreshModelsButton
        toast={toast}
        onRefreshed={() => {
          if (!isOllama) void loadRecommendations(providerId)
        }}
      />

      {!isOllama && isAutoRouting && (
        <div>
          <p className="text-[11px] text-gray-400 mb-2">
            Tier overrides for <span className="text-gray-200 font-medium">{providerList.find((p) => p.id === providerId)?.label || providerId}</span> — leave on Auto or pin a specific model
          </p>
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            {([
              ["model_trivial", "trivial", "Trivial", "UI nav, toggles"],
              ["model_simple", "simple", "Simple", "Select project, stop process"],
              ["model_complex", "complex", "Complex", "Create project, spawn agent"],
              ["model_reasoning", "reasoning", "Reasoning", "Explain, debug, compare"],
            ] as const).map(([key, tierKey, label, hint]) => {
              const rec = tierRecs[tierKey]
              const pinnedVal = activeOverrides[key] || ""
              return (
                <div key={key}>
                  <div className="flex items-center justify-between mb-1">
                    <span className="text-xs font-medium text-gray-300">{label}</span>
                    <span className={`text-[10px] ${pinnedVal ? "text-amber-400" : "text-gray-500"}`}>
                      {pinnedVal ? "Pinned" : "Auto"}
                    </span>
                  </div>
                  <ModelSelector
                    models={taskModels}
                    source={providerId}
                    value={pinnedVal}
                    onChange={(v) => setOverride(key, v)}
                    recommended={rec?.picks}
                    tierCriteria={rec?.criteria}
                    hideLabel
                    compact
                  />
                  <p className="text-[10px] text-gray-500 mt-1 truncate" title={`${hint}${rec?.criteria ? ` · ${rec.criteria}` : ""}`}>
                    {hint}{rec?.criteria ? ` · ${rec.criteria}` : ""}
                  </p>
                </div>
              )
            })}
          </div>
        </div>
      )}

      {!isOllama && !isAutoRouting && (
        <div className="grid grid-cols-2 gap-3">
          <div>
            <ModelSelector
              models={taskModels}
              source={providerId}
              value={local.model_fast}
              onChange={(v) => setLocal((p) => ({ ...p, model_fast: v }))}
              className=""
            />
            <p className="text-[10px] text-gray-500 mt-1">Fast — commands, short input</p>
          </div>
          <div>
            <ModelSelector
              models={taskModels}
              source={providerId}
              value={local.model_mid}
              onChange={(v) => setLocal((p) => ({ ...p, model_mid: v }))}
              className=""
            />
            <p className="text-[10px] text-gray-500 mt-1">Mid — conversations, longer</p>
          </div>
          <div>
            <Label>Word Threshold</Label>
            <input
              type="number" className="input-cls" min={1} max={50}
              value={local.word_threshold}
              onChange={(e) => setLocal((p) => ({ ...p, word_threshold: parseInt(e.target.value) || 12 }))}
            />
            <p className="text-[10px] text-gray-500 mt-1">Messages with fewer words use fast model</p>
          </div>
        </div>
      )}

      {!isOllama && (
        <div className="grid grid-cols-2 gap-3">
          <div>
            <Label>Max Tokens</Label>
            <input
              type="number" className="input-cls" min={100} max={2000} step={50}
              value={local.max_tokens}
              onChange={(e) => setLocal((p) => ({ ...p, max_tokens: parseInt(e.target.value) || 400 }))}
            />
          </div>
        </div>
      )}

      {!isOllama && (
        <div className="grid grid-cols-2 gap-3">
          <div>
            <label className="flex items-center gap-2 text-xs text-gray-400 cursor-pointer">
              <input
                type="checkbox"
                checked={local.compress_enabled}
                onChange={(e) => setLocal((p) => ({ ...p, compress_enabled: e.target.checked }))}
              />
              Prompt Compression <span className="text-gray-500">(LLMLingua-2)</span>
            </label>
            <p className="text-[10px] text-gray-500 mt-1">Compress dynamic context to reduce tokens</p>
          </div>
          <div>
            <Label>Compression Rate: {local.compress_rate}</Label>
            <input
              type="range" min={0.1} max={0.9} step={0.1}
              value={local.compress_rate}
              onChange={(e) => setLocal((p) => ({ ...p, compress_rate: parseFloat(e.target.value) }))}
              className="w-full"
              disabled={!local.compress_enabled}
            />
            <p className="text-[10px] text-gray-500">Lower = more aggressive (0.3 = keep 30%)</p>
          </div>
        </div>
      )}

      <div>
        <Label>Projects Base Path</Label>
        <input
          className="input-cls"
          value={local.projects_base_path}
          onChange={(e) => setLocal((p) => ({ ...p, projects_base_path: e.target.value }))}
          placeholder="~/projects"
        />
        <p className="text-[10px] text-gray-500 mt-1">Where new projects are created. ~ is your home folder.</p>
      </div>

      <div>
        <Label>Local Model (Ollama)</Label>
        <input
          className="input-cls font-mono"
          value={local.ollama_model}
          onChange={(e) => setLocal((p) => ({ ...p, ollama_model: e.target.value }))}
          placeholder="qwen3.5"
        />
        <p className="text-[10px] text-gray-500 mt-1">
          {isOllama
            ? "Used for all LLM tasks (orchestrator, process discovery, project analysis)"
            : "Used for process discovery and project analysis when no cloud key is set"}
        </p>
      </div>

      <div className="sticky bottom-0 -mx-1 px-1 py-2 bg-gray-900/95 backdrop-blur border-t border-gray-800 flex items-center justify-between gap-3">
        <span className="text-[11px] text-amber-400">
          {isDirty ? "Unsaved changes" : ""}
        </span>
        <button
          className="px-3 py-1.5 text-xs rounded bg-blue-600 hover:bg-blue-700 text-white disabled:opacity-50 disabled:cursor-not-allowed"
          onClick={save}
          disabled={missingFields}
        >
          Save Agent Config
        </button>
      </div>
    </div>
  )
}

// ─── Recipes ──────────────────────────────────────────────────────────

interface RecipeItem {
  id: string
  name: string
  description: string
  prompt_template: string
  model?: string
  tags: string[]
  builtin: boolean
}

export function RecipesSection({
  toast,
}: {
  toast: (msg: string, type?: "info" | "success" | "error" | "warning") => void
}) {
  const [recipes, setRecipes] = useState<RecipeItem[]>([])
  const [loading, setLoading] = useState(true)
  const [editingId, setEditingId] = useState<string | null>(null)
  const [showAdd, setShowAdd] = useState(false)

  const { models } = useModels()

  // Form state
  const [formName, setFormName] = useState("")
  const [formDesc, setFormDesc] = useState("")
  const [formTemplate, setFormTemplate] = useState("")
  const [formModel, setFormModel] = useState("")
  const [formTags, setFormTags] = useState("")

  const load = useCallback(async () => {
    setLoading(true)
    try {
      const data = await GET<RecipeItem[]>("/recipes")
      setRecipes(data || [])
    } catch { /* */ }
    setLoading(false)
  }, [])

  useMountEffect(() => { void load() })

  const resetForm = () => {
    setFormName("")
    setFormDesc("")
    setFormTemplate("")
    setFormModel("")
    setFormTags("")
    setShowAdd(false)
    setEditingId(null)
  }

  const startEdit = (r: RecipeItem) => {
    setEditingId(r.id)
    setFormName(r.name)
    setFormDesc(r.description)
    setFormTemplate(r.prompt_template)
    setFormModel(r.model || "")
    setFormTags((r.tags || []).join(", "))
    setShowAdd(false)
  }

  const startAdd = () => {
    resetForm()
    setShowAdd(true)
  }

  const saveNew = async () => {
    if (!formName.trim() || !formTemplate.trim()) {
      toast("Name and prompt template are required", "error")
      return
    }
    try {
      await POST("/recipes", {
        name: formName.trim(),
        description: formDesc.trim(),
        prompt_template: formTemplate.trim(),
        model: formModel || undefined,
        tags: formTags.split(",").map((t) => t.trim()).filter(Boolean),
      })
      toast("Recipe created", "success")
      resetForm()
      load()
    } catch {
      toast("Failed to create recipe", "error")
    }
  }

  const saveEdit = async () => {
    if (!editingId || !formName.trim() || !formTemplate.trim()) {
      toast("Name and prompt template are required", "error")
      return
    }
    try {
      await PATCH(`/recipes/${editingId}`, {
        name: formName.trim(),
        description: formDesc.trim(),
        prompt_template: formTemplate.trim(),
        model: formModel || null,
        tags: formTags.split(",").map((t) => t.trim()).filter(Boolean),
      })
      toast("Recipe updated", "success")
      resetForm()
      load()
    } catch {
      toast("Failed to update recipe", "error")
    }
  }

  const deleteRecipe = async (id: string) => {
    try {
      await DELETE(`/recipes/${id}`)
      toast("Recipe deleted", "success")
      if (editingId === id) resetForm()
      load()
    } catch {
      toast("Failed to delete recipe", "error")
    }
  }

  if (loading) return <p className="text-xs text-gray-500 animate-pulse">Loading...</p>

  const isEditing = editingId !== null
  const showForm = showAdd || isEditing

  return (
    <div className="space-y-3">
      <p className="text-[11px] text-gray-400">
        Recipes are reusable task templates. Built-in recipes are read-only. Add your own with custom prompt templates.
      </p>
      <p className="text-[11px] text-gray-500">
        Use placeholders: <code className="bg-gray-700 px-1 rounded">{"{project_name}"}</code>, <code className="bg-gray-700 px-1 rounded">{"{stack}"}</code>, <code className="bg-gray-700 px-1 rounded">{"{project_path}"}</code>
      </p>

      {/* Recipe list */}
      <div className="space-y-1">
        {recipes.map((r) => (
          <div
            key={r.id}
            className={`flex items-center justify-between bg-gray-700/50 rounded px-3 py-2 ${
              editingId === r.id ? "ring-1 ring-blue-500" : ""
            }`}
          >
            <div className="min-w-0 flex-1">
              <div className="flex items-center gap-2">
                <span className="text-xs font-medium text-gray-200 truncate">{r.name}</span>
                {r.builtin && (
                  <span className="px-1.5 py-0.5 text-[9px] rounded bg-gray-600 text-gray-300">Built-in</span>
                )}
              </div>
              <div className="text-[10px] text-gray-400 truncate">{r.description}</div>
              {r.model && (
                <span className="text-[9px] text-blue-400">{r.model}</span>
              )}
              {r.tags && r.tags.length > 0 && (
                <div className="flex gap-1 mt-1">
                  {r.tags.map((t) => (
                    <span key={t} className="px-1 py-0.5 text-[9px] rounded bg-gray-600/50 text-gray-400">{t}</span>
                  ))}
                </div>
              )}
            </div>
            <div className="flex gap-1 ml-2 flex-shrink-0">
              <button
                className="px-2 py-1 text-[10px] rounded bg-gray-600 hover:bg-gray-500 text-gray-200"
                onClick={() => startEdit(r)}
              >
                Edit
              </button>
              {!r.builtin && (
                <button
                  className="px-2 py-1 text-[10px] rounded bg-red-600/80 hover:bg-red-600 text-white"
                  onClick={() => deleteRecipe(r.id)}
                >
                  Delete
                </button>
              )}
            </div>
          </div>
        ))}
      </div>

      {/* Add / Edit form */}
      {showForm && (
        <div className="border border-gray-700 rounded p-3 bg-gray-900/60 space-y-2">
          <h4 className="text-xs font-medium text-gray-300">
            {isEditing ? "Edit Recipe" : "New Recipe"}
          </h4>
          <div>
            <Label>Name</Label>
            <input
              className="input-cls"
              value={formName}
              onChange={(e) => setFormName(e.target.value)}
              placeholder="My Recipe"
            />
          </div>
          <div>
            <Label>Description</Label>
            <input
              className="input-cls"
              value={formDesc}
              onChange={(e) => setFormDesc(e.target.value)}
              placeholder="What this recipe does"
            />
          </div>
          <div>
            <Label>Prompt Template</Label>
            <textarea
              className="input-cls min-h-[120px] font-mono text-[11px]"
              value={formTemplate}
              onChange={(e) => setFormTemplate(e.target.value)}
              placeholder="You are a senior engineer reviewing {project_name}..."
            />
          </div>
          <ModelSelector models={models} value={formModel} onChange={setFormModel} />
          <div>
            <Label>Tags <span className="text-gray-500">(comma-separated)</span></Label>
            <input
              className="input-cls"
              value={formTags}
              onChange={(e) => setFormTags(e.target.value)}
              placeholder="review, quality, security"
            />
          </div>
          <div className="flex gap-2 justify-end">
            <button
              className="px-3 py-1.5 text-xs rounded bg-gray-700 hover:bg-gray-600 text-gray-200"
              onClick={resetForm}
            >
              Cancel
            </button>
            <button
              className="px-3 py-1.5 text-xs rounded bg-blue-600 hover:bg-blue-700 text-white"
              onClick={isEditing ? saveEdit : saveNew}
            >
              {isEditing ? "Save Changes" : "Create Recipe"}
            </button>
          </div>
        </div>
      )}

      {!showForm && (
        <button
          className="px-3 py-1.5 text-xs rounded bg-blue-600 hover:bg-blue-700 text-white"
          onClick={startAdd}
        >
          + Add Recipe
        </button>
      )}
    </div>
  )
}

// ─── API Keys ─────────────────────────────────────────────────────────

const API_KEY_CATALOG: { name: string; group: string; usedFor: string }[] = [
  { name: "OPENROUTER_API_KEY", group: "Models", usedFor: "OpenRouter gateway used by the orchestrator" },
  { name: "TINFOIL_API_KEY", group: "Models", usedFor: "Tinfoil enclave inference and hosted-model goals" },
  { name: "OPENAI_API_KEY", group: "Models", usedFor: "OpenAI API and speech" },
  { name: "ANTHROPIC_API_KEY", group: "Models", usedFor: "Anthropic Claude API" },
  { name: "XAI_API_KEY", group: "Models", usedFor: "xAI Grok API" },
  { name: "GEMINI_API_KEY", group: "Models", usedFor: "Google Gemini API" },
  { name: "ELEVENLABS_API_KEY", group: "Voice", usedFor: "ElevenLabs text to speech" },
  { name: "DEEPGRAM_API_KEY", group: "Voice", usedFor: "Deepgram speech to text" },
  { name: "X_BEARER_TOKEN", group: "Reach me", usedFor: "X API bearer token" },
  { name: "TWITTER_BEARER_TOKEN", group: "Reach me", usedFor: "X API bearer token (alias)" },
  { name: "TELEGRAM_BOT_TOKEN", group: "Reach me", usedFor: "Telegram bot" },
  { name: "RDC_EMAIL_USER", group: "Reach me", usedFor: "Email channel username" },
  { name: "RDC_EMAIL_PASSWORD", group: "Reach me", usedFor: "Email channel password" },
  { name: "TWILIO_ACCOUNT_SID", group: "Reach me", usedFor: "Twilio account" },
  { name: "TWILIO_AUTH_TOKEN", group: "Reach me", usedFor: "Twilio auth token" },
  { name: "TWILIO_PHONE_NUMBER", group: "Reach me", usedFor: "Twilio phone number" },
  { name: "RDC_SECRET_KEY", group: "Server", usedFor: "Server signing key" },
]

function APIKeysSection({ secrets }: { secrets: string[] }) {
  const stored = Array.from(new Set(secrets || [])).sort()
  const known = new Map(API_KEY_CATALOG.map((entry) => [entry.name, entry]))
  const configured = stored.map((name) => ({
    name,
    usedFor: known.get(name)?.usedFor || "Stored in the vault",
    group: known.get(name)?.group || "Other",
  }))
  const missing = API_KEY_CATALOG.filter((entry) => !stored.includes(entry.name))
  const missingGroups = Array.from(new Set(missing.map((entry) => entry.group)))

  return (
    <div className="space-y-4">
      <div>
        <div className="text-[10px] uppercase tracking-wide text-gray-500 mb-2">
          Configured ({configured.length})
        </div>
        {configured.length === 0 ? (
          <p className="text-xs text-gray-500">No secrets stored in the vault.</p>
        ) : (
          <div className="space-y-2">
            {configured.map((entry) => (
              <div key={entry.name} className="bg-gray-700 rounded px-3 py-2">
                <div className="flex items-center justify-between gap-3">
                  <div className="font-mono text-xs break-all">{entry.name}</div>
                  <span className="text-[10px] text-gray-400 shrink-0">{"\u2022".repeat(8)}</span>
                </div>
                <div className="text-[10px] text-green-400 mt-0.5">Configured · {entry.group}</div>
                <div className="text-[10px] text-gray-400">{entry.usedFor}</div>
              </div>
            ))}
          </div>
        )}
      </div>

      {missingGroups.map((group) => (
        <div key={group}>
          <div className="text-[10px] uppercase tracking-wide text-gray-500 mb-2">
            {group} — not set
          </div>
          <div className="space-y-2">
            {missing.filter((entry) => entry.group === group).map((entry) => (
              <div key={entry.name} className="bg-gray-800 border border-gray-700 rounded px-3 py-2">
                <div className="font-mono text-xs break-all text-gray-300">{entry.name}</div>
                <div className="text-[10px] text-gray-500 mt-0.5">Not set · {entry.usedFor}</div>
              </div>
            ))}
          </div>
        </div>
      ))}

      <p className="text-[10px] text-gray-500">
        To add or update a key: <code className="bg-gray-700 px-1 rounded">rdc config set-secret KEY_NAME</code>
      </p>
    </div>
  )
}

// ─── Server Info ──────────────────────────────────────────────────────

function ServerInfoSection({ settings }: { settings: Record<string, string> }) {
  const [showRaw, setShowRaw] = useState(false)
  const hostname = typeof window !== "undefined" ? window.location.hostname : ""

  return (
    <div className="space-y-3">
      <div className="rounded border border-gray-600 bg-gray-800/60 p-3">
        <div className="text-[10px] uppercase tracking-wider text-gray-400">Role</div>
        <div className="text-sm font-semibold text-gray-100">HomeBase</div>
        <p className="mt-1 text-[11px] text-gray-400">
          This machine runs RDC and executes agent work. Paired phones and browsers are Nodes.
          {hostname ? ` Host: ${hostname}` : ""}
        </p>
      </div>
      <div className="grid grid-cols-3 gap-2">
        <div className="bg-gray-700 rounded p-2">
          <div className="text-[10px] text-gray-400">Version</div>
          <div className="text-xs font-mono">v2.0</div>
        </div>
        <div className="bg-gray-700 rounded p-2">
          <div className="text-[10px] text-gray-400">Database</div>
          <div className="text-xs font-mono">SQLite</div>
        </div>
        <div className="bg-gray-700 rounded p-2">
          <div className="text-[10px] text-gray-400">Settings</div>
          <div className="text-xs font-mono">{Object.keys(settings).length} keys</div>
        </div>
      </div>

      <button
        className="text-xs text-blue-400 hover:text-blue-300"
        onClick={() => setShowRaw(!showRaw)}
      >
        {showRaw ? "Hide" : "Show"} raw settings
      </button>
      {showRaw && (
        <pre className="bg-gray-900 rounded p-2 text-[10px] text-gray-300 overflow-auto max-h-48 font-mono">
          {JSON.stringify(settings, null, 2)}
        </pre>
      )}
    </div>
  )
}

// ─── Sessions ─────────────────────────────────────────────────────────

function SessionsSection({ toast }: { toast: (msg: string, type?: "info" | "success" | "error" | "warning") => void }) {
  const [sessions, setSessions] = useState<PairedSession[]>([])
  const [failed, setFailed] = useState(false)
  const [loading, setLoading] = useState(true)

  const load = useCallback(async () => {
    setFailed(false)
    setLoading(true)
    try {
      const data = await GET<PairedSession[]>("/auth/sessions")
      setSessions(data || [])
    } catch { setFailed(true) }
    setLoading(false)
  }, [])

  useMountEffect(() => { void load() })

  const revoke = async (id: string) => {
    try {
      await DELETE(`/auth/sessions/${id}`)
      toast("Session revoked", "success")
      load()
    } catch {
      toast("Failed to revoke", "error")
    }
  }

  if (loading) return <p className="text-xs text-gray-500 animate-pulse">Loading...</p>

  return (
    <div className="space-y-2">
      <PairInvitation onDone={load} />
      {failed && <div role="alert" className="text-sm">Could not load paired devices. <Button variant="utility" size="toolbar" onClick={load}>Retry</Button></div>}
      {!failed && sessions.length === 0 && <p className="text-center py-4 text-sm text-gray-400">No paired devices</p>}
      {sessions.map((s) => (
        <div key={s.id} className="flex items-center justify-between bg-gray-700 rounded px-3 py-2">
          <div className="min-w-0 flex-1">
            <div className="text-xs font-medium text-gray-200 truncate">
              {s.device_name || "Unknown Device"}
            </div>
            <div className="text-[10px] text-gray-400">
              {s.role} &middot; paired {new Date(s.created_at).toLocaleDateString()}
              {s.last_used_at && (
                <> &middot; last used {new Date(s.last_used_at).toLocaleDateString()}</>
              )}
            </div>
          </div>
          <button
            className="px-2 py-1 text-[10px] rounded bg-red-600 hover:bg-red-700 text-white flex-shrink-0 ml-2"
            onClick={() => {
              if (confirm(`Revoke access for ${s.device_name || "this device"}? It will need to pair again.`)) void revoke(s.id)
            }}
          >
            Revoke
          </button>
        </div>
      ))}
    </div>
  )
}

// ─── Caddy Proxy ─────────────────────────────────────────────────

interface CaddyStatus {
  enabled: boolean
  running: boolean
  available?: boolean
  base_domain?: string
  listen_port?: number
  routes: { process_id: string; subdomain: string; target_port: number; url: string }[]
}

interface CaddyConfigData {
  enabled: boolean
  base_domain: string
  rdc_domain: string
  admin_port: number
  listen_port: number
}

function CaddySection({ toast }: { toast: (msg: string, type?: "info" | "success" | "error" | "warning") => void }) {
  const [status, setStatus] = useState<CaddyStatus | null>(null)
  const [cfg, setCfg] = useState<CaddyConfigData | null>(null)
  const [loading, setLoading] = useState(true)
  const [restartingCaddy, setRestartingCaddy] = useState(false)

  const load = useCallback(async () => {
    setLoading(true)
    try {
      const [statusData, cfgData] = await Promise.all([
        GET<CaddyStatus>("/caddy/status"),
        GET<{ config: CaddyConfigData }>("/config/caddy"),
      ])
      setStatus(statusData || null)
      if (cfgData) setCfg(cfgData.config)
    } catch { /* */ }
    setLoading(false)
  }, [])

  useMountEffect(() => { load() })

  const save = async (patch: Partial<CaddyConfigData>) => {
    try {
      const result = await PATCH<{ config: CaddyConfigData }>("/config/caddy", patch)
      if (result) setCfg(result.config)
      toast("Saved", "success")
    } catch {
      toast("Failed to save", "error")
    }
  }

  const restartCaddy = async () => {
    setRestartingCaddy(true)
    try {
      await POST("/caddy/restart")
      toast("Caddy restarted", "success")
      await load()
    } catch (err) {
      toast(`Failed to restart Caddy: ${extractApiError(err, "unknown error")}`, "error")
    } finally {
      setRestartingCaddy(false)
    }
  }

  const restartServer = async () => {
    try {
      await POST("/admin/restart")
      toast("Server restarting...", "info")
    } catch (err) {
      toast(`Failed to restart server: ${extractApiError(err, "unknown error")}`, "error")
    }
  }

  if (loading) return <p className="text-xs text-gray-500 animate-pulse">Loading...</p>
  if (!cfg) return <p className="text-xs text-gray-500">Failed to load Caddy config</p>

  return (
    <div className="space-y-4">
      <p className="text-[11px] text-gray-400">
        Preview hostnames for running actions. Caddy serves them on your base domain.
      </p>
      {/* Enable toggle */}
      <label className="flex items-center gap-2 text-xs cursor-pointer">
        <input
          type="checkbox"
          checked={cfg.enabled}
          onChange={(e) => {
            const enabled = e.target.checked
            setCfg((p) => p && ({ ...p, enabled }))
            save({ enabled })
          }}
        />
        <span>Enabled</span>
        <span className={`text-[10px] ml-auto ${cfg.enabled ? (status?.running ? "text-green-400" : "text-red-400") : "text-yellow-400"}`}>
          {cfg.enabled ? (status?.running ? "Running" : "Enabled (not running)") : "Disabled"}
        </span>
      </label>

      {/* Config fields */}
      <div className="grid grid-cols-2 gap-3">
        <div>
          <Label>Preview Domain</Label>
          <input
            className="input-cls font-mono"
            value={cfg.base_domain}
            onChange={(e) => setCfg((p) => p && ({ ...p, base_domain: e.target.value }))}
            onBlur={() => save({ base_domain: cfg.base_domain })}
            placeholder="preview.example.com"
          />
          <p className="text-[10px] text-gray-500 mt-1">Subdomains: {"{name}"}.{cfg.base_domain}</p>
        </div>
        <div>
          <Label>RDC Domain</Label>
          <input
            className="input-cls font-mono"
            value={cfg.rdc_domain}
            onChange={(e) => setCfg((p) => p && ({ ...p, rdc_domain: e.target.value }))}
            onBlur={() => save({ rdc_domain: cfg.rdc_domain })}
            placeholder="rdc.example.com"
          />
          <p className="text-[10px] text-gray-500 mt-1">Routes to RDC dashboard</p>
        </div>
        <div>
          <Label>Listen Port</Label>
          <input
            type="number" className="input-cls font-mono" min={1} max={65535}
            value={cfg.listen_port}
            onChange={(e) => setCfg((p) => p && ({ ...p, listen_port: parseInt(e.target.value) || 8888 }))}
            onBlur={() => save({ listen_port: cfg.listen_port })}
          />
          <p className="text-[10px] text-gray-500 mt-1">Caddy HTTP listener</p>
        </div>
        <div>
          <Label>Admin Port</Label>
          <input
            type="number" className="input-cls font-mono" min={1} max={65535}
            value={cfg.admin_port}
            onChange={(e) => setCfg((p) => p && ({ ...p, admin_port: parseInt(e.target.value) || 2019 }))}
            onBlur={() => save({ admin_port: cfg.admin_port })}
          />
          <p className="text-[10px] text-gray-500 mt-1">Caddy admin API</p>
        </div>
      </div>

      {/* Runtime status + routes (only when enabled) */}
      {cfg.enabled && status && (
        <>
          <div className="border-t border-gray-700 pt-3">
            <h4 className="text-xs font-medium text-gray-300 mb-2">Active Routes ({status.routes.length})</h4>
            {status.routes.length === 0 ? (
              <p className="text-[10px] text-gray-500">No active routes — start a process with a port</p>
            ) : (
              <div className="space-y-1">
                {status.routes.map((r) => (
                  <div key={r.process_id} className="flex items-center justify-between bg-gray-700 rounded px-3 py-1.5">
                    <div className="min-w-0 flex-1">
                      <a href={r.url} target="_blank" rel="noopener noreferrer" className="text-xs text-blue-400 hover:text-blue-300 truncate block">
                        {r.subdomain}.{status.base_domain}
                      </a>
                    </div>
                    <span className="text-[10px] text-gray-400 ml-2 flex-shrink-0">:{r.target_port}</span>
                  </div>
                ))}
              </div>
            )}
          </div>

        </>
      )}

      <p className="text-[10px] text-gray-500">
        {cfg.enabled
          ? "Changes require a server restart to take effect."
          : "Enable Caddy and restart the server to start the reverse proxy."
        } Caddy binary is auto-downloaded to <code className="bg-gray-700 px-1 rounded">~/.rdc/bin/</code> if not in PATH.
      </p>

      <div className="flex items-center justify-end gap-2">
        {cfg.enabled && (
          <button
            className="px-3 py-1.5 text-xs rounded bg-blue-600 hover:bg-blue-700 disabled:opacity-50 text-white"
            disabled={restartingCaddy}
            onClick={restartCaddy}
          >
            {restartingCaddy ? "Restarting Caddy..." : "Restart Caddy"}
          </button>
        )}
        <button
          className="px-3 py-1.5 text-xs rounded bg-yellow-600 hover:bg-yellow-700 text-white"
          onClick={restartServer}
        >
          Restart Server to Apply
        </button>
      </div>
    </div>
  )
}

// ─── Shared ───────────────────────────────────────────────────────────

function RefreshModelsButton({
  toast,
  onRefreshed,
}: {
  toast: (msg: string, type?: "info" | "success" | "error" | "warning") => void
  onRefreshed?: () => void
}) {
  const [refreshing, setRefreshing] = useState(false)

  const handleRefresh = async () => {
    setRefreshing(true)
    try {
      const models = await fetchModels(true)
      onRefreshed?.()
      toast(`Refreshed ${models.length} models`, "success")
    } catch {
      toast("Failed to refresh models", "error")
    } finally {
      setRefreshing(false)
    }
  }

  return (
    <div className="flex items-center gap-3">
      <button
        className="px-3 py-1.5 text-xs rounded bg-gray-700 hover:bg-gray-600 text-gray-200 disabled:opacity-50"
        onClick={handleRefresh}
        disabled={refreshing}
      >
        {refreshing ? "Refreshing..." : "Refresh Available Models"}
      </button>
      <span className="text-[10px] text-gray-500">
        Fetches the latest models from OpenRouter, Tinfoil, and local Ollama
      </span>
    </div>
  )
}

function Label({ children }: { children: React.ReactNode }) {
  return <label className="block text-xs text-gray-400 mb-1">{children}</label>
}

// ── Email Channel Setup ──

interface EmailCfg {
  enabled: boolean
  imap_host: string
  imap_port: number
  smtp_host: string
  smtp_port: number
  username: string
  from_address: string
  poll_interval: number
  allowed_senders: string[]
  max_attachment_size_mb: number
  default_project: string
  auto_close_hours: number
  has_password: boolean
}

const EMAIL_PRESETS: Record<string, Partial<EmailCfg>> = {
  protonmail: { imap_host: "127.0.0.1", imap_port: 1143, smtp_host: "127.0.0.1", smtp_port: 1025 },
  gmail: { imap_host: "imap.gmail.com", imap_port: 993, smtp_host: "smtp.gmail.com", smtp_port: 587 },
  outlook: { imap_host: "outlook.office365.com", imap_port: 993, smtp_host: "smtp.office365.com", smtp_port: 587 },
  custom: {},
}

function EmailSection({ toast }: { toast: (msg: string, level: "info" | "success" | "warning" | "error") => void }) {
  const [cfg, setCfg] = useState<EmailCfg | null>(null)
  const [password, setPassword] = useState("")
  const [saving, setSaving] = useState(false)
  const [preset, setPreset] = useState("custom")

  const [failed, setFailed] = useState(false)
  const load = async () => {
    setFailed(false)
    try {
      setCfg(await GET<EmailCfg>("/channels/email/config"))
    } catch {
      setFailed(true)
    }
  }
  useMountEffect(() => { void load() })

  const update = (patch: Partial<EmailCfg>) => setCfg((prev) => prev ? { ...prev, ...patch } : prev)

  const applyPreset = (key: string) => {
    setPreset(key)
    const p = EMAIL_PRESETS[key]
    if (p) update(p)
  }

  const save = async () => {
    if (!cfg) return
    setSaving(true)
    try {
      await POST("/channels/email/config", {
        ...cfg,
        ...(password ? { password } : {}),
      })
      toast("Email config saved. Restart server to apply.", "success")
      setPassword("")
    } catch {
      toast("Failed to save", "error")
    }
    setSaving(false)
  }

  if (failed) return <div role="alert" className="text-sm">Could not load email settings. <Button size="toolbar" variant="utility" onClick={load}>Retry</Button></div>
  if (!cfg) return <div className="text-xs text-gray-500">Loading...</div>

  return (
    <div className="space-y-4">
      <p className="text-[11px] text-gray-400">
        Configure email channel to send/receive messages from your orchestrator via email.
        Passwords are stored in the encrypted vault, not in config files.
      </p>

      {/* Enable + Provider preset */}
      <div className="flex items-center gap-4">
        <label className="flex items-center gap-2 text-xs">
          <input type="checkbox" checked={cfg.enabled} onChange={(e) => update({ enabled: e.target.checked })} />
          Enable Email Channel
        </label>
        <select
          className="bg-gray-800 border border-gray-700 rounded px-2 py-1 text-xs text-gray-300"
          value={preset}
          onChange={(e) => applyPreset(e.target.value)}
        >
          <option value="custom">Custom</option>
          <option value="protonmail">ProtonMail (Bridge)</option>
          <option value="gmail">Gmail</option>
          <option value="outlook">Outlook/365</option>
        </select>
      </div>

      {preset === "protonmail" && (
        <p className="text-[10px] text-yellow-400 bg-yellow-900/20 rounded px-2 py-1">
          ProtonMail requires Proton Bridge running locally. Install from proton.me/mail/bridge.
          Use the Bridge password (not your Proton password).
        </p>
      )}
      {preset === "gmail" && (
        <p className="text-[10px] text-yellow-400 bg-yellow-900/20 rounded px-2 py-1">
          Gmail requires an App Password (2FA must be enabled). Generate at myaccount.google.com → Security → App passwords.
        </p>
      )}

      {/* Credentials */}
      <div className="grid grid-cols-2 gap-3">
        <div>
          <Label>Email Address</Label>
          <input className="w-full bg-gray-800 border border-gray-700 rounded px-2 py-1 text-xs text-gray-200"
            value={cfg.username} onChange={(e) => update({ username: e.target.value, from_address: e.target.value })}
            placeholder="you@example.com" />
        </div>
        <div>
          <Label>Password {cfg.has_password && <span className="text-green-400">(set)</span>}</Label>
          <input className="w-full bg-gray-800 border border-gray-700 rounded px-2 py-1 text-xs text-gray-200"
            type="password" value={password} onChange={(e) => setPassword(e.target.value)}
            placeholder={cfg.has_password ? "••••••• (leave blank to keep)" : "App password or Bridge password"} />
        </div>
      </div>

      {/* Server settings */}
      <div className="grid grid-cols-4 gap-3">
        <div>
          <Label>IMAP Host</Label>
          <input className="w-full bg-gray-800 border border-gray-700 rounded px-2 py-1 text-xs text-gray-200 font-mono"
            value={cfg.imap_host} onChange={(e) => update({ imap_host: e.target.value })} />
        </div>
        <div>
          <Label>IMAP Port</Label>
          <input className="w-full bg-gray-800 border border-gray-700 rounded px-2 py-1 text-xs text-gray-200 font-mono"
            type="number" value={cfg.imap_port} onChange={(e) => update({ imap_port: Number(e.target.value) })} />
        </div>
        <div>
          <Label>SMTP Host</Label>
          <input className="w-full bg-gray-800 border border-gray-700 rounded px-2 py-1 text-xs text-gray-200 font-mono"
            value={cfg.smtp_host} onChange={(e) => update({ smtp_host: e.target.value })} />
        </div>
        <div>
          <Label>SMTP Port</Label>
          <input className="w-full bg-gray-800 border border-gray-700 rounded px-2 py-1 text-xs text-gray-200 font-mono"
            type="number" value={cfg.smtp_port} onChange={(e) => update({ smtp_port: Number(e.target.value) })} />
        </div>
      </div>

      {/* Security + behavior */}
      <div className="grid grid-cols-2 gap-3">
        <div>
          <Label>Allowed Senders (one per line, empty = all)</Label>
          <textarea className="w-full bg-gray-800 border border-gray-700 rounded px-2 py-1 text-xs text-gray-200 font-mono h-16 resize-y"
            value={cfg.allowed_senders.join("\n")}
            onChange={(e) => update({ allowed_senders: e.target.value.split("\n").map((s) => s.trim()).filter(Boolean) })}
            placeholder="user@example.com" />
        </div>
        <div className="space-y-2">
          <div>
            <Label>Poll Interval (seconds)</Label>
            <input className="w-full bg-gray-800 border border-gray-700 rounded px-2 py-1 text-xs text-gray-200"
              type="number" value={cfg.poll_interval} onChange={(e) => update({ poll_interval: Number(e.target.value) })} />
          </div>
          <div>
            <Label>Default Project</Label>
            <input className="w-full bg-gray-800 border border-gray-700 rounded px-2 py-1 text-xs text-gray-200"
              value={cfg.default_project} onChange={(e) => update({ default_project: e.target.value })}
              placeholder="general" />
          </div>
        </div>
      </div>

      <Button variant="action" size="toolbar" onClick={save} disabled={saving}>
        {saving ? "Saving…" : "Save changes"}
      </Button>
    </div>
  )
}
