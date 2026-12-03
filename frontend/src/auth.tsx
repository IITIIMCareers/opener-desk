import { createContext, useCallback, useContext, useEffect, useState, type ReactNode } from "react";
import { api, ApiError, setCsrf } from "./api";

export type Role = "creator" | "brand" | "admin";
export type User = { id: string; email: string; role: Role; mfa_enabled: boolean; mfa_ok?: boolean };
type Ctx = { user: User | null; loading: boolean; refresh: () => Promise<void>; signOut: () => Promise<void>; setSession: (u: User, csrf: string) => void };
const AuthCtx = createContext<Ctx>(null!);
export const useAuth = () => useContext(AuthCtx);

export function AuthProvider({ children }: { children: ReactNode }) {
  const [user, setUser] = useState<User | null>(null);
  const [loading, setLoading] = useState(true);
  const refresh = useCallback(async () => {
    try {
      const r = await api<{ user: User; csrf_token: string }>("/auth/me");
      setCsrf(r.csrf_token); setUser(r.user);
    } catch (e) {
      if (!(e instanceof ApiError) || e.status !== 401) console.warn("session check failed");
      setUser(null); setCsrf("");
    } finally { setLoading(false); }
  }, []);
  useEffect(() => { void refresh(); }, [refresh]);
  const signOut = useCallback(async () => {
    try {
      await api("/auth/logout", { method: "POST", body: {} });
      setCsrf(""); setUser(null);
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) { setCsrf(""); setUser(null); return; }  // session was already gone
      await refresh();  // sign-out failed: show the truth (still signed in) rather than pretending
    }
  }, [refresh]);
  const setSession = (u: User, t: string) => { setCsrf(t); setUser(u); };
  return <AuthCtx.Provider value={{ user, loading, refresh, signOut, setSession }}>{children}</AuthCtx.Provider>;
}
