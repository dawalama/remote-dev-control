import { useState } from "react"
import { Button } from "@/components/ui/button"
import { POST } from "@/lib/api"
import { useProjectStore } from "@/stores/project-store"
import { useUIStore } from "@/stores/ui-store"
import type { Collection } from "@/types"

export const DEFAULT_COLLECTION_ID = "general"

/** Active collections are the working set. An empty list means they have not loaded yet. */
export function isCollectionVisible(
  collectionId: string | null | undefined,
  collections: { id: string }[],
): boolean {
  if (collections.length === 0) return true
  return collections.some((c) => c.id === (collectionId || DEFAULT_COLLECTION_ID))
}

export function CollectionPicker({
  value,
  onChange,
  collections,
  onCreatingChange,
}: {
  value: string
  onChange: (id: string) => void
  onCreatingChange?: (creating: boolean) => void
  collections: Collection[]
}) {
  const toast = useUIStore((s) => s.toast)
  const loadCollections = useProjectStore((s) => s.loadCollections)
  const [creating, setCreatingState] = useState(false)
  const [newName, setNewName] = useState("")
  const [saving, setSaving] = useState(false)

  const setCreating = (value: boolean) => {
    setCreatingState(value)
    onCreatingChange?.(value)
    setNewName("")
  }

  const handleCreate = async () => {
    const name = newName.trim()
    if (!name) { toast("Name is required", "error"); return }
    setSaving(true)
    try {
      const created = await POST<Collection>("/collections", { name })
      toast(`Collection "${name}" created`, "success")
      await loadCollections()
      onChange(created.id)
      setCreating(false)
    } catch {
      toast("Failed to create collection", "error")
    } finally {
      setSaving(false)
    }
  }

  return (
    <div className="flex gap-1.5 items-center">
      {creating ? (
        <>
          <input
            className="input-cls min-w-0" aria-label="New collection name"
            value={newName}
            onChange={(e) => setNewName(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter") { e.preventDefault(); handleCreate() }
              if (e.key === "Escape") { e.stopPropagation(); setCreating(false) }
            }}
            placeholder="Collection name"
            autoFocus
            disabled={saving}
          />
          <Button type="button" size="toolbar" variant="action"
            onClick={handleCreate}
            disabled={saving || !newName.trim()}
          >
            {saving ? "Creating…" : "Create"}
          </Button>
          <Button type="button" size="toolbar" variant="utility"
            disabled={saving}
            onClick={() => setCreating(false)}
          >
            Cancel
          </Button>
        </>
      ) : (
        <>
          <select
            value={value}
            onChange={(e) => onChange(e.target.value)}
            className="input-cls min-w-0" aria-label="Collection"
          >
            <option value={DEFAULT_COLLECTION_ID}>
              {collections.find((c) => c.id === DEFAULT_COLLECTION_ID)?.name || "Unclassified"}
            </option>
            {collections.filter((c) => c.id !== DEFAULT_COLLECTION_ID && !c.archived_at).map((c) => (
              <option key={c.id} value={c.id}>{c.name}</option>
            ))}
            {!collections.some((c) => c.id === value && !c.archived_at) && value && value !== DEFAULT_COLLECTION_ID && (
              <option value={value}>Unavailable collection</option>
            )}
          </select>
          <Button type="button" size="toolbar" variant="utility"
            onClick={() => setCreating(true)}
            title="Create new collection"
          >
            + New
          </Button>
        </>
      )}
    </div>
  )
}
