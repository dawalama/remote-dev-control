import { useRef, useState } from "react"
import { QRCodeSVG } from "qrcode.react"
import { useMountEffect } from "@/hooks/use-mount-effect"
import { POST } from "@/lib/api"
import { useAuthStore } from "@/stores/auth-store"

interface Invitation {
  code: string
  pin: string
  expires_in: number
}

export function PairInvitation({ onDone }: { onDone: () => void }) {
  const [invite, setInvite] = useState<Invitation | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState("")
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null)
  useMountEffect(() => () => {
    if (timer.current) clearTimeout(timer.current)
  })

  const generate = async () => {
    setBusy(true)
    setError("")
    try {
      const next = await POST<Invitation>("/auth/pair/pin")
      setInvite(next)
      if (timer.current) clearTimeout(timer.current)
      timer.current = setTimeout(() => {
        setInvite(null)
        setError("Invitation expired. Generate a new one to pair.")
      }, next.expires_in * 1000)
    } catch {
      setError("Could not create an invitation. Try again on the original device.")
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="space-y-3 rounded-xl border border-gray-700 bg-gray-800 p-4 text-center text-xs text-gray-300">
      {invite && (
        <>
          <p>Scan on the new device, then enter this PIN within 5 minutes.</p>
          <QRCodeSVG className="mx-auto rounded-lg" size={184} marginSize={4}
            value={`${window.location.origin}/app/#pair=${invite.code}`} />
          <div className="text-2xl tracking-widest font-mono text-blue-300">{invite.pin}</div>
          <p>Can’t scan? Open this server on the new device, select Pair from another device and enter code <strong className="font-mono">{invite.code}</strong> and the PIN.</p>
          <button type="button" className="mr-3 underline" onClick={onDone}>Done</button>
        </>
      )}
      <button type="button" disabled={busy} onClick={generate} className="rounded-lg bg-blue-600 px-4 py-2 text-white hover:bg-blue-500 disabled:opacity-50">
        {busy ? "Generating…" : invite ? "Replace invitation" : "Pair a device"}
      </button>
      {error && <p role="alert" className="text-red-300">{error}</p>}
    </div>
  )
}

export function pairingCode() {
  return /^#pair=([a-f0-9]{12})$/.exec(window.location.hash)?.[1] ?? ""
}

export function PairDevice({ onClose }: { onClose: () => void }) {
  const login = useAuthStore((s) => s.login)
  const [code, setCode] = useState(pairingCode)
  const [pin, setPin] = useState("")
  const [claiming, setClaiming] = useState(false)
  const [error, setError] = useState("")

  const claim = async (e: React.FormEvent) => {
    e.preventDefault()
    setClaiming(true)
    setError("")
    try {
      const res = await fetch("/auth/pair/claim", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          code, pin,
          device_name: /iPhone|Android/.exec(navigator.userAgent)?.[0] ?? "Browser",
        }),
      })
      const data = await res.json()
      if (!res.ok || !data.token) {
        setError("Check the code and PIN or generate a new invitation.")
      } else {
        onClose()
        login(data.token)
      }
    } catch {
      setError("Failed to connect to server")
    } finally {
      setClaiming(false)
    }
  }

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 p-4">
      <form role="dialog" aria-label="Pair device" onSubmit={claim} className="w-full max-w-sm rounded-xl bg-gray-900 border border-gray-700 p-5 space-y-4 text-sm text-gray-200">
        <h2 className="text-lg font-semibold">Pair device</h2>
        <p>Use the invitation from Paired devices on your signed-in device.</p>
        {!pairingCode() && (
          <label className="block">Invitation code
            <input required autoFocus autoCapitalize="none" maxLength={12} pattern="[a-f0-9]{12}" value={code}
              onChange={(e) => setCode(e.target.value.trim().toLowerCase())}
              className="block w-full mt-1 rounded bg-gray-800 p-3 font-mono" />
          </label>
        )}
        <label className="block">6-digit PIN
          <input required autoFocus={!!pairingCode()} inputMode="numeric" autoComplete="one-time-code" maxLength={6} pattern="[0-9]{6}" value={pin}
            onChange={(e) => setPin(e.target.value.replace(/\D/g, ""))}
            className="block w-full mt-1 rounded bg-gray-800 p-3 tracking-widest text-center text-xl" />
        </label>
        {error && <p role="alert" className="text-red-300">{error}</p>}
        <div className="flex justify-end gap-4">
          <button type="button" disabled={claiming} onClick={onClose}>Cancel</button>
          <button disabled={claiming} className="rounded-lg bg-blue-600 px-4 py-2 text-white">{claiming ? "Pairing…" : "Pair device"}</button>
        </div>
      </form>
    </div>
  )
}
