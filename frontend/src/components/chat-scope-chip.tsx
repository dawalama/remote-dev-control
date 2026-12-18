import { ArrowUpRight } from "lucide-react"
import { Button } from "@/components/ui/button"
import { useChannelStore } from "@/stores/channel-store"

/**
 * Compact HomeBase / open-workstream scope chip for the control-room chat surface.
 */
export function ChatScopeChip({ compact = false }: { compact?: boolean }) {
  const channels = useChannelStore((s) => s.channels)
  const activeChannelId = useChannelStore((s) => s.activeChannelId)
  const selectChannel = useChannelStore((s) => s.selectChannel)

  const isHomebase = !activeChannelId || activeChannelId === "ch-system"
  const active = channels.find((c) => c.id === activeChannelId)
  const label = active?.name?.replace(/^#/, "") || "workstream"

  return (
    <div className="flex min-w-0 items-center gap-2 text-xs">
      <span className="shrink-0 text-gray-400">{isHomebase ? "Scope" : "Workstream"}</span>
      <span className="truncate font-medium text-gray-100">{isHomebase ? "HomeBase" : label}</span>
      {!isHomebase && (
        <Button variant="utility" size={compact ? "sm" : "toolbar"} className="text-xs"
          onClick={() => selectChannel("ch-system")} title="Switch to HomeBase overview">
          HomeBase <ArrowUpRight className="size-3.5" />
        </Button>
      )}
    </div>
  )
}
