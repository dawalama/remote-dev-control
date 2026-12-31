import { useCallback, useRef, useState } from "react"
import { api } from "@/lib/api"
import { useMountEffect } from "@/hooks/use-mount-effect"

export type PushToTalkStatus = "idle" | "recording" | "transcribing"

interface TranscribeResponse {
  transcript: string
  confidence: number
  provider?: string
  ms?: number
}

interface UsePushToTalkOptions {
  /** Called when a non-empty transcript is produced after releasing the button */
  onTranscript: (text: string, meta: { provider?: string; ms?: number }) => void
  /** Optional toast callback for micro-tap hints and errors */
  onNotice?: (message: string, level: "info" | "warning" | "error") => void
  /** Slide-left distance in px to cancel recording (default 55) */
  cancelThresholdPx?: number
}

function pickSupportedMimeType(): string {
  if (typeof MediaRecorder === "undefined" || typeof MediaRecorder.isTypeSupported !== "function") {
    return ""
  }
  const candidates = [
    "audio/webm;codecs=opus",
    "audio/webm",
    "audio/mp4",
    "audio/ogg;codecs=opus",
  ]
  for (const mime of candidates) {
    if (MediaRecorder.isTypeSupported(mime)) return mime
  }
  return ""
}

function vibrate(pattern: number | number[]) {
  try {
    if (typeof navigator !== "undefined" && typeof navigator.vibrate === "function") {
      navigator.vibrate(pattern)
    }
  } catch {
    // Ignore on browsers without vibration support
  }
}

/**
 * Push-to-Talk voice hook backed by MediaRecorder (Opus/MP4) + POST /stt/transcribe.
 *
 * Designed for mobile Safari/Chrome reliability:
 * - Single clear gesture: press & hold to record, release to send, slide left to cancel
 * - No deprecated ScriptProcessorNode or persistent WebSocket audio stream
 * - Automatic Wake Lock while recording and haptic feedback on state transitions
 */
