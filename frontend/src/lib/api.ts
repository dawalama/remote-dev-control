const API_BASE = ""

// Called on 401 to force re-login
let onUnauthorized: (() => void) | null = null
export function setOnUnauthorized(fn: () => void) {
  onUnauthorized = fn
}

function getToken(): string | null {
  return localStorage.getItem("rdc_token")
}

export function setToken(token: string) {
  localStorage.setItem("rdc_token", token)
}

export function clearToken() {
  localStorage.removeItem("rdc_token")
}

export async function api<T = unknown>(
  path: string,
  options: RequestInit = {},
): Promise<T> {
  const token = getToken()
  const headers: Record<string, string> = {
    ...(options.headers as Record<string, string>),
  }
  if (token) {
    headers["Authorization"] = `Bearer ${token}`
  }
  if (options.body && typeof options.body === "string") {
    headers["Content-Type"] = "application/json"
  }

  const res = await fetch(`${API_BASE}${path}`, {
    ...options,
    headers,
  })

  if (!res.ok) {
    if (res.status === 401 && onUnauthorized) {
      onUnauthorized()
    }
    const text = await res.text().catch(() => "")
    throw new Error(`API ${res.status}: ${text || res.statusText}`)
  }

  const contentType = res.headers.get("content-type")
  if (contentType?.includes("application/json")) {
    return res.json() as Promise<T>
  }
  return res.text() as unknown as T
}

// Convenience methods
export const GET = <T = unknown>(path: string) => api<T>(path)
export const POST = <T = unknown>(path: string, body?: unknown) =>
  api<T>(path, {
    method: "POST",
    body: body ? JSON.stringify(body) : undefined,
  })
export const PATCH = <T = unknown>(path: string, body?: unknown) =>
  api<T>(path, {
    method: "PATCH",
    body: body ? JSON.stringify(body) : undefined,
  })
export const PUT = <T = unknown>(path: string, body?: unknown) =>
  api<T>(path, {
    method: "PUT",
    body: body ? JSON.stringify(body) : undefined,
  })
export const DELETE = <T = unknown>(path: string) =>
  api<T>(path, { method: "DELETE" })

export async function BLOB(path: string): Promise<Blob> {
  const token = getToken()
  const res = await fetch(path, { headers: token ? { Authorization: `Bearer ${token}` } : {} })
  if (!res.ok) throw new Error(`API ${res.status}: ${await res.text().catch(() => res.statusText)}`)
  return res.blob()
}

/** Extract a human-readable error message from API errors (unwrapping FastAPI `{"detail": "..."}`). */
export function extractApiError(err: unknown, fallback = "Request failed"): string {
  const raw = err instanceof Error ? err.message : typeof err === "string" ? err : ""
  if (!raw) return fallback
  const stripped = raw.replace(/^API\s+\d+:\s*/, "").trim()
  if (stripped.startsWith("{")) {
    try {
      const parsed = JSON.parse(stripped) as { detail?: unknown; error?: unknown; message?: unknown }
      const detail = parsed.detail ?? parsed.error ?? parsed.message
      if (typeof detail === "string" && detail.trim()) return detail.trim()
    } catch {
      // Not valid JSON; fall through to stripped text
    }
  }
  return stripped || fallback
}
