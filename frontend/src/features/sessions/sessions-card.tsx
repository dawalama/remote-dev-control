import { Button } from "@/components/ui/button"
import { useState, useCallback, useRef } from "react"
import { useChannelStore } from "@/stores/channel-store"
import { useTerminalStore } from "@/stores/terminal-store"
import { api, GET, PATCH, POST } from "@/lib/api"
import { useUIStore } from "@/stores/ui-store"
import { useProjectStore } from "@/stores/project-store"
import { useStateStore } from "@/stores/state-store"
import { useMountEffect } from "@/hooks/use-mount-effect"
import type { Action } from "@/types"
import { isCollectionVisible } from "@/components/collection-picker"
import { loopStatusLabel, type SessionLoopState } from "./loop-status"
import { WelcomeOnboarding } from "./welcome-onboarding"

export type { SessionLoopState }

export const SESSION_STATUS = {
  PROPOSED: "proposed",
  PENDING: "pending",
  RUNNING: "running",
  WAITING: "waiting",
  VERIFYING: "verifying",
  DONE: "done",
  COMPLETED: "completed",
  FAILED: "failed",
  CANCELLED: "cancelled",
} as const

export type SessionStatusValue = (typeof SESSION_STATUS)[keyof typeof SESSION_STATUS]

export type AttentionState = "needs_attention" | "running" | "staged" | "accepted" | "closed"

export function getSessionAttentionState(status: string): AttentionState {
  if (status === "waiting" || status === "verifying" || status === "failed") {
    return "needs_attention"
  }
  if (status === "pending" || status === "running") {
    return "running"
  }
  if (status === "proposed") {
    return "staged"
  }
  if (status === "completed") {
    return "accepted"
  }
  return "closed"
}



export interface AgentWorkerInfo {
  id: string
  name: string
  channel_id: string
  project: string
  provider: string
  status: "idle" | "working" | "waiting" | "stopped"
  current_session_id?: string | null
  last_session_id?: string | null
  terminal_id?: string | null
  worktree_path?: string | null
  worktree_branch?: string | null
  context_mode: "warm" | "fresh"
  auto_drain: boolean
  sessions_completed: number
  turns_completed: number
}

export interface SessionInfo {
  id: string
  channel_id: string
  project: string
  terminal_ids: string[]
  task_id?: string | null
  parent_session_id?: string | null
  description: string
  goal?: string
  status: SessionStatusValue
  attention_state?: AttentionState
  collection_id?: string
  collection_role?: "unsorted" | "own" | "client"
  collection_name?: string
  agent_provider: string | null
  agent_id?: string | null
  agent_name?: string | null
  created_at: string
  updated_at: string
  completed_at: string | null
  output_summary: string | null
  acceptance_criteria?: string[]
  worktree_mode?: "isolated" | "direct" | "reuse"
  worktree_path?: string | null
  worktree_branch?: string | null
  discovered_from?: string | null
  handoff_brief?: string | null
  loop?: SessionLoopState | null
  recipe_id?: string | null
  recipe_name?: string | null
  recipe_icon?: string | null
  routing_profile?: string | null
  archived_at?: string | null
}

type RecipePill = { id: string; label: string; icon: string; hint: string; advisory?: boolean }

const RECIPE_PILLS_BY_KIND: Record<"code" | "writing" | "video" | "general", readonly RecipePill[]> = {
  code: [
    { id: "auto", label: "Auto", icon: "✦", hint: "Auto-pick approach from your goal" },
    { id: "bugfix", label: "Bugfix", icon: "🐞", hint: "Reproduce first → isolate root cause → regression test → minimal fix" },
    { id: "feature", label: "Feature", icon: "✨", hint: "Plan contract & boundaries → implement → verify" },
    { id: "refactor", label: "Refactor", icon: "🔧", hint: "Lock behavior with tests → incremental cleanup → verify zero drift" },
    { id: "design-plan", label: "Plan", icon: "🗺", hint: "Read-only architecture & tradeoff plan (1-click Execute Plan after)", advisory: true },
    { id: "code-review", label: "Review", icon: "🔍", hint: "Paranoid diff review for bugs, races, edge cases & security", advisory: true },
    { id: "code-audit", label: "Audit", icon: "🛡", hint: "Full 5-category scored security & reliability audit", advisory: true },
  ],
  writing: [
    { id: "auto", label: "Auto", icon: "✦", hint: "Auto-pick writing workflow from your goal" },
    { id: "write-draft", label: "Draft", icon: "✍️", hint: "Outline thesis & examples → write a clean, structured draft", advisory: true },
    { id: "write-edit", label: "Edit", icon: "✂️", hint: "Tighten clarity, flow, and structure while keeping your voice", advisory: true },
    { id: "write-research", label: "Research", icon: "📚", hint: "Synthesize notes, facts, counter-arguments, and outlines", advisory: true },
    { id: "write-repurpose", label: "Repurpose", icon: "🔁", hint: "Adapt a piece into newsletter, thread, or social variants", advisory: true },
  ],
  video: [
    { id: "auto", label: "Auto", icon: "✦", hint: "Auto-pick video workflow from your goal" },
    { id: "video-script", label: "Script", icon: "🎬", hint: "Hook-first script with spoken lines, pacing, and visual cues", advisory: true },
    { id: "video-produce", label: "Produce", icon: "🎞️", hint: "Assemble cuts, captions, audio, or renders without touching raw footage" },
    { id: "video-review", label: "Review", icon: "👁️", hint: "Critique hook, pacing, captions, and title/thumbnail angle", advisory: true },
  ],
  general: [
    { id: "auto", label: "Auto", icon: "✦", hint: "Auto-pick workflow from your goal" },
    { id: "general-task", label: "Task", icon: "⚡", hint: "Execute a bounded workspace task cleanly and summarize deliverables", advisory: true },
    { id: "design-plan", label: "Plan", icon: "🗺", hint: "Compare options, tradeoffs, and concrete next steps", advisory: true },
    { id: "write-research", label: "Research", icon: "📚", hint: "Synthesize notes, facts, and decision-ready briefs", advisory: true },
  ],
}

const ROUTING_PROFILES = [
  { id: "balanced", label: "⚖ Balanced", title: "Balanced routing: reasoning plans/escalates/reviews, coding implements" },
  { id: "max_quality", label: "🧠 Max Quality", title: "Reasoning tier across all phases" },
  { id: "fast", label: "⚡ Fast", title: "Fast/local tier for quick low-cost tasks" },
] as const

function guessRecipeLabel(goal: string, kind: "code" | "writing" | "video" | "general" = "code"): string {
  const text = goal.trim()
  if (kind === "writing") {
    if (!text) return "Draft"
    if (/\b(repurpose|thread|linkedin|twitter|newsletter|adapt|social|summary)\b/i.test(text)) return "Repurpose"
    if (/\b(edit|proofread|tighten|polish|rewrite|cut|revise|tone|copyedit)\b/i.test(text)) return "Edit"
    if (/\b(research|outline|fact[- ]?check|sources|notes|brief|synthesize)\b/i.test(text)) return "Research"
    return "Draft"
  }
  if (kind === "video") {
    if (!text) return "Script"
    if (/\b(review|critique|feedback|thumbnail|title|pacing)\b/i.test(text)) return "Review"
    if (/\b(cut|render|ffmpeg|caption|subtitle|srt|audio|trim|export|clip|remotion|assemble)\b/i.test(text)) return "Produce"
    return "Script"
  }
  if (kind === "general") {
    if (!text) return "Task"
    if (/\b(research|analyze|compare|summarize|notes|brief)\b/i.test(text)) return "Research"
    if (/\b(plan|roadmap|strategy|options|tradeoff|approach)\b/i.test(text)) return "Plan"
    return "Task"
  }
  if (!text) return "Feature"
  if (/\b(security audit|code audit|pentest|vulnerability scan)\b/i.test(text)) return "Audit"
  if (/\b(review|audit diff|check pr|inspect diff)\b/i.test(text)) return "Review"
  if (
    /^(explain|summarize|describe|how does|why does|what is|compare|check if|did we|have we)\b/i.test(text) &&
    !/\b(fix|add|implement|build|apply|update|refactor|create|change|write|migrate)\b/i.test(text)
  ) {
    return "Review"
  }
  if (/\b(plan|design|architect|spike|tradeoff|trade-off|how should we|approach|assumptions)\b/i.test(text)) return "Plan"
  if (/\b(fix|bug|broken|crash|error|exception|failing|regression|flaky|timeout|debug)\b/i.test(text)) return "Bugfix"
  if (/\b(refactor|clean ?up|simplify|extract|deduplicate|rename|decouple|migrate)\b/i.test(text)) return "Refactor"
  return "Feature"
}

export interface GoalCard {
  id: string
  goal: string
  project: string
  channel_id: string
  collection_id?: string
  collection_role?: "unsorted" | "own" | "client"
  collection_name?: string
  acceptance_criteria?: string[]
  attention_state: AttentionState
  latestSession: SessionInfo
  sessions: SessionInfo[]
  runsCount: number
}

export function groupSessionsIntoGoalCards(sessions: SessionInfo[]): GoalCard[] {
  const sorted = [...sessions].sort(
    (a, b) => new Date(a.created_at).getTime() - new Date(b.created_at).getTime()
  )

  const groups = new Map<string, SessionInfo[]>()

  for (const session of sorted) {
    let groupKey = ""
    if (session.task_id) {
      groupKey = `task:${session.task_id}`
    } else if (session.parent_session_id) {
      for (const [k, sessList] of groups.entries()) {
        if (sessList.some((s) => s.id === session.parent_session_id)) {
          groupKey = k
          break
        }
      }
    }

    if (!groupKey) {
      const normGoal = (session.goal || session.description || "").trim().toLowerCase()
      groupKey = `goal:${session.channel_id}:::${session.project}:::${normGoal}`
    }

    const list = groups.get(groupKey) || []
    list.push(session)
    groups.set(groupKey, list)
  }

  const cards: GoalCard[] = []
  for (const [key, sessList] of groups.entries()) {
    sessList.sort((a, b) => new Date(a.created_at).getTime() - new Date(b.created_at).getTime())
    const latest = sessList[sessList.length - 1]

    const hasNeedsAttention = sessList.some(
      (s) => getSessionAttentionState(s.status) === "needs_attention"
    )
    const hasRunning = sessList.some(
      (s) => getSessionAttentionState(s.status) === "running"
    )

    let cardAttention: AttentionState
    if (hasNeedsAttention) {
      cardAttention = "needs_attention"
    } else if (hasRunning) {
      cardAttention = "running"
    } else {
      cardAttention = getSessionAttentionState(latest.status)
    }

    cards.push({
      id: key,
      goal: latest.goal || latest.description,
      project: latest.project,
      channel_id: latest.channel_id,
      collection_id: latest.collection_id,
      collection_role: latest.collection_role,
      collection_name: latest.collection_name,
      acceptance_criteria: latest.acceptance_criteria,
      attention_state: cardAttention,
      latestSession: latest,
      sessions: sessList,
      runsCount: sessList.length,
    })
  }

  cards.sort(
    (a, b) =>
      new Date(b.latestSession.updated_at || b.latestSession.created_at).getTime() -
      new Date(a.latestSession.updated_at || a.latestSession.created_at).getTime()
  )

  return cards
}