export function usePushToTalk(options: UsePushToTalkOptions) {
  const { onTranscript, onNotice, cancelThresholdPx = 55 } = options

  const [status, setStatus] = useState<PushToTalkStatus>("idle")
  const [durationMs, setDurationMs] = useState(0)
  const [cancelling, setCancelling] = useState(false)

  const generation = useRef(0)
  const recorderRef = useRef<MediaRecorder | null>(null)
  const streamRef = useRef<MediaStream | null>(null)
  const chunksRef = useRef<BlobPart[]>([])
  const startedAtRef = useRef<number>(0)
  const timerRef = useRef<ReturnType<typeof setInterval> | null>(null)
  const startXRef = useRef<number>(0)
  const cancelledRef = useRef<boolean>(false)
  const activePointerIdRef = useRef<number | null>(null)
  const wakeLockRef = useRef<{ release: () => Promise<void> } | null>(null)

  const releaseResources = useCallback(() => {
    if (timerRef.current) {
      clearInterval(timerRef.current)
      timerRef.current = null
    }
    if (streamRef.current) {
      streamRef.current.getTracks().forEach((t) => t.stop())
      streamRef.current = null
    }
    if (wakeLockRef.current) {
      void wakeLockRef.current.release().catch(() => undefined)
      wakeLockRef.current = null
    }
    recorderRef.current = null
    activePointerIdRef.current = null
  }, [])

  useMountEffect(() => {
    return () => {
      generation.current++
      cancelledRef.current = true
      try {
        if (recorderRef.current && recorderRef.current.state !== "inactive") {
          recorderRef.current.stop()
        }
      } catch {
        // Ignore teardown errors
      }
      releaseResources()
    }
  })

  const startRecording = useCallback(async (clientX: number, pointerId: number) => {
    if (status !== "idle" || activePointerIdRef.current !== null) return
    const attempt = ++generation.current
    if (!navigator.mediaDevices?.getUserMedia || typeof MediaRecorder === "undefined") {
      onNotice?.("Voice recording is not supported in this browser", "error")
      return
    }

    cancelledRef.current = false
    setCancelling(false)
    startXRef.current = clientX
    activePointerIdRef.current = pointerId
    chunksRef.current = []

    try {
      const stream = await navigator.mediaDevices.getUserMedia({
        audio: {
          echoCancellation: true,
          noiseSuppression: true,
          autoGainControl: true,
        },
      })

      // User may have released while waiting for mic permission prompt
      if (attempt !== generation.current || activePointerIdRef.current !== pointerId) {
        stream.getTracks().forEach((t) => t.stop())
        return
      }

      streamRef.current = stream
      const mimeType = pickSupportedMimeType()
      const recorder = mimeType
        ? new MediaRecorder(stream, { mimeType })
        : new MediaRecorder(stream)
      recorderRef.current = recorder

      recorder.ondataavailable = (ev) => {
        if (ev.data && ev.data.size > 0) {
          chunksRef.current.push(ev.data)
        }
      }

      recorder.onstop = async () => {
        if (attempt !== generation.current) return
        const wasCancelled = cancelledRef.current
        const elapsed = Date.now() - startedAtRef.current
        const chunks = chunksRef.current
        const effectiveMime = recorder.mimeType || mimeType || "audio/webm"
        releaseResources()
        setDurationMs(0)
        setCancelling(false)

        if (wasCancelled) {
          vibrate([10, 30, 10])
          setStatus("idle")
          return
        }

        if (elapsed < 250 || chunks.length === 0) {
          onNotice?.("Hold the microphone a little longer", "info")
          setStatus("idle")
          return
        }

        const blob = new Blob(chunks, { type: effectiveMime })
        if (blob.size < 256) {
          setStatus("idle")
          return
        }

        setStatus("transcribing")
        try {
          const result = await api<TranscribeResponse>("/stt/transcribe", {
            method: "POST",
            headers: { "Content-Type": effectiveMime },
            body: blob,
          })
          if (attempt !== generation.current) return
          const transcript = (result?.transcript || "").trim()
          if (transcript) {
            vibrate(10)
            onTranscript(transcript, {
              provider: result.provider,
              ms: result.ms,
            })
          } else {
            onNotice?.("Didn't catch that — try again", "info")
          }
        } catch (err) {
          if (attempt !== generation.current) return
          const msg = err instanceof Error ? err.message : "Transcription failed"
          onNotice?.(msg, "error")
        } finally {
          setStatus("idle")
        }
      }

      startedAtRef.current = Date.now()
      setDurationMs(0)
      setStatus("recording")
      vibrate(15)

      if ("wakeLock" in navigator) {
        const nav = navigator as Navigator & {
          wakeLock?: { request: (type: "screen") => Promise<{ release: () => Promise<void> }> }
        }
        void nav.wakeLock?.request("screen").then((lock) => {
          if (recorderRef.current === recorder) wakeLockRef.current = lock
          else void lock.release().catch(() => undefined)
        }).catch(() => undefined)
      }

      timerRef.current = setInterval(() => {
        setDurationMs(Date.now() - startedAtRef.current)
      }, 100)

      recorder.start(250)
    } catch {
      if (attempt !== generation.current) return
      releaseResources()
      setStatus("idle")
      onNotice?.("Microphone permission denied", "error")
    }
  }, [status, releaseResources, onNotice, onTranscript])

  const finishRecording = useCallback((cancel: boolean) => {
    if (cancel) {
      cancelledRef.current = true
    }
    activePointerIdRef.current = null
    const rec = recorderRef.current
    if (rec && rec.state !== "inactive") {
      try {
        rec.stop()
      } catch {
        releaseResources()
        setStatus("idle")
      }
    } else if (cancel) {
      releaseResources()
      setCancelling(false)
      setStatus("idle")
    }
  }, [releaseResources])

  const onPointerDown = useCallback((e: React.PointerEvent) => {
    if (e.button !== 0 || !e.isPrimary) return
    e.preventDefault()
    try {
      ;(e.currentTarget as HTMLElement).setPointerCapture(e.pointerId)
    } catch {
      // Ignore if pointer capture unavailable
    }
    void startRecording(e.clientX, e.pointerId)
  }, [startRecording])

  const onPointerMove = useCallback((e: React.PointerEvent) => {
    if (activePointerIdRef.current !== e.pointerId) return
    const dx = startXRef.current - e.clientX
    const shouldCancel = dx >= cancelThresholdPx
    cancelledRef.current = shouldCancel
    setCancelling(shouldCancel)
  }, [cancelThresholdPx])

  const onPointerUp = useCallback((e: React.PointerEvent) => {
    if (activePointerIdRef.current !== e.pointerId) return
    finishRecording(cancelledRef.current)
  }, [finishRecording])

  const onPointerCancel = useCallback((e: React.PointerEvent) => {
    if (activePointerIdRef.current !== e.pointerId) return
    finishRecording(true)
  }, [finishRecording])

  return {
    status,
    durationMs,
    cancelling,
    cancel: () => finishRecording(true),
    buttonProps: {
      onPointerDown,
      onPointerMove,
      onPointerUp,
      onPointerCancel,
      onLostPointerCapture: onPointerCancel,
      onKeyDown: (e: React.KeyboardEvent) => {
        if (e.key === "Escape" && activePointerIdRef.current !== null) finishRecording(true)
        if (e.key !== " " && e.key !== "Enter") return
        e.preventDefault()
        if (!e.repeat) void startRecording(0, -1)
      },
      onKeyUp: (e: React.KeyboardEvent) => {
        if ((e.key === " " || e.key === "Enter") && activePointerIdRef.current === -1) finishRecording(false)
      },
      onBlur: () => {
        if (activePointerIdRef.current === -1) finishRecording(true)
      },
      onContextMenu: (e: React.MouseEvent) => e.preventDefault(),
    },
  }
}
