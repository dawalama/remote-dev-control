import { create } from "zustand"
import { GET, setToken, clearToken, setOnUnauthorized } from "@/lib/api"

export type UserRole = "admin" | "operator" | "viewer" | "agent"

interface AuthMeResponse {
  id: string
  name: string
  role: UserRole
  permissions?: string[]
  device_name?: string | null
  parent_token_id?: string | null
  is_parent?: boolean
}

interface AuthState {
  isAuthenticated: boolean
  role: UserRole | null
  tokenName: string | null
  permissions: string[]
  identityLoaded: boolean
  login: (token: string) => void
  logout: () => void
  loadIdentity: () => Promise<void>
  hasPermission: (permission: string) => boolean
  isAdmin: () => boolean
}

export const useAuthStore = create<AuthState>((set, get) => {
  const store: AuthState = {
    isAuthenticated: !!localStorage.getItem("rdc_token"),
    role: null,
    tokenName: null,
    permissions: [],
    identityLoaded: false,

    loadIdentity: async () => {
      if (!localStorage.getItem("rdc_token")) {
        set({ role: null, tokenName: null, permissions: [], identityLoaded: true })
        return
      }
      try {
        const me = await GET<AuthMeResponse>("/auth/me")
        if (me) {
          set({
            role: me.role,
            tokenName: me.name || null,
            permissions: Array.isArray(me.permissions) ? me.permissions : [],
            identityLoaded: true,
          })
        }
      } catch {
        set({ identityLoaded: true })
      }
    },

    hasPermission: (permission: string) => {
      const { role, permissions } = get()
      if (role === "admin") return true
      return permissions.includes(permission)
    },

    isAdmin: () => get().role === "admin",

    login: (token: string) => {
      setToken(token)
      set({ isAuthenticated: true, identityLoaded: false })
      void get().loadIdentity()
    },

    logout: () => {
      clearToken()
      set({
        isAuthenticated: false,
        role: null,
        tokenName: null,
        permissions: [],
        identityLoaded: false,
      })
    },
  }

  // Wire up global 401 handler
  setOnUnauthorized(() => store.logout())

  return store
})