function ActionLinkChip({ action }: { action: Action }) {
  const url = action.preview_url || (action.port ? `http://localhost:${action.port}` : null)
  if (!url) return null
  return (
    <a
      href={url}
      target="_blank"
      rel="noopener noreferrer"
      className="inline-flex items-center gap-1.5 rounded-full border border-emerald-500/30 bg-emerald-500/10 px-2.5 py-0.5 text-[11px] font-medium text-emerald-300 hover:bg-emerald-500/20 hover:text-emerald-200 transition-colors"
      title={`Open ${action.name || action.id} (${url}) in new tab`}
    >
      <span className="h-1.5 w-1.5 rounded-full bg-emerald-400 animate-pulse flex-shrink-0" />
      <span className="truncate max-w-[140px]">{action.name || action.id}</span>
      <span className="text-[10px] text-emerald-400/70 font-mono flex-shrink-0">
        {action.preview_url ? action.preview_url.replace(/^https?:\/\//, "") : `:${action.port}`}
      </span>
      <span className="text-[10px] flex-shrink-0">↗</span>
    </a>
  )
}

interface ProjectGitInfo {
  is_git: boolean
  current_branch: string
  branches: string[]
  worktrees?: Array<{ path: string; branch?: string }>
}

export function SessionsCard({
  onOpenTerminal,
}: {
  onOpenTerminal?: (terminalId: string) => void
  scope?: "workstream" | "all"
}) {
  const activeChannelId = useChannelStore((s) => s.activeChannelId)
  const selectChannel = useChannelStore((s) => s.selectChannel)
  const channels = useChannelStore((s) => s.channels)
  const collections = useProjectStore((s) => s.collections)
  const currentCollection = useProjectStore((s) => s.currentCollection)
  const projects = useProjectStore((s) => s.projects)
  const allActions = useStateStore((s) => s.actions)
  const openSessionFromHub = useUIStore((s) => s.openSessionFromHub)
  const toast = useUIStore((s) => s.toast)
  const setNeedsAttentionCount = useUIStore((s) => s.setNeedsAttentionCount)
  const layout = useUIStore((s) => s.layout)
  const isMobileLayout = layout === "mobile"
  const [board, setBoard] = useState(() => localStorage.getItem("rdc_goals_view") === "board")
  const view = {
    board: !isMobileLayout && board,
    change: isMobileLayout ? undefined : (next: boolean) => {
      setBoard(next)
      localStorage.setItem("rdc_goals_view", next ? "board" : "stream")
    },
  }

  // System vs Focused Workstream Mode
  const activeChannel = channels.find((channel) => channel.id === activeChannelId)
  const isSystemWorkstream = activeChannelId === "ch-system"

  // Focus & Filter controls (for #system Overview Mode)
  const groupBy = useUIStore((s) => s.sessionsHubGroupBy)
  const setGroupBy = useUIStore((s) => s.setSessionsHubGroupBy)

  const [sessions, setSessions] = useState<SessionInfo[]>([])
  const [loading, setLoading] = useState(false)
  const [showOptions, setShowOptions] = useState(false)
  const [showClosed, setShowClosed] = useState(false)
  const [showArchived, setShowArchived] = useState(false)
  const [creating, setCreating] = useState(false)
  const [startingSessionId, setStartingSessionId] = useState<string | null>(null)
  const [archivingId, setArchivingId] = useState<string | null>(null)
  const [archivingAll, setArchivingAll] = useState(false)
  const [chosenFiles, setChosenFiles] = useState<File[]>([])
  const fileInputRef = useRef<HTMLInputElement>(null)

  const [projectGitMap, setProjectGitMap] = useState<Record<string, ProjectGitInfo>>({})
  const [draft, setDraft] = useState({
    project: "",
    goal: "",
    criteria: "",
    provider: "orchestrated",
    worktreeMode: "isolated" as "isolated" | "direct",
    branchOption: "auto" as "auto" | "existing" | "new",
    selectedBranch: "",
    newBranchName: "",
    maxRounds: "auto" as "auto" | 1 | 3 | 5,
    verificationCommand: "",
    recipeId: "auto" as string,
    routingProfile: "balanced" as "balanced" | "max_quality" | "fast",
  })
  const [providerOptions, setProviderOptions] = useState<Array<{ id: string; label: string; ready?: boolean }>>([
    { id: "codex", label: "Codex CLI" },
    { id: "claude", label: "Claude Code" },
    { id: "cursor", label: "Cursor Agent" },
    { id: "diagnostic", label: "Diagnostic (no writes)" },
  ])

  // Multi-project support for workstream
  const workstreamProjects = activeChannel?.project_names ?? []
  const availableProjects = workstreamProjects.length > 0
    ? projects.filter((p) => workstreamProjects.includes(p.name))
    : projects
  const selectedProject = draft.project || availableProjects[0]?.name || (projects[0]?.name ?? "")
  const selectedProjectObj =
    availableProjects.find((p) => p.name === selectedProject) ??
    projects.find((p) => p.name === selectedProject)
  const projectKind = selectedProjectObj?.kind || "code"
  const recipePills = RECIPE_PILLS_BY_KIND[projectKind] ?? RECIPE_PILLS_BY_KIND.code
  const effectiveRecipeId = recipePills.some((r) => r.id === draft.recipeId) ? draft.recipeId : "auto"

  const fetchGitBranches = useCallback(async (projectName: string) => {
    if (!projectName) return
    try {
      const res = await GET<ProjectGitInfo>(`/projects/${encodeURIComponent(projectName)}/branches`)
      if (res) {
        setProjectGitMap((prev) => ({ ...prev, [projectName]: res }))
        if (res.current_branch) {
          setDraft((prev) => ({
            ...prev,
            selectedBranch: prev.selectedBranch || res.current_branch,
          }))
        }
      }
    } catch {
      /* ignore */
    }
  }, [])

  const load = useCallback(async () => {
    setLoading(true)
    try {
      const data = await GET<SessionInfo[]>("/sessions")
      const list = Array.isArray(data) ? data : []
      setSessions(list)
      const cards = groupSessionsIntoGoalCards(list)
      const attnCount = cards.filter(
        (c) => !c.latestSession.archived_at && c.attention_state === "needs_attention"
      ).length
      setNeedsAttentionCount(attnCount)
    } catch {
      /* ignore */
    } finally {
      setLoading(false)
    }
  }, [setNeedsAttentionCount])

  const loadRef = useRef(load)
  loadRef.current = load

  useMountEffect(() => {
    load()
    void useProjectStore.getState().loadCollections()
    void GET<{ providers: Array<{ id: string; label: string; ready: boolean }> }>("/settings/agent-providers")
      .then((res) => {
        if (res?.providers?.length) setProviderOptions(res.providers)
      })
      .catch(() => {})
    if (selectedProject) {
      void fetchGitBranches(selectedProject)
    }
  })

  useMountEffect(() => {
    const interval = window.setInterval(() => {
      if (typeof document !== "undefined" && document.visibilityState === "hidden") return
      void loadRef.current()
    }, 5000)
    const onVisibility = () => {
      if (document.visibilityState === "visible") void loadRef.current()
    }
    document.addEventListener("visibilitychange", onVisibility)
    return () => {
      window.clearInterval(interval)
      document.removeEventListener("visibilitychange", onVisibility)
    }
  })

  const stagedProviderRef = useRef<Record<string, string>>({})
  const startingSessionRef = useRef<string | null>(null)

  const assignStagedAgent = async (sessionId: string, provider: string) => {
    stagedProviderRef.current[sessionId] = provider
    setSessions((prev) => prev.map((session) => (
      session.id === sessionId ? { ...session, agent_provider: provider } : session
    )))
    try {
      await PATCH(`/sessions/${sessionId}/agent`, { provider })
    } catch (err) {
      if (startingSessionRef.current === sessionId) return
      delete stagedProviderRef.current[sessionId]
      const msg = err instanceof Error ? err.message : String(err || "")
      const detail = msg.match(/"detail"\s*:\s*"([^"]+)"/)?.[1] || msg.replace(/^API \d+:\s*/, "") || "Could not change agent"
      toast(detail, "error")
      await load()
    }
  }

  // Start a proposed (staged) session
  const startSession = async (sessionId: string) => {
    setStartingSessionId(sessionId)
    startingSessionRef.current = sessionId
    try {
      const provider = stagedProviderRef.current[sessionId]
      await POST(`/sessions/${sessionId}/start`, provider ? { provider } : undefined)
      toast("Session launched into execution", "success")
      await load()
      openSessionFromHub(sessionId)
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err || "")
      const detail = msg.match(/"detail"\s*:\s*"([^"]+)"/)?.[1] || msg.replace(/^API \d+:\s*/, "") || "Could not start session"
      toast(detail, "error")
    } finally {
      if (startingSessionRef.current === sessionId) startingSessionRef.current = null
      setStartingSessionId(null)
    }
  }

  // Create session (either staged or immediately started)
  const handleCreate = async (asStaged: boolean) => {
    const targetChannelId = activeChannelId || channels.find((c) => !c.archived_at)?.id
    if (!targetChannelId || !selectedProject || !draft.goal.trim()) return
    setCreating(true)
    try {
      const created = await POST<SessionInfo>("/sessions", {
        channel_id: targetChannelId,
        project: selectedProject,
        goal: draft.goal.trim(),
        acceptance_criteria: draft.criteria.split("\n").map((item) => item.trim()).filter(Boolean),
        provider: draft.provider,
        status: asStaged ? "proposed" : "pending",
        worktree_mode: projectKind !== "code" && draft.worktreeMode === "isolated" ? "direct" : draft.worktreeMode,
        worktree_branch:
          projectKind === "code" && draft.worktreeMode === "isolated"
            ? (draft.branchOption === "new"
                ? draft.newBranchName.trim() || undefined
                : draft.branchOption === "existing"
                ? draft.selectedBranch || undefined
                : undefined)
            : undefined,
        max_rounds: draft.maxRounds === "auto" ? undefined : draft.maxRounds,
        verification_command: draft.verificationCommand.trim() || undefined,
        recipe_id: effectiveRecipeId || undefined,
        routing_profile: draft.routingProfile,
      })

      // Step 8: Upload each chosen file as evidence on the session before starting
      if (chosenFiles.length > 0) {
        for (const file of chosenFiles) {
          try {
            const form = new FormData()
            form.append("file", file)
            form.append("note", `Attached at goal creation: ${file.name}`)
            await api(`/sessions/${created.id}/evidence/media`, { method: "POST", body: form })
          } catch {
            /* ignore individual upload error so session creation proceeds */
          }
        }
      }

      setChosenFiles([])
      setDraft((value) => ({ ...value, goal: "", criteria: "", branchOption: "auto", newBranchName: "" }))
      setShowOptions(false)

      if (!asStaged) {
        try {
          await POST(`/sessions/${created.id}/start`)
        } catch {
          /* start error handled in poll */
        }
      }
      toast(asStaged ? "Goal staged on board" : "Goal started", "success")
      await load()
      if (!asStaged) openSessionFromHub(created.id)
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err || "")
      const detail = msg.match(/"detail"\s*:\s*"([^"]+)"/)?.[1] || msg.replace(/^API \d+:\s*/, "") || "Could not create session"
      toast(detail, "error")
    } finally {
      setCreating(false)
    }
  }

  // Start a new follow-up run on an existing Goal Card
  const handleFollowupRun = async (card: GoalCard, files: File[] = []) => {
    setCreating(true)
    try {
      const taskId = card.id.startsWith("task:") ? card.id.replace(/^task:/, "") : undefined
      const created = await POST<SessionInfo>("/sessions", {
        channel_id: card.channel_id,
        project: card.project,
        goal: card.goal,
        status: "pending",
        task_id: taskId,
        parent_session_id: card.latestSession.id,
        provider: card.latestSession.agent_provider || undefined,
        worktree_mode: card.latestSession.worktree_mode === "isolated" || card.latestSession.worktree_path ? "reuse" : "direct",
        worktree_branch: card.latestSession.worktree_branch || undefined,
        max_rounds: card.latestSession.loop?.max_rounds ?? (draft.maxRounds === "auto" ? undefined : draft.maxRounds),
        verification_command: card.latestSession.loop?.verification_command || undefined,
      })
      if (files.length > 0) {
        for (const file of files) {
          try {
            const form = new FormData()
            form.append("file", file)
            form.append("note", `Attached at follow-up run: ${file.name}`)
            await api(`/sessions/${created.id}/evidence/media`, { method: "POST", body: form })
          } catch { /* ignore */ }
        }
      }
      try {
        await POST(`/sessions/${created.id}/start`)
      } catch {
        /* ignore */
      }
      toast(`Follow-up Run #${card.runsCount + 1} launched`, "success")
      await load()
      openSessionFromHub(created.id)
    } catch {
      toast("Could not launch follow-up run", "error")
    } finally {
      setCreating(false)
    }
  }

  const handleArchiveCard = async (card: GoalCard) => {
    setArchivingId(card.latestSession.id)
    try {
      await POST(`/sessions/${card.latestSession.id}/archive`, {
        session_ids: card.sessions.map((s) => s.id),
      })
      toast("Goal archived", "success")
      await load()
    } catch {
      toast("Could not archive goal", "error")
    } finally {
      setArchivingId(null)
    }
  }

  const handleUnarchiveCard = async (card: GoalCard) => {
    setArchivingId(card.latestSession.id)
    try {
      await POST(`/sessions/${card.latestSession.id}/unarchive`, {
        session_ids: card.sessions.map((s) => s.id),
      })
      toast("Goal restored", "success")
      await load()
    } catch {
      toast("Could not restore goal", "error")
    } finally {
      setArchivingId(null)
    }
  }

  const handleArchiveAllAccepted = async (cards: GoalCard[]) => {
    if (cards.length === 0) return
    setArchivingAll(true)
    try {
      await Promise.all(
        cards.map((card) =>
          POST(`/sessions/${card.latestSession.id}/archive`, {
            session_ids: card.sessions.map((s) => s.id),
          })
        )
      )
      toast(`Archived ${cards.length} accepted goal${cards.length === 1 ? "" : "s"}`, "success")
      await load()
    } catch {
      toast("Could not archive all accepted goals", "error")
      await load()
    } finally {
      setArchivingAll(false)
    }
  }

  // 1. Group all sessions into Goal Cards
  const allGoalCards = groupSessionsIntoGoalCards(sessions)

  // 2. Filter Goal Cards based on operating mode:
  // - If in System Overview Mode (isSystemWorkstream, ch-system): roll up every collection, or currentCollection if selected
  // - If in Focused Workstream Mode (!isSystemWorkstream): strictly this channel's cards
  // - If channel is missing: empty board
  const filteredGoalCards = isSystemWorkstream
    ? (currentCollection
        ? allGoalCards.filter((card) => (card.collection_id || "general") === currentCollection)
        : allGoalCards.filter((card) => isCollectionVisible(card.collection_id, collections)))
    : (activeChannel
        ? allGoalCards.filter((card) => card.channel_id === activeChannel.id)
        : [])

  const activeGoalCards = filteredGoalCards.filter((c) => !c.latestSession.archived_at)
  const archivedGoalCards = filteredGoalCards.filter((c) => Boolean(c.latestSession.archived_at))

  // Attention buckets for active Goal Cards
  const needsAttention = activeGoalCards.filter((c) => c.attention_state === "needs_attention")
  const running = activeGoalCards.filter((c) => c.attention_state === "running")
  const staged = activeGoalCards.filter((c) => c.attention_state === "staged")
  const accepted = activeGoalCards.filter((c) => c.attention_state === "accepted")
  const closed = activeGoalCards.filter((c) => c.attention_state === "closed")

  // Client groups (for #system Overview Mode)
  const clientGroups = collections
    .map((c) => {
      const clientCards = activeGoalCards.filter((card) => (card.collection_id || "general") === c.id)
      const collChannels = channels.filter(
        (ch) => (ch.collection_id || "general") === c.id && ch.id !== "ch-system"
      )
      const wsGroups = collChannels
        .map((ch) => {
          const wsCards = clientCards.filter((card) => card.channel_id === ch.id)
          const wsRunningActions = allActions.filter(
            (a) => a.status === "running" && (ch.project_names || []).includes(a.project)
          )
          return {
            channel: ch,
            cards: wsCards,
            runningActions: wsRunningActions,
            needsAttention: wsCards.filter((card) => card.attention_state === "needs_attention"),
            running: wsCards.filter((card) => card.attention_state === "running"),
            staged: wsCards.filter((card) => card.attention_state === "staged"),
            accepted: wsCards.filter((card) => card.attention_state === "accepted"),
          }
        })
        .filter((g) => g.cards.length > 0 || g.runningActions.length > 0)

      const orphanCards = clientCards.filter((card) => !collChannels.some((ch) => ch.id === card.channel_id))
      return {
        collection: c,
        cards: clientCards,
        workstreamGroups: wsGroups,
        orphanCards,
        needsAttention: clientCards.filter((card) => card.attention_state === "needs_attention"),
        running: clientCards.filter((card) => card.attention_state === "running"),
        staged: clientCards.filter((card) => card.attention_state === "staged"),
        accepted: clientCards.filter((card) => card.attention_state === "accepted"),
      }
    })
    .filter((g) => g.cards.length > 0 || g.workstreamGroups.length > 0)

  const gitInfo = projectGitMap[selectedProject]

  const cycleMaxRounds = () => {
    const order: Array<"auto" | 1 | 3 | 5> = ["auto", 1, 3, 5]
    const idx = order.indexOf(draft.maxRounds)
    setDraft((prev) => ({ ...prev, maxRounds: order[(idx + 1) % order.length] }))
  }

  const cycleRoutingProfile = () => {
    const order: Array<"balanced" | "max_quality" | "fast"> = ["balanced", "max_quality", "fast"]
    const idx = order.indexOf(draft.routingProfile)
    const next = order[(idx + 1) % order.length]
    setDraft((prev) => ({ ...prev, routingProfile: next }))
  }

  const activeRoutingMeta =
    ROUTING_PROFILES.find((p) => p.id === draft.routingProfile) ?? ROUTING_PROFILES[0]
  const autoGuess = effectiveRecipeId === "auto" && draft.goal.trim() ? guessRecipeLabel(draft.goal, projectKind) : null
  const selectedRecipePill = recipePills.find((r) => r.id === effectiveRecipeId)
  const autoResolvedRounds: 1 | 2 | 3 = (() => {
    if (draft.verificationCommand.trim()) return 3
    if (selectedRecipePill && selectedRecipePill.id !== "auto") {
      if (selectedRecipePill.advisory) return 1
      return selectedRecipePill.id === "video-produce" ? 2 : 3
    }
    if (projectKind !== "code") {
      return projectKind === "video" && autoGuess === "Produce" ? 2 : 1
    }
    if (autoGuess && ["Plan", "Review", "Audit"].includes(autoGuess)) return 1
    return 3
  })()
  const effectiveVerifyRounds = draft.maxRounds === "auto" ? autoResolvedRounds : draft.maxRounds
  const verifyPillLabel =
    draft.maxRounds === "auto"
      ? effectiveVerifyRounds > 1
        ? `✓ Auto-verify ≤${effectiveVerifyRounds}x`
        : "Single pass"
      : draft.maxRounds === 1
        ? "1x Pass"
        : `✓ Verify ≤${draft.maxRounds}x`
  const verifyPillTitle =
    effectiveVerifyRounds > 1
      ? `Auto-verify (up to ${effectiveVerifyRounds} tries): runs project checks after the agent finishes. Stops after 1 pass if checks pass; retries with failure output only if checks fail. Click to cycle Auto → 1x Pass → Verify ≤3x → Verify ≤5x.`
      : `Single pass (${draft.maxRounds === "auto" ? "auto-picked for this goal/project" : "manual"}): runs the agent once without automatic test-and-retry rounds. Click to cycle Auto → 1x Pass → Verify ≤3x → Verify ≤5x.`
  const showComposerControls =
    !isMobileLayout || showOptions || Boolean(draft.goal.trim()) || chosenFiles.length > 0

  return (
    <div className="space-y-2.5 sm:space-y-3">
      {/* ── MODE A: Always-Ready Inline Quick Goal Composer (1-line collapsed on mobile) ── */}
      {!isSystemWorkstream && activeChannel && (
        <form
          onSubmit={(e) => {
            e.preventDefault()
            void handleCreate(false)
          }}
          className="rounded-lg border border-gray-800 bg-gray-900/95 p-3 shadow-sm transition-colors focus-within:border-blue-500/50 sm:p-4"
        >
          <div className="flex flex-wrap sm:flex-nowrap items-center gap-1.5">
            <input
              type="text"
              value={draft.goal}
              onChange={(e) => setDraft({ ...draft, goal: e.target.value })}
              placeholder={
                isMobileLayout
                  ? `New goal for ${selectedProject || activeChannel.name.replace(/^#+/, "")}…`
                  : `New goal for ${selectedProject || activeChannel.name.replace(/^#+/, "")}… (Enter to run)`
              }
              className="min-h-11 min-w-0 flex-1 rounded-md border border-gray-700 bg-gray-950 px-3 py-2 text-sm text-gray-100 placeholder:text-gray-500 focus:border-blue-500/60 focus:outline-none"
            />

            {!showComposerControls ? (
              <button type="button" onClick={() => setShowOptions(true)}
                className="min-h-11 shrink-0 rounded-md px-4 text-sm text-gray-300 hover:bg-gray-800"
                title="Show goal settings and run controls">Options</button>
            ) : (
              <div className="flex w-full flex-wrap items-center gap-2 sm:w-auto sm:flex-nowrap sm:justify-end sm:ml-auto">
                <button
                  type="button"
                  onClick={cycleMaxRounds}
                  className={`min-h-10 rounded-md border px-3 py-2 text-xs whitespace-nowrap transition-colors ${
                    effectiveVerifyRounds > 1
                      ? "border-emerald-500/40 bg-emerald-950/30 text-emerald-300 hover:bg-emerald-950/50"
                      : "border-gray-700 bg-gray-800 text-gray-400 hover:text-gray-200"
                  }`}
                  title={verifyPillTitle}
                >
                  {verifyPillLabel}
                </button>

                <button
                  type="button"
                  onClick={() => {
                    setShowOptions((v) => {
                      const next = !v
                      if (next && selectedProject) void fetchGitBranches(selectedProject)
                      return next
                    })
                  }}
                  className={`min-h-10 rounded-md border px-3 py-2 text-xs whitespace-nowrap transition-colors ${
                    showOptions || chosenFiles.length > 0 || draft.criteria.trim()
                      ? "border-blue-500/50 bg-blue-950/40 text-blue-300"
                      : "border-gray-700 bg-gray-800 text-gray-400 hover:text-gray-200"
                  }`}
                  title="Configure worktree branch, verification command, acceptance criteria, or attach files"
                >
                  ⚙ Options{chosenFiles.length > 0 ? ` (${chosenFiles.length})` : ""}
                </button>

                <div className="flex items-center gap-2 sm:ml-auto">

                  <button
                    type="button"
                    disabled={creating || !draft.goal.trim() || !selectedProject}
                    onClick={() => void handleCreate(true)}
                    className="min-h-10 rounded-md border border-gray-700 px-3 py-2 text-sm text-gray-300 hover:bg-purple-900/40 disabled:opacity-40 whitespace-nowrap"
                    title="Stage goal on board without starting an agent immediately"
                  >
                    Stage
                  </button>

                  <button
                    type="submit"
                    disabled={creating || !draft.goal.trim() || !selectedProject}
                    className="min-h-10 rounded-md bg-blue-600 px-4 py-2 text-sm font-semibold text-white hover:bg-blue-500 disabled:opacity-40 whitespace-nowrap"
                  >
                    {creating ? "Starting…" : "⚡ Run"}
                  </button>
                </div>
              </div>
            )}
          </div>

          {/* Compact Recipe + Multi-Model Routing Strip (adapts to project kind) */}
          {showComposerControls && (
          <div className="mt-3 flex items-center gap-2 overflow-x-auto no-scrollbar border-t border-gray-800 pt-3 sm:flex-wrap">
            {recipePills.map((r) => {
              const selected = effectiveRecipeId === r.id
              return (
                <button
                  key={r.id}
                  type="button"
                  onClick={() => {
                    setDraft((prev) => ({
                      ...prev,
                      recipeId: r.id,
                      maxRounds: r.advisory && prev.maxRounds !== "auto" ? "auto" : prev.maxRounds,
                    }))
                  }}
                  title={r.hint}
                  className={`min-h-9 rounded-md border px-3 py-1.5 text-xs transition-colors whitespace-nowrap ${
                    selected
                      ? "border-blue-500/60 bg-blue-950/60 text-blue-200 font-medium"
                      : "border-gray-800 bg-gray-950/60 text-gray-400 hover:border-gray-700 hover:text-gray-200"
                  }`}
                >
                  {r.icon} {r.label}
                  {r.id === "auto" && autoGuess ? ` → ${autoGuess}` : ""}
                </button>
              )
            })}

            <button
              type="button"
              onClick={cycleRoutingProfile}
              title={activeRoutingMeta.title}
              className="min-h-9 ml-auto rounded-md border border-indigo-700/50 bg-indigo-950/40 px-3 py-1.5 text-xs font-medium text-indigo-200 hover:bg-indigo-900/50 whitespace-nowrap"
            >
              {activeRoutingMeta.label}
            </button>
          </div>
          )}

          {showOptions && (
            <div className="mt-2.5 space-y-2.5 border-t border-gray-800 pt-2.5">
              <div className="grid gap-2.5 sm:grid-cols-2">
                {workstreamProjects.length !== 1 && (
                  <div>
                    <span className="mb-1 block text-[11px] text-gray-400">Target Project</span>
                    <select
                      required
                      value={selectedProject}
                      onChange={(e) => {
                        const nextProj = e.target.value
                        setDraft({ ...draft, project: nextProj })
                        void fetchGitBranches(nextProj)
                      }}
                      className="w-full rounded border border-gray-700 bg-gray-950 px-2 py-1.5 text-xs text-gray-200"
                    >
                      {availableProjects.map((p) => (
                        <option key={p.name} value={p.name}>
                          {p.name}
                        </option>
                      ))}
                    </select>
                  </div>
                )}

                <div>
                  <span className="mb-1 block text-[11px] text-gray-400">Agent Provider</span>
                  <select
                    value={draft.provider}
                    onChange={(e) => setDraft({ ...draft, provider: e.target.value })}
                    className="w-full rounded border border-gray-700 bg-gray-950 px-2 py-1.5 text-xs text-gray-200"
                  >
                    <option value="orchestrated">Orchestrated (Server default)</option>
                    {providerOptions.map((p) => (
                      <option key={p.id} value={p.id}>
                        {p.label}
                      </option>
                    ))}
                  </select>
                </div>

                <div>
                  <span className="mb-1 block text-[11px] text-gray-400">Verification Command (optional override)</span>
                  <input
                    type="text"
                    value={draft.verificationCommand}
                    onChange={(e) => setDraft({ ...draft, verificationCommand: e.target.value })}
                    placeholder="Auto-detected (e.g. uv run pytest -q)"
                    className="w-full rounded border border-gray-700 bg-gray-950 px-2 py-1.5 text-xs font-mono text-gray-200 placeholder:text-gray-600"
                  />
                  <p className="mt-1 text-[10px] text-gray-500">
                    Auto-verify runs checks after the agent finishes — stops in 1 pass if checks pass, and only retries on failure (stopping early if stalled).
                  </p>
                </div>
              </div>

              {/* Workspace Execution Target & Branch Selection */}
              <div>
                <div className="mb-1 flex items-center justify-between">
                  <span className="text-[11px] font-medium text-gray-300">Workspace Isolation</span>
                  <span className="text-[10px] text-gray-500">
                    {draft.worktreeMode === "isolated" ? "Clean-room git worktree" : "Direct working copy"}
                  </span>
                </div>
                <div className="grid grid-cols-2 gap-2 text-xs">
                  <button
                    type="button"
                    onClick={() => setDraft({ ...draft, worktreeMode: "isolated" })}
                    className={`rounded border p-2 text-left transition ${
                      draft.worktreeMode === "isolated"
                        ? "border-blue-500 bg-blue-950/40 text-blue-200"
                        : "border-gray-800 bg-gray-950/60 text-gray-400 hover:border-gray-700"
                    }`}
                  >
                    <div className="font-semibold text-gray-200">Isolated Worktree (Default)</div>
                    <div className="text-[10px] text-gray-400">Safe sandbox branch outside active checkout</div>
                  </button>

                  <button
                    type="button"
                    onClick={() => setDraft({ ...draft, worktreeMode: "direct" })}
                    className={`rounded border p-2 text-left transition ${
                      draft.worktreeMode === "direct"
                        ? "border-blue-500 bg-blue-950/40 text-blue-200"
                        : "border-gray-800 bg-gray-950/60 text-gray-400 hover:border-gray-700"
                    }`}
                  >
                    <div className="font-semibold text-gray-200">Direct Checkout</div>
                    <div className="text-[10px] text-gray-400">Runs directly in repository on active branch</div>
                  </button>
                </div>

                {draft.worktreeMode === "isolated" && gitInfo?.is_git && (
                  <div className="mt-2 flex flex-wrap items-center gap-2 rounded border border-gray-800 bg-gray-950/60 p-2">
                    <span className="text-[11px] text-gray-400">Branch:</span>
                    <select
                      value={draft.branchOption}
                      onChange={(e) => {
                        const opt = e.target.value as "auto" | "existing" | "new"
                        setDraft({
                          ...draft,
                          branchOption: opt,
                          selectedBranch:
                            opt === "existing" && gitInfo.branches.length > 0
                              ? draft.selectedBranch || gitInfo.current_branch || gitInfo.branches[0]
                              : draft.selectedBranch,
                        })
                      }}
                      className="rounded border border-gray-700 bg-gray-900 px-2 py-1 text-xs text-gray-200"
                    >
                      <option value="auto">Auto branch (rdc/sess-...)</option>
                      {gitInfo.branches && gitInfo.branches.length > 0 && (
                        <option value="existing">Existing branch...</option>
                      )}
                      <option value="new">+ Custom branch name...</option>
                    </select>

                    {draft.branchOption === "existing" && gitInfo.branches && (
                      <select
                        value={draft.selectedBranch || gitInfo.current_branch}
                        onChange={(e) => setDraft({ ...draft, selectedBranch: e.target.value })}
                        className="flex-1 min-w-[140px] rounded border border-gray-700 bg-gray-900 px-2 py-1 text-xs text-gray-200"
                      >
                        {gitInfo.branches.map((b) => (
                          <option key={b} value={b}>
                            {b} {b === gitInfo.current_branch ? "(HEAD)" : ""}
                          </option>
                        ))}
                      </select>
                    )}

                    {draft.branchOption === "new" && (
                      <input
                        type="text"
                        placeholder="e.g. fix/auth-token-backoff"
                        value={draft.newBranchName}
                        onChange={(e) => setDraft({ ...draft, newBranchName: e.target.value })}
                        className="flex-1 min-w-[140px] rounded border border-gray-700 bg-gray-900 px-2 py-1 text-xs text-gray-200 placeholder:text-gray-500"
                      />
                    )}
                  </div>
                )}
              </div>

              <div className="grid gap-2.5 sm:grid-cols-2">
                <div>
                  <span className="mb-1 block text-[11px] text-gray-400">Acceptance Criteria (one per line)</span>
                  <textarea
                    rows={2}
                    value={draft.criteria}
                    onChange={(e) => setDraft({ ...draft, criteria: e.target.value })}
                    placeholder="pytest passes&#10;Zero unhandled refresh exceptions"
                    className="w-full resize-y rounded border border-gray-700 bg-gray-950 px-2 py-1.5 text-xs text-gray-200"
                  />
                </div>

                <div className="space-y-1.5 rounded border border-gray-800 bg-gray-950/60 p-2">
                  <div className="flex items-center justify-between">
                    <span className="text-[11px] font-medium text-gray-300">Evidence &amp; Attachments</span>
                    <button
                      type="button"
                      onClick={() => fileInputRef.current?.click()}
                      className="text-xs text-blue-400 hover:text-blue-300"
                    >
                      + Attach Files
                    </button>
                  </div>
                  <input
                    ref={fileInputRef}
                    type="file"
                    multiple
                    className="hidden"
                    onChange={(e) => {
                      const files = Array.from(e.target.files || [])
                      if (files.length > 0) {
                        setChosenFiles((prev) => [...prev, ...files])
                      }
                      e.target.value = ""
                    }}
                  />
                  {chosenFiles.length > 0 ? (
                    <div className="flex flex-wrap gap-1.5 pt-1">
                      {chosenFiles.map((file, idx) => (
                        <span
                          key={`${file.name}-${idx}`}
                          className="inline-flex items-center gap-1.5 rounded bg-gray-800 px-2 py-0.5 text-[11px] text-gray-200 border border-gray-700"
                        >
                          <span className="truncate max-w-[160px]">{file.name}</span>
                          <button
                            type="button"
                            onClick={() => setChosenFiles((prev) => prev.filter((_, i) => i !== idx))}
                            className="text-gray-400 hover:text-red-400 font-bold ml-0.5"
                            title="Remove file"
                          >
                            ×
                          </button>
                        </span>
                      ))}
                    </div>
                  ) : (
                    <p className="text-[10px] text-gray-500">Attach screenshots, logs, or specs as session evidence.</p>
                  )}
                </div>
              </div>
            </div>
          )}
        </form>
      )}

      {/* ── MODE B: #system Executive Overview Toolbar ── */}
      {isSystemWorkstream && (
        <div className="flex flex-wrap items-center justify-between gap-2.5 rounded-lg border border-gray-800 bg-gray-900/90 p-2.5">
          <div className="flex flex-wrap items-center gap-2">
            <div className="flex items-center gap-1.5 pr-2 border-r border-gray-800">
              <span className="text-xs font-bold text-gray-200">HomeBase Overview</span>
              <span className="text-[10px] text-gray-500 font-mono">
                {currentCollection
                  ? `(${collections.find((c) => c.id === currentCollection)?.name || currentCollection})`
                  : "(All Workstreams)"}
              </span>
            </div>

            {/* Grouping Toggle */}
            <button
              type="button"
              onClick={() => setGroupBy(groupBy === "client_workstream" ? "none" : "client_workstream")}
              className={`rounded border px-2 py-1 text-xs transition-colors ${
                groupBy === "client_workstream"
                  ? "border-blue-500/50 bg-blue-500/10 text-blue-300"
                  : "border-gray-700 bg-gray-800 text-gray-400 hover:text-gray-200"
              }`}
              title="Toggle between Client grouping and Flat Attention Board"
            >
              {groupBy === "client_workstream" ? "Grouped" : "Flat"}
            </button>
          </div>
        </div>
      )}

      {/* ── Attention Board Rendering ── */}
      {loading && sessions.length === 0 && (
        <p className="py-8 text-center text-xs text-gray-500">Loading Attention Board…</p>
      )}

      {!loading && projects.length === 0 && <WelcomeOnboarding />}

      {!loading && projects.length > 0 && activeGoalCards.length === 0 && (
        <div className="rounded-lg border border-dashed border-gray-800 p-6 text-center space-y-3">
          <p className="text-xs text-gray-400">
            {archivedGoalCards.length > 0
              ? `All ${archivedGoalCards.length} goal${archivedGoalCards.length === 1 ? "" : "s"} here are archived. Expand Archived below to view or restore them.`
              : isSystemWorkstream
                ? "No goals yet across HomeBase. Pick a workstream to start your first goal."
                : `No goals yet in ${activeChannel?.name || "this workstream"}. Type a goal above or pick a starter:`}
          </p>
          {!isSystemWorkstream && (
            <div className="flex flex-wrap justify-center gap-1.5">
              {[
                { label: "🗺 Plan architecture", recipeId: "design-plan", goal: "Review the current architecture and recommend the highest-leverage next improvements" },
                { label: "🔍 Review recent changes", recipeId: "code-review", goal: "Review recent git changes for bugs, edge cases, and security issues" },
                { label: "🐞 Audit for bugs", recipeId: "code-audit", goal: "Audit this codebase for reliability, security, and edge-case bugs" },
              ].map((starter) => (
                <button
                  key={starter.label}
                  type="button"
                  onClick={() =>
                    setDraft((prev) => ({
                      ...prev,
                      goal: starter.goal,
                      recipeId: starter.recipeId,
                      maxRounds: 1,
                    }))
                  }
                  className="rounded-full border border-gray-700 bg-gray-900 px-3 py-1 text-[11px] text-gray-300 hover:border-blue-500/50 hover:text-blue-200"
                >
                  {starter.label}
                </button>
              ))}
            </div>
          )}
        </div>
      )}

      {/* When in #system Overview and Grouped by Client */}
      {isSystemWorkstream && groupBy === "client_workstream" && clientGroups.length > 0 && (
        <div className="space-y-6">
          {clientGroups.map((group) => {
            const roleLabel =
              group.collection.role === "own"
                ? "Own"
                : group.collection.role === "client"
                  ? "Client"
                  : group.collection.role === "personal"
                    ? "Personal"
                    : group.collection.id === "general"
                      ? "Unclassified"
                      : "Unsorted"
            const roleBadgeColor =
              group.collection.role === "own"
                ? "bg-purple-500/20 text-purple-300 border-purple-500/30"
                : group.collection.role === "client"
                  ? "bg-blue-500/20 text-blue-300 border-blue-500/30"
                  : group.collection.role === "personal"
                    ? "bg-emerald-500/20 text-emerald-300 border-emerald-500/30"
                    : "bg-gray-800 text-gray-400 border-gray-700"

            return (
              <div key={group.collection.id} className="space-y-2.5">
                <div className="flex items-center gap-2 border-b border-gray-800 pb-1.5">
                  <h3 className="text-xs font-bold text-gray-200">{group.collection.name}</h3>
                  <span className={`rounded border px-1.5 py-0.5 text-[9px] font-semibold uppercase ${roleBadgeColor}`}>
                    {roleLabel}
                  </span>
                  <span className="text-[10px] text-gray-500">({group.cards.length} goals)</span>
                </div>

                {group.workstreamGroups.length > 0 ? (
                  <div className="space-y-4">
                    {group.workstreamGroups.map((wsGroup) => (
                      <div key={wsGroup.channel.id} className="rounded-lg border border-gray-800/80 bg-gray-900/60 p-2.5 space-y-2">
                        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-gray-800/60 pb-1.5">
                          <div className="flex flex-wrap items-center gap-2">
                            <button
                              type="button"
                              onClick={() => selectChannel(wsGroup.channel.id)}
                              className="text-xs font-bold text-gray-200 hover:text-blue-400 font-mono transition-colors"
                              title={`Open #${wsGroup.channel.name} workstream`}
                            >
                              #{wsGroup.channel.name}
                            </button>
                            {wsGroup.channel.project_names && wsGroup.channel.project_names.length > 0 && (
                              <span className="text-[10px] text-gray-500 font-mono">
                                [{wsGroup.channel.project_names.join(", ")}]
                              </span>
                            )}
                            {wsGroup.runningActions.length > 0 && (
                              <div className="flex flex-wrap items-center gap-1.5 pl-2 border-l border-gray-800">
                                {wsGroup.runningActions.map((action) => (
                                  <ActionLinkChip key={action.id} action={action} />
                                ))}
                              </div>
                            )}
                          </div>
                          <span className="text-[10px] text-gray-500">
                            {wsGroup.cards.length} goal{wsGroup.cards.length === 1 ? "" : "s"}
                          </span>
                        </div>

                        {wsGroup.cards.length > 0 ? (
                          <AttentionColumnsGrid
                            view={view}
                            needsAttention={wsGroup.needsAttention}
                            running={wsGroup.running}
                            staged={wsGroup.staged}
                            accepted={wsGroup.accepted}
                            onOpenSession={openSessionFromHub}
                            onStartSession={startSession}
                            providerOptions={providerOptions}
                            onAssignProvider={assignStagedAgent}
                            onNewRun={handleFollowupRun}
                            onSelectWorkstream={selectChannel}
                            startingSessionId={startingSessionId}
                            onOpenTerminal={onOpenTerminal}
                            onArchiveCard={handleArchiveCard}
                            onArchiveAllAccepted={handleArchiveAllAccepted}
                            archivingId={archivingId}
                            archivingAll={archivingAll}
                          />
                        ) : (
                          <p className="py-2 text-center text-[10px] text-gray-600">No active goals on this workstream</p>
                        )}
                      </div>
                    ))}
                    {group.orphanCards.length > 0 && (
                      <div className="rounded-lg border border-gray-800/80 bg-gray-900/40 p-2.5 space-y-2">
                        <div className="border-b border-gray-800/60 pb-1.5">
                          <span className="text-xs font-medium text-gray-400">Other Goals</span>
                        </div>
                        <AttentionColumnsGrid
                          view={view}
                          needsAttention={group.orphanCards.filter((card) => card.attention_state === "needs_attention")}
                          running={group.orphanCards.filter((card) => card.attention_state === "running")}
                          staged={group.orphanCards.filter((card) => card.attention_state === "staged")}
                          accepted={group.orphanCards.filter((card) => card.attention_state === "accepted")}
                          onOpenSession={openSessionFromHub}
                          onStartSession={startSession}
                          providerOptions={providerOptions}
                          onAssignProvider={assignStagedAgent}
                          onNewRun={handleFollowupRun}
                          onSelectWorkstream={selectChannel}
                          startingSessionId={startingSessionId}
                          onOpenTerminal={onOpenTerminal}
                          onArchiveCard={handleArchiveCard}
                          onArchiveAllAccepted={handleArchiveAllAccepted}
                          archivingId={archivingId}
                          archivingAll={archivingAll}
                        />
                      </div>
                    )}
                  </div>
                ) : (
                  <AttentionColumnsGrid
                    view={view}
                    needsAttention={group.needsAttention}
                    running={group.running}
                    staged={group.staged}
                    accepted={group.accepted}
                    onOpenSession={openSessionFromHub}
                    onStartSession={startSession}
                    providerOptions={providerOptions}
                    onAssignProvider={assignStagedAgent}
                    onNewRun={handleFollowupRun}
                    onSelectWorkstream={selectChannel}
                    startingSessionId={startingSessionId}
                    onOpenTerminal={onOpenTerminal}
                    onArchiveCard={handleArchiveCard}
                    onArchiveAllAccepted={handleArchiveAllAccepted}
                    archivingId={archivingId}
                    archivingAll={archivingAll}
                  />
                )}
              </div>
            )
          })}
        </div>
      )}

      {/* Flat Attention Board Grid (Used in Focused Workstream Mode OR Flat Overview Mode) */}
      {(!isSystemWorkstream || groupBy === "none") && activeGoalCards.length > 0 && (
        <AttentionColumnsGrid
          view={view}
          needsAttention={needsAttention}
          running={running}
          staged={staged}
          accepted={accepted}
          onOpenSession={openSessionFromHub}
          onStartSession={startSession}
          providerOptions={providerOptions}
          onAssignProvider={assignStagedAgent}
          onNewRun={handleFollowupRun}
          onSelectWorkstream={selectChannel}
          startingSessionId={startingSessionId}
          onOpenTerminal={onOpenTerminal}
          onArchiveCard={handleArchiveCard}
          onArchiveAllAccepted={handleArchiveAllAccepted}
          archivingId={archivingId}
          archivingAll={archivingAll}
        />
      )}

      {/* Collapsed Closed Goals */}
      {closed.length > 0 && (
        <div className="border-t border-gray-800 pt-3">
          <button
            type="button"
            onClick={() => setShowClosed((v) => !v)}
            className="flex items-center gap-1.5 text-xs text-gray-500 hover:text-gray-300 transition-colors"
          >
            <span>{showClosed ? "▾" : "▸"}</span>
            <span>Closed · Done and cancelled ({closed.length})</span>
          </button>
          {showClosed && (
            <div className="mt-2 space-y-1.5">
              {closed.map((card) => (
                <GoalCardItem
                  key={card.id}
                  card={card}
                  onOpenSession={openSessionFromHub}
                  onStartSession={startSession}
                  providerOptions={providerOptions}
                  onAssignProvider={assignStagedAgent}
                  onNewRun={handleFollowupRun}
                  onSelectWorkstream={selectChannel}
                  startingSessionId={startingSessionId}
                  onArchiveCard={handleArchiveCard}
                  archivingId={archivingId}
                />
              ))}
            </div>
          )}
        </div>
      )}

      {/* Collapsed Archived Goals */}
      {archivedGoalCards.length > 0 && (
        <div className="border-t border-gray-800 pt-3">
          <button
            type="button"
            onClick={() => setShowArchived((v) => !v)}
            className="flex items-center gap-1.5 text-xs text-gray-500 hover:text-gray-300 transition-colors"
          >
            <span>{showArchived ? "▾" : "▸"}</span>
            <span>📦 Archived ({archivedGoalCards.length})</span>
          </button>
          {showArchived && (
            <div className="mt-2 space-y-1.5">
              {archivedGoalCards.map((card) => (
                <GoalCardItem
                  key={card.id}
                  card={card}
                  onOpenSession={openSessionFromHub}
                  onStartSession={startSession}
                  providerOptions={providerOptions}
                  onAssignProvider={assignStagedAgent}
                  onNewRun={handleFollowupRun}
                  onSelectWorkstream={selectChannel}
                  startingSessionId={startingSessionId}
                  onUnarchiveCard={handleUnarchiveCard}
                  archivingId={archivingId}
                />
              ))}
            </div>
          )}
        </div>
      )}
    </div>
  )
}

