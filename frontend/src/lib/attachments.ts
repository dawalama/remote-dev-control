import { DELETE as DEL } from "@/lib/api"
import { useUIStore } from "@/stores/ui-store"

export interface ContextSnapshot {
  id: string
  project?: string
  title?: string
  description?: string
  url?: string
  timestamp: string
  screenshot_path?: string
}

export function contextName(ctx: ContextSnapshot) {
  return ctx.title || ctx.description || ctx.url || "Untitled attachment"
}

export function isImage(ctx: ContextSnapshot) {
  return /\.(png|jpe?g|webp|gif|avif)$/i.test(ctx.screenshot_path || "")
}

export async function deleteContext(ctx: ContextSnapshot) {
  if (!window.confirm(`Delete “${contextName(ctx)}” and its stored files? This cannot be undone.`)) return false
  await DEL(`/context/${encodeURIComponent(ctx.id)}`)
  return true
}

export async function copyContextPath(ctx: ContextSnapshot) {
  const toast = useUIStore.getState().toast
  try {
    await navigator.clipboard.writeText(ctx.screenshot_path || `/context/${ctx.id}/screenshot`)
    toast("Path copied", "success")
  } catch {
    toast("Could not copy the path", "error")
  }
}
