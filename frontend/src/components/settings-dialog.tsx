import { Dialog } from "radix-ui"
import { X } from "lucide-react"
import { Button } from "@/components/ui/button"

export function SettingsDialog({ title, onClose, children, busy = false }: {
  title: string
  onClose: () => void
  children: React.ReactNode
  busy?: boolean
}) {
  return (
    <Dialog.Root open onOpenChange={(open) => { if (!open && !busy) onClose() }}>
      <Dialog.Portal>
        <Dialog.Overlay className="fixed inset-0 z-[170] grid place-items-center bg-black/60 p-2 sm:p-4" onClick={(e) => e.stopPropagation()}>
          <Dialog.Content
            aria-describedby={undefined}
            aria-busy={busy}
            className="flex min-w-0 w-full max-w-xl max-h-[92dvh] flex-col rounded-lg border border-gray-700 bg-gray-800 text-gray-200 shadow-xl outline-none"
            onKeyDown={(e) => e.stopPropagation()}
          >
            <div className="flex shrink-0 items-center justify-between gap-2 border-b border-gray-700 px-4 py-2">
              <Dialog.Title className="truncate text-sm font-semibold">{title}</Dialog.Title>
              <Dialog.Close asChild>
                <Button variant="utility" size="toolbar" disabled={busy} aria-label="Close"><X /></Button>
              </Dialog.Close>
            </div>
            {children}
          </Dialog.Content>
        </Dialog.Overlay>
      </Dialog.Portal>
    </Dialog.Root>
  )
}