function AttentionColumnsGrid({
  view,
  needsAttention,
  running,
  staged,
  accepted,
  onOpenSession,
  onStartSession,
  onNewRun,
  onSelectWorkstream,
  startingSessionId,
  onOpenTerminal,
  providerOptions = [],
  onAssignProvider,
  onArchiveCard,
  onArchiveAllAccepted,
  archivingId,
  archivingAll = false,
}: {
  view: { board: boolean; change?: (board: boolean) => void }
  needsAttention: GoalCard[]
  running: GoalCard[]
  staged: GoalCard[]
  accepted: GoalCard[]
  onOpenSession: (id: string) => void
  onStartSession: (id: string) => void
  onNewRun: (card: GoalCard) => void
  onSelectWorkstream?: (channelId: string) => void
  startingSessionId: string | null
  onOpenTerminal?: (terminalId: string) => void
  providerOptions?: Array<{ id: string; label: string; ready?: boolean }>
  onAssignProvider?: (sessionId: string, provider: string) => void
  onArchiveCard?: (card: GoalCard) => void
  onArchiveAllAccepted?: (cards: GoalCard[]) => void
  archivingId?: string | null
  archivingAll?: boolean
}) {
  const lanes = [
    { label: "Needs you", cards: needsAttention },
    { label: "In progress", cards: running },
    { label: "Staged", cards: staged },
    { label: "Accepted", cards: accepted },
  ]
  const [filter, setFilter] = useState("All")
  const total = lanes.reduce((sum, lane) => sum + lane.cards.length, 0)
  if (!total) return null

  const visible = lanes.filter((lane) => filter === "All" || lane.label === filter)
  const renderCard = (card: GoalCard) => (
    <GoalCardItem
      key={card.id}
      card={card}
      isStream={!view.board}
      onOpenSession={onOpenSession}
      onStartSession={onStartSession}
      onNewRun={onNewRun}
      onSelectWorkstream={onSelectWorkstream}
      startingSessionId={startingSessionId}
      onOpenTerminal={onOpenTerminal}
      providerOptions={providerOptions}
      onAssignProvider={onAssignProvider}
      onArchiveCard={onArchiveCard}
      archivingId={archivingId}
    />
  )
  return (
    <div className="@container min-w-0 space-y-2">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-1" role="group" aria-label="Filter goals">
          {[{ label: "All", count: total }, ...lanes.map(({ label, cards }) => ({ label, count: cards.length }))]
            .filter(({ label, count }) => count || label === filter)
            .map(({ label, count }) => (
              <Button variant="toggle" size="toolbar" key={label} type="button" aria-pressed={filter === label} onClick={() => setFilter(label)}
                className="h-8 px-2">
                {label} <span className="ml-0.5 tabular-nums text-gray-400">{count}</span>
              </Button>
            ))}
        </div>
        {view.change && (
          <div className="flex rounded-lg border border-gray-800 p-0.5">
            {["Stream", "Board"].map((label) => (
              <Button variant="toggle" size="toolbar" key={label} type="button" aria-pressed={view.board === (label === "Board")}
                onClick={() => view.change?.(label === "Board")}
                className="h-8 px-2">
                {label}
              </Button>
            ))}
          </div>
        )}
      </div>
      {view.board ? (
        <div className={filter === "All" ? "grid grid-cols-1 gap-3 @lg:grid-cols-2" : "grid grid-cols-1 gap-3 @lg:grid-cols-2 @min-[52rem]:grid-cols-3"}>
          {visible.filter(({ cards }) => cards.length > 0).map(({ label, cards }) => (
            <section key={label} className="min-w-0 overflow-hidden rounded-lg border border-gray-800 bg-gray-900/60">
              <header className="flex items-center justify-between gap-2 border-b border-gray-800 px-3 py-2">
                <h3 className="text-sm font-medium text-gray-200">{label}</h3>
                <span className="text-xs tabular-nums text-gray-500">{cards.length}</span>
              </header>
              <div className="divide-y divide-gray-800">{cards.map(renderCard)}</div>
            </section>
          ))}
        </div>
      ) : (
        <div className="divide-y divide-gray-800 rounded-lg border border-gray-800">
          {visible.flatMap(({ cards }) => cards.map(renderCard))}
        </div>
      )}
      {!visible.some(({ cards }) => cards.length) && filter !== "All" && <p className="rounded-lg border border-dashed border-gray-800 px-4 py-5 text-center text-sm text-gray-500">No goals in {filter.toLowerCase()}.</p>}
      {onArchiveAllAccepted && accepted.length > 0 && (filter === "All" || filter === "Accepted") && (
        <div className="text-right">
          <button type="button" disabled={archivingAll} onClick={() => onArchiveAllAccepted(accepted)}
            className="p-2 text-xs text-gray-400 hover:text-white disabled:opacity-50">
            {archivingAll ? "Archiving…" : `Archive accepted (${accepted.length})`}
          </button>
        </div>
      )}
    </div>
  )
}

