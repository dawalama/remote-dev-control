import { useRef, useCallback, useState } from "react"
import { useMountEffect } from "./use-mount-effect"
import { useOrchestrator } from "./use-orchestrator"
import { useChannelStore } from "@/stores/channel-store"

export function useWorkstreamVoice(opts: {
  channel: "desktop" | "mobile"
  onOpenTerminal?: (project: string, terminalId?: string) => void
  onCreateTask?: () => void
  onOpenBrowser?: () => void
  onOpenActivity?: () => void
  onOpenMenu?: () => void
  onEditProject?: () => void
  onSystemSettings?: () => void
  toast: (msg: string, level: "info" | "success" | "warning" | "error") => void
}) {
  const { toast } = opts
  const [voiceIndicator, setVoiceIndicator] = useState("")
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null)
  useMountEffect(() => () => {
    if (timer.current) clearTimeout(timer.current)
  })

  const orchestrator = useOrchestrator({
    channel: opts.channel,
    onOpenTerminal: opts.onOpenTerminal,
    onCreateTask: opts.onCreateTask,
    onOpenBrowser: opts.onOpenBrowser,
    onOpenActivity: opts.onOpenActivity,
    onOpenMenu: opts.onOpenMenu,
    onEditProject: opts.onEditProject,
    onSystemSettings: opts.onSystemSettings,
  })

  const handleOrchestratorSend = useCallback(async (text: string) => {
    const { activeChannelId, postMessage } = useChannelStore.getState()
    const result = await orchestrator.send(text)
    if (activeChannelId) {
      await postMessage(activeChannelId, text, "user")
      if (result?.response || result?.executed?.length) {
        const metadata: Record<string, unknown> = {}
        if (result?.executed?.length) {
          metadata.type = "action_results"
          metadata.actions = result.executed
          metadata.response = result.response || ""
        }
        if (result?.usage) metadata.usage = result.usage
        await postMessage(
          activeChannelId,
          result?.response || "Actions executed",
          "orchestrator",
          Object.keys(metadata).length > 0 ? metadata : undefined,
        )
      }
    } else if (result?.response) {
      toast(result.response, "info")
    }
  }, [orchestrator, toast])

  const submitTranscript = (text: string) => {
    const trimmed = text.trim()
    if (!trimmed) return
    setVoiceIndicator(trimmed)
    if (timer.current) clearTimeout(timer.current)
    timer.current = setTimeout(() => setVoiceIndicator(""), 2000)
    void handleOrchestratorSend(trimmed).catch(() => toast("Voice command failed", "error"))
  }

  return { voiceIndicator, submitTranscript }
}
