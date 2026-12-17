import { create } from "zustand"

export interface PendingVoiceAction {
  id: string
  label: string
  delayMs: number
  onConfirm: () => void | Promise<void>
}

interface VoiceActionStore {
  pending: PendingVoiceAction | null
  schedule: (label: string, onConfirm: () => void | Promise<void>, delayMs?: number) => void
  cancel: () => void
  confirmNow: () => void
}

let activeTimer: ReturnType<typeof setTimeout> | null = null

function clearTimer() {
  if (activeTimer) {
    clearTimeout(activeTimer)
    activeTimer = null
  }
}

export const useVoiceActionStore = create<VoiceActionStore>((set, get) => ({
  pending: null,

  schedule: (label, onConfirm, delayMs = 2000) => {
    clearTimer()
    const id = `${Date.now()}-${Math.random().toString(36).slice(2, 6)}`
    set({ pending: { id, label, delayMs, onConfirm } })
    activeTimer = setTimeout(() => {
      activeTimer = null
      const current = get().pending
      if (!current || current.id !== id) return
      set({ pending: null })
      void current.onConfirm()
    }, delayMs)
  },

  cancel: () => {
    clearTimer()
    set({ pending: null })
  },

  confirmNow: () => {
    clearTimer()
    const current = get().pending
    set({ pending: null })
    if (current) {
      void current.onConfirm()
    }
  },
}))