function GoalCardItem({
  card,
  onOpenSession,
  onStartSession,
  onNewRun,
  onSelectWorkstream,
  startingSessionId,
  onOpenTerminal,
  providerOptions = [],
  onAssignProvider,
  onArchiveCard,
  onUnarchiveCard,
  archivingId,
  isStream = false,
}: {
  card: GoalCard
  onOpenSession: (id: string) => void
  onStartSession: (id: string) => void
  onNewRun?: (card: GoalCard) => void
  onSelectWorkstream?: (channelId: string) => void
  startingSessionId: string | null
  onOpenTerminal?: (terminalId: string) => void
  providerOptions?: Array<{ id: string; label: string; ready?: boolean }>
  onAssignProvider?: (sessionId: string, provider: string) => void
  onArchiveCard?: (card: GoalCard) => void
  onUnarchiveCard?: (card: GoalCard) => void
  archivingId?: string | null
  isStream?: boolean
}) {
  const [expanded, setExpanded] = useState(false)
  const latest = card.latestSession
  const goalText = card.goal || "Untitled Goal"
  const isVerifying = latest.status === "verifying"
  const isWaiting = latest.status === "waiting"
  const isFailed = latest.status === "failed"
  const isProposed = latest.status === "proposed"
  const isStarting = startingSessionId === latest.id
  const isArchived = Boolean(latest.archived_at)
  const isArchiving = archivingId === latest.id
  const canArchive = !isArchived && card.attention_state !== "running" && !["running", "waiting"].includes(latest.status)

  const badgeStyle = isVerifying
    ? "bg-amber-500/20 text-amber-300 border-amber-500/40"
    : isWaiting
      ? "bg-yellow-500/20 text-yellow-300 border-yellow-500/40"
      : isFailed
        ? "bg-red-500/20 text-red-300 border-red-500/40"
        : isProposed
          ? "bg-purple-500/20 text-purple-300 border-purple-500/40"
          : latest.status === "completed"
            ? "bg-emerald-500/20 text-emerald-300 border-emerald-500/40"
            : "bg-blue-500/20 text-blue-300 border-blue-500/40"

  const loop = latest.loop
  const currentAgent = latest.agent_provider || "orchestrated"
  const blockedLabel = isVerifying ? loopStatusLabel(loop?.status) : null
  const statusText = blockedLabel
    ? blockedLabel
    : isVerifying
    ? "Ready for Review"
    : isWaiting
      ? "Waiting for Input"
      : isFailed
        ? "Run Failed"
        : isProposed
          ? "Staged"
          : latest.status === "completed" ? "Accepted" : latest.status

  const summary = isStream && (
    <div className="flex min-w-0 items-center gap-3 px-4 py-3 hover:bg-gray-800/40">
      <button type="button" onClick={() => onOpenSession(latest.id)} className="min-w-0 flex-1 text-left">
        <span className="line-clamp-2 break-words text-sm font-medium text-gray-100 hover:text-blue-300">{goalText}</span>
        <span className="mt-1 flex flex-wrap items-center gap-x-2 text-xs text-gray-400">
          <span className={`rounded border px-1.5 py-0.5 capitalize ${badgeStyle}`}>{statusText}</span>
          <span className="truncate">{card.project} · {latest.agent_provider || "orchestrated"}</span>
        </span>
      </button>
      <button type="button" aria-expanded={expanded} onClick={() => setExpanded(!expanded)}
        className="min-h-11 shrink-0 rounded-md px-3 text-xs text-gray-400 hover:bg-gray-800 hover:text-white">
        {expanded ? "Less ▴" : "Details ▾"}
      </button>
    </div>
  )
  if (isStream) {
    const primaryAction = isProposed
      ? { label: isStarting ? "Starting…" : "Start", run: () => onStartSession(latest.id) }
      : isVerifying
        ? { label: "Review", run: () => onOpenSession(latest.id) }
        : isWaiting
          ? {
              label: "Respond",
              run: () => latest.terminal_ids?.[0] && onOpenTerminal
                ? onOpenTerminal(latest.terminal_ids[0])
                : onOpenSession(latest.id),
            }
          : isFailed
            ? { label: isStarting ? "Retrying…" : "Retry", run: () => onStartSession(latest.id) }
            : latest.status === "completed" && onNewRun
              ? { label: "Follow up", run: () => onNewRun(card) }
              : latest.status === "running" && latest.terminal_ids?.[0]
                ? {
                    label: "Open terminal",
                    run: () => onOpenTerminal
                      ? onOpenTerminal(latest.terminal_ids![0])
                      : useTerminalStore.getState().setActiveTerminalId(latest.terminal_ids![0]),
                  }
                : null

    return (
      <div className="min-w-0">
        {summary}
        {expanded && (
          <div className="space-y-3 border-t border-gray-800 px-4 py-3">
            {latest.output_summary && (
              <p className="line-clamp-3 whitespace-pre-wrap text-sm leading-5 text-gray-300">{latest.output_summary.replace(/[*_#]/g, "")}</p>
            )}
            <div className="flex flex-wrap items-center justify-between gap-2">
              {isProposed && onAssignProvider ? (
                <select aria-label="Agent" title="Change the agent. The goal stays staged."
                  value={currentAgent} onChange={(event) => onAssignProvider(latest.id, event.target.value)}
                  className="min-h-9 max-w-48 truncate rounded-md border border-gray-700 bg-gray-950 px-2 text-xs text-gray-300">
                  <option value="orchestrated">Orchestrated</option>
                  {providerOptions.filter((option) => option.id !== "orchestrated" && option.id !== "shell").map((option) => (
                    <option key={option.id} value={option.id}>{option.label}</option>
                  ))}
                </select>
              ) : (
                <span className="min-w-0 truncate text-xs text-gray-500" title={latest.worktree_branch || undefined}>
                  {latest.agent_name || latest.agent_provider || "Orchestrated"}
                  {latest.worktree_branch ? ` · ${latest.worktree_branch}` : ""}
                </span>
              )}
              <div className="flex items-center gap-2">
                {primaryAction && (
                  <button type="button" disabled={isStarting} onClick={primaryAction.run}
                    className="min-h-9 rounded-md bg-blue-600 px-3 text-sm font-medium text-white hover:bg-blue-500 disabled:opacity-50">
                    {primaryAction.label}
                  </button>
                )}
                {isArchived && onUnarchiveCard ? (
                  <button type="button" disabled={isArchiving} onClick={() => onUnarchiveCard(card)}
                    className="min-h-9 rounded-md border border-gray-700 px-3 text-sm text-gray-300 hover:bg-gray-800 disabled:opacity-50">
                    {isArchiving ? "Restoring…" : "Restore"}
                  </button>
                ) : canArchive && onArchiveCard ? (
                  <button type="button" disabled={isArchiving} onClick={() => onArchiveCard(card)}
                    aria-label="Archive goal" title="Archive goal"
                    className="min-h-9 rounded-md border border-gray-700 px-3 text-sm text-gray-400 hover:bg-gray-800 hover:text-gray-200 disabled:opacity-50">
                    {isArchiving ? "…" : "Archive"}
                  </button>
                ) : null}
              </div>
            </div>
          </div>
        )}
      </div>
    )
  }

  const channels = useChannelStore.getState().channels
  const ch = channels.find((c) => c.id === card.channel_id)
  const channelName = ch ? ch.name.replace(/^#+/, "") : null
  const agentChoices = [
    { id: "orchestrated", label: "Orchestrated" },
    ...providerOptions.filter((option) => option.id !== "orchestrated" && option.id !== "shell"),
  ]
  if (!agentChoices.some((option) => option.id === currentAgent)) {
    agentChoices.push({ id: currentAgent, label: currentAgent })
  }

  const loopRound = loop?.round || 1
  const loopMax = loop?.max_rounds || 1
  const loopBadge = loop
    ? loop.status === "passed"
      ? {
          text: `✓ Verified (${loopRound}/${loopMax})`,
          cls: "bg-emerald-500/20 text-emerald-300 border-emerald-500/40",
          title: loop.last_summary || "Verification command passed",
        }
      : loop.status === "stalled"
        ? {
            text: `⚠️ Stalled (${loopRound}/${loopMax})`,
            cls: "bg-amber-500/20 text-amber-300 border-amber-500/40",
            title: loop.last_summary || "Same verification failure repeated twice",
          }
        : loop.status === "budget_exhausted"
          ? {
              text: `⏱ ${loopRound}/${loopMax} rounds`,
              cls: "bg-amber-500/20 text-amber-300 border-amber-500/40",
              title: loop.last_summary || "Reached max autonomous loop rounds",
            }
          : loop.status === "unverified"
            ? {
                text: "Checks not run",
                cls: "bg-amber-500/20 text-amber-300 border-amber-500/40",
                title: loop.last_summary || "Verification was not run in this session directory",
              }
          : loop.status === "retrying" || (latest.status === "running" && loopMax > 1)
            ? {
                text: `↻ Round ${loopRound}/${loopMax}`,
                cls: "bg-blue-500/20 text-blue-300 border-blue-500/40",
                title: loop.last_summary || `Autonomous verify-and-retry loop round ${loopRound} of ${loopMax}`,
              }
            : null
    : null

  return (
    <div className="min-w-0">
      <div
        onClick={() => onOpenSession(latest.id)}
        className="group cursor-pointer rounded-lg border border-gray-800 bg-gray-900/90 p-2.5 hover:border-gray-700"
      >
      {/* Badges: Project, Channel, Loop, Status */}
      <div className="flex items-start justify-between gap-1.5">
        <div className="flex flex-wrap items-center gap-1 min-w-0 flex-1">
          <span className="text-xs font-medium text-gray-300 truncate max-w-[140px]">{card.project}</span>
          {channelName && (
            <button
              type="button"
              onClick={(e) => {
                if (onSelectWorkstream) {
                  e.stopPropagation()
                  onSelectWorkstream(card.channel_id)
                }
              }}
              className="text-[9px] px-1.5 py-0.2 rounded bg-gray-800 hover:bg-gray-700 text-gray-400 hover:text-gray-200 font-mono truncate max-w-[90px] transition-colors"
              title={`Switch to #${channelName}`}
            >
              #{channelName}
            </button>
          )}
          {latest.worktree_branch ? (
            <span
              className="text-[9px] px-1.5 py-0.2 rounded bg-indigo-950/60 border border-indigo-800/40 text-indigo-300 font-mono truncate max-w-[120px]"
              title={`Worktree branch: ${latest.worktree_branch}`}
            >
              ⎇ {latest.worktree_branch}
            </span>
          ) : latest.worktree_mode === "direct" ? (
            <span className="text-[9px] px-1.5 py-0.2 rounded bg-gray-800 text-gray-400 font-mono" title="Direct repository checkout">
              📁 direct
            </span>
          ) : null}
          {loopBadge && (
            <span
              className={`rounded border px-1.5 py-0.2 text-[9px] font-mono whitespace-nowrap ${loopBadge.cls}`}
              title={loopBadge.title}
            >
              {loopBadge.text}
            </span>
          )}
        </div>
        <span className={`rounded border px-1.5 py-0.5 text-[10px] font-medium leading-tight capitalize ${badgeStyle}`}>
          {statusText}
        </span>
      </div>

      {/* Goal Title */}
      <p
        className="mt-1 line-clamp-2 text-sm font-medium text-gray-100 group-hover:text-blue-300"
        title={goalText}
      >
        {goalText}
      </p>

      {/* Multiple Runs Badge and Chips */}
      {card.runsCount > 1 && (
        <div className="mt-2 flex items-center gap-1 border-t border-gray-800/60 pt-1.5">
          <span className="text-[9px] text-gray-500 font-medium">Runs ({card.runsCount}):</span>
          <div className="flex items-center gap-1 overflow-x-auto py-0.5">
            {card.sessions.map((s, idx) => {
              const runNum = idx + 1
              const isLatest = idx === card.sessions.length - 1
              const st = s.status
              const runColor =
                st === "completed"
                  ? "bg-emerald-500/20 text-emerald-300 border-emerald-500/30"
                  : st === "failed"
                    ? "bg-red-500/20 text-red-300 border-red-500/30"
                    : st === "verifying"
                      ? "bg-amber-500/20 text-amber-300 border-amber-500/30"
                      : st === "running"
                        ? "bg-blue-500/20 text-blue-300 border-blue-500/30"
                        : "bg-gray-800 text-gray-400 border-gray-700"
              return (
                <button
                  key={s.id}
                  type="button"
                  onClick={(e) => {
                    e.stopPropagation()
                    onOpenSession(s.id)
                  }}
                  className={`rounded border px-1.5 py-0.5 text-[9px] font-mono transition-colors hover:brightness-125 ${runColor} ${
                    isLatest ? "font-bold ring-1 ring-blue-500/40" : ""
                  }`}
                  title={`Run #${runNum}: ${s.status}`}
                >
                  #{runNum} {st === "completed" ? "✓" : st === "failed" ? "✕" : st === "running" ? "⚡" : ""}
                </button>
              )
            })}
          </div>
        </div>
      )}

      {latest.output_summary && latest.status === "completed" && (
        <p className="mt-1 rounded border border-gray-800/40 bg-gray-950/40 px-1.5 py-0.5 text-[10px] italic text-gray-400 line-clamp-1">
          {latest.output_summary.replace(/[*_#]/g, "")}
        </p>
      )}

      {/* Quick Action Bar */}
      <div className="mt-2.5 flex items-center justify-between gap-1.5 border-t border-gray-800/80 pt-1.5">
        {isProposed && onAssignProvider ? (
          <select
            aria-label="Agent"
            title="Change the agent. The goal stays staged."
            value={currentAgent}
            onClick={(event) => event.stopPropagation()}
            onMouseDown={(event) => event.stopPropagation()}
            onChange={(event) => {
              event.stopPropagation()
              onAssignProvider(latest.id, event.target.value)
            }}
            className="min-w-0 max-w-[8rem] truncate rounded border border-gray-700 bg-gray-950 px-1 py-0.5 text-[10px] text-gray-200"
          >
            {agentChoices.map((option) => (
              <option key={option.id} value={option.id}>{option.label}</option>
            ))}
          </select>
        ) : (
          <span className="min-w-0 truncate text-[10px] text-gray-400 font-mono">
            {latest.agent_name || latest.agent_provider
              ? `🤖 ${latest.agent_name || latest.agent_provider}`
              : "🤖 orchestrated"}
          </span>
        )}

        <div className="flex flex-shrink-0 items-center gap-1 whitespace-nowrap" onClick={(e) => e.stopPropagation()}>
          {isArchived && onUnarchiveCard ? (
            <button
              type="button"
              disabled={isArchiving}
              onClick={() => onUnarchiveCard(card)}
              className="rounded border border-gray-700 bg-gray-800 px-2 py-0.5 text-[10px] text-gray-200 hover:bg-gray-700 disabled:opacity-50 whitespace-nowrap transition-colors"
              title="Restore goal to active board"
            >
              {isArchiving ? "Restoring…" : "↩ Restore"}
            </button>
          ) : (
            <>
              {isProposed && (
                <button
                  type="button"
                  disabled={isStarting}
                  onClick={() => onStartSession(latest.id)}
                  className="rounded bg-purple-600 px-2 py-0.5 text-[10px] font-semibold text-white hover:bg-purple-500 disabled:opacity-50 whitespace-nowrap transition-colors"
                >
                  {isStarting ? "Starting…" : "▶ Start"}
                </button>
              )}

              {isVerifying && (
                <>
                  {loop && loop.status !== "passed" && (
                    <button
                      type="button"
                      disabled={isStarting}
                      onClick={() => onStartSession(latest.id)}
                      className="rounded border border-blue-500/40 bg-blue-950/40 px-2 py-0.5 text-[10px] font-semibold text-blue-200 hover:bg-blue-900/50 disabled:opacity-50 whitespace-nowrap transition-colors"
                      title="Retry this goal session"
                    >
                      ↺ Retry
                    </button>
                  )}
                  <button
                    type="button"
                    onClick={() => onOpenSession(latest.id)}
                    className="rounded bg-amber-600 px-2 py-0.5 text-[10px] font-semibold text-white hover:bg-amber-500 whitespace-nowrap transition-colors"
                  >
                    🔍 Review
                  </button>
                </>
              )}

              {isWaiting && (
                <>
                  <button
                    type="button"
                    disabled={isStarting}
                    onClick={() => onStartSession(latest.id)}
                      className="rounded border border-blue-500/40 bg-blue-950/40 px-2 py-0.5 text-[10px] font-semibold text-blue-200 hover:bg-blue-900/50 disabled:opacity-50 whitespace-nowrap transition-colors"
                    title="Retry this goal session"
                  >
                    ↺ Retry
                  </button>
                  <button
                    type="button"
                    onClick={() => {
                      if (latest.terminal_ids?.[0] && onOpenTerminal) {
                        onOpenTerminal(latest.terminal_ids[0])
                      } else {
                        onOpenSession(latest.id)
                      }
                    }}
                    className="rounded bg-yellow-600 px-2 py-0.5 text-[10px] font-semibold text-white hover:bg-yellow-500 whitespace-nowrap transition-colors"
                  >
                    💬 Input
                  </button>
                </>
              )}

              {isFailed && (
                <>
                  <button
                    type="button"
                    disabled={isStarting}
                    onClick={() => onStartSession(latest.id)}
                    className="rounded bg-red-600 px-2 py-0.5 text-[10px] font-semibold text-white hover:bg-red-500 disabled:opacity-50 whitespace-nowrap transition-colors"
                  >
                    ↺ Retry
                  </button>
                  {onNewRun && (
                    <button
                      type="button"
                      onClick={() => onNewRun(card)}
                      className="rounded border border-gray-700 bg-gray-800 px-1.5 py-0.5 text-[10px] text-gray-300 hover:bg-gray-700 whitespace-nowrap transition-colors"
                      title="Launch follow-up run on this goal"
                    >
                      + Run
                    </button>
                  )}
                </>
              )}

              {latest.status === "completed" && onNewRun && (
                <button
                  type="button"
                  onClick={() => onNewRun(card)}
                  className="rounded border border-emerald-500/40 bg-emerald-950/30 px-1.5 py-0.5 text-[10px] text-emerald-300 hover:bg-emerald-900/40 whitespace-nowrap transition-colors"
                  title="Launch follow-up run"
                >
                  + Run
                </button>
              )}

              {latest.status === "running" && latest.terminal_ids?.[0] && (
                <button
                  type="button"
                  onClick={() => {
                    const tid = latest.terminal_ids[0]
                    if (onOpenTerminal) onOpenTerminal(tid)
                    else useTerminalStore.getState().setActiveTerminalId(tid)
                  }}
                  className="rounded border border-gray-700 bg-gray-800 px-1.5 py-0.5 text-[10px] font-mono text-gray-300 hover:bg-gray-700 whitespace-nowrap transition-colors"
                >
                  &gt;_ Term
                </button>
              )}

              {canArchive && onArchiveCard && (
                <button
                  type="button"
                  disabled={isArchiving}
                  onClick={() => onArchiveCard(card)}
                  className="rounded border border-gray-700/80 bg-gray-800/80 px-1.5 py-0.5 text-[10px] text-gray-400 hover:border-gray-600 hover:bg-gray-700 hover:text-gray-200 disabled:opacity-50 whitespace-nowrap transition-colors"
                  title="Archive goal"
                  aria-label="Archive goal"
                >
                  {isArchiving ? "…" : "📦"}
                </button>
              )}
            </>
          )}
        </div>
      </div>
      </div>
    </div>
  )
}
