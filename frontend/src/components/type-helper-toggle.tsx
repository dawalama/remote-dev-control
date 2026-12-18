import { useUIStore } from "@/stores/ui-store"

export function TypeHelperToggle() {
  const enabled = useUIStore((s) => s.typeHelper)
  const setTypeHelper = useUIStore((s) => s.setTypeHelper)
  return (
    <button type="button" role="switch" aria-label="Type helper" aria-checked={enabled}
      onClick={() => setTypeHelper(!enabled)}
      className="flex w-full items-center justify-between gap-3 min-h-11 px-3 text-sm text-gray-200">
      <span>Type helper</span>
      <span className={`rounded-full px-3 py-1 text-xs font-medium ${enabled ? "bg-blue-600 text-white" : "bg-gray-700 text-gray-300"}`}>
        {enabled ? "On" : "Off"}
      </span>
    </button>
  )
}
