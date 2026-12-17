import { useState, useEffect, useRef } from "react"
import { QRCodeSVG } from "qrcode.react"
import { useAuthStore } from "@/stores/auth-store"

/**
 * Desktop login page shows this: creates a pairing session, displays QR code.
 * Phone scans QR → opens /app/pair-approve?id=xxx → phone approves → desktop gets token.
 */
export function PairDeviceQR({ onClose }: { onClose: () => void }) {
  const login = useAuthStore((s) => s.login)
  const [mode, setMode] = useState<"pin" | "qr">("pin")
  const [pin, setPin] = useState(() => {
    const params = new URLSearchParams(window.location.search)
    return (params.get("pair_pin") || "").replace(/\D/g, "").slice(0, 6)
  })
  const [claiming, setClaiming] = useState(false)
  const [sessionId, setSessionId] = useState<string | null>(null)
  const [error, setError] = useState("")
  const pollRef = useRef<ReturnType<typeof setInterval> | null>(null)
  const appBase = window.location.pathname.startsWith("/app") ? "/app" : ""

  const handleClaimPin = async (e: React.FormEvent) => {
    e.preventDefault()
    const clean = pin.replace(/\D/g, "")
    if (clean.length !== 6) {
      setError("Enter all 6 digits")
      return
    }
    setClaiming(true)
    setError("")
    try {
      const base = `${window.location.protocol}//${window.location.host}`
      const res = await fetch(`${base}/auth/pair/claim`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          pin: clean,
          device_name: navigator.userAgent.includes("iPhone")
            ? "iPhone"
            : navigator.userAgent.includes("Android")
              ? "Android"
              : "Browser",
        }),
      })
      const data = await res.json().catch(() => ({}))
      if (!res.ok || !data.token) {
        setError(data.detail || "Invalid or expired PIN")
      } else {
        login(data.token)
      }
    } catch {
      setError("Failed to connect to server")
    } finally {
      setClaiming(false)
    }
  }

  // Create pairing session on mount
  useEffect(() => {
    const base = `${window.location.protocol}//${window.location.host}`
    fetch(`${base}/auth/pair`, { method: "POST" })
      .then((r) => r.json())
      .then((data) => setSessionId(data.id))
      .catch(() => setError("Failed to create pairing session"))
  }, [])

  // Poll for completion
  useEffect(() => {
    if (!sessionId) return
    const base = `${window.location.protocol}//${window.location.host}`

    pollRef.current = setInterval(async () => {
      try {
        const res = await fetch(`${base}/auth/pair/${sessionId}`)
        const data = await res.json()
        if (data.status === "complete" && data.token) {
          if (pollRef.current) clearInterval(pollRef.current)
          login(data.token)
        }
      } catch {
        // ignore poll errors
      }
    }, 2000)

    return () => {
      if (pollRef.current) clearInterval(pollRef.current)
    }
  }, [sessionId, login])

  const pairUrl = sessionId
    ? `${window.location.protocol}//${window.location.host}${appBase}/pair-approve?id=${sessionId}`
    : ""

  return (
    <div
      className="fixed inset-0 z-[200] flex items-center justify-center bg-black/60"
      onClick={(e) => e.target === e.currentTarget && onClose()}
    >
      <div className="bg-gray-800 rounded-xl w-[340px] p-6 shadow-2xl">
        <h2 className="text-lg font-bold text-gray-100 text-center mb-1">
          Pair Device
        </h2>
        <div className="grid grid-cols-2 gap-1 bg-gray-900 p-1 rounded-lg mb-4">
          <button
            type="button"
            onClick={() => { setMode("pin"); setError("") }}
            className={`py-1.5 text-xs font-medium rounded-md transition-colors ${
              mode === "pin" ? "bg-blue-600 text-white" : "text-gray-400 hover:text-gray-200"
            }`}
          >
            6-Digit PIN
          </button>
          <button
            type="button"
            onClick={() => { setMode("qr"); setError("") }}
            className={`py-1.5 text-xs font-medium rounded-md transition-colors ${
              mode === "qr" ? "bg-blue-600 text-white" : "text-gray-400 hover:text-gray-200"
            }`}
          >
            Scan QR
          </button>
        </div>

        {mode === "pin" ? (
          <form onSubmit={handleClaimPin} className="space-y-3 mb-4">
            <p className="text-xs text-gray-400 text-center">
              Open <strong>Paired Devices</strong> on a logged-in device to generate a 6-digit PIN.
            </p>
            <input
              type="text"
              inputMode="numeric"
              pattern="[0-9]*"
              maxLength={6}
              value={pin}
              onChange={(e) => setPin(e.target.value.replace(/\D/g, "").slice(0, 6))}
              placeholder="000000"
              autoFocus
              className="w-full text-center font-mono text-2xl tracking-[0.4em] py-3 bg-gray-900 border border-gray-700 rounded-lg text-gray-100 outline-none focus:border-blue-500"
            />
            {error && <p className="text-xs text-red-400 text-center">{error}</p>}
            <button
              type="submit"
              disabled={claiming || pin.length !== 6}
              className="w-full py-2.5 text-sm font-medium rounded-lg bg-blue-600 hover:bg-blue-500 disabled:opacity-40 text-white transition-colors"
            >
              {claiming ? "Pairing..." : "Pair Device"}
            </button>
          </form>
        ) : (
          <>
            <p className="text-xs text-gray-400 text-center mb-4">
              Scan to connect a Node to this HomeBase. Use a device that is already logged in.
            </p>

            {error ? (
              <p className="text-xs text-red-400 text-center py-8">{error}</p>
            ) : !sessionId ? (
              <p className="text-xs text-gray-500 text-center py-8 animate-pulse">
                Creating pairing session...
              </p>
            ) : (
              <>
                {/* QR Code */}
                <div className="flex justify-center mb-4">
                  <div className="bg-white p-3 rounded-lg">
                    <QRCodeSVG
                      value={pairUrl}
                      size={200}
                      level="M"
                      bgColor="#ffffff"
                      fgColor="#000000"
                    />
                  </div>
                </div>

                {/* Waiting indicator */}
                <div className="flex items-center justify-center gap-2 mb-4">
                  <span className="w-2 h-2 rounded-full bg-blue-400 animate-pulse" />
                  <span className="text-xs text-gray-400">
                    Waiting for approval...
                  </span>
                </div>
              </>
            )}
          </>
        )}

        <button
          className="w-full py-2 text-sm rounded-lg bg-gray-700 text-gray-300 hover:bg-gray-600"
          onClick={onClose}
        >
          Cancel
        </button>
      </div>
    </div>
  )
}

