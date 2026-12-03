import { useEffect, useState, type FormEvent } from "react";
import { Link, Navigate, useNavigate, useSearchParams } from "react-router-dom";
import { api, ApiError } from "../api";
import { useAuth, type User } from "../auth";
import { Field, Notice } from "../ui";

function useForm() {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const run = async (fn: () => Promise<void>) => {
    setBusy(true); setError("");
    try { await fn(); } catch (e) { setError(e instanceof ApiError ? e.message : "Something went wrong. Please try again."); }
    finally { setBusy(false); }
  };
  return { busy, error, run };
}
export const homeFor = (u: User) => "/" + u.role;

export function Home() {
  const { user, loading } = useAuth();
  if (loading) return <div className="spin" role="status">Loading…</div>;
  return <Navigate to={user ? homeFor(user) : "/login"} replace />;
}

export function Login() {
  const nav = useNavigate(); const { setSession } = useAuth(); const f = useForm();
  const [email, setEmail] = useState(""); const [password, setPassword] = useState("");
  const submit = (e: FormEvent) => { e.preventDefault(); void f.run(async () => {
    const r = await api<{ user: User; csrf_token: string; mfa_required: boolean }>("/auth/login", { body: { email, password } });
    setSession({ ...r.user, mfa_ok: !r.mfa_required && r.user.role !== "admin" }, r.csrf_token);
    nav(r.mfa_required ? "/mfa" : homeFor(r.user), { replace: true });
  }); };
  return (<form className="authbox" onSubmit={submit}><h1>Sign in</h1>
    {f.error && <Notice kind="error">{f.error}</Notice>}
    <div className="stack">
      <Field label="Email" type="email" autoComplete="username" required value={email} onChange={e => setEmail(e.target.value)} />
      <Field label="Password" type="password" autoComplete="current-password" required value={password} onChange={e => setPassword(e.target.value)} />
    </div>
    <button className="btn" disabled={f.busy}>{f.busy ? "Signing in…" : "Sign in"}</button>
    <p className="small mute"><Link to="/forgot">Forgot password?</Link> · <Link to="/signup">Create an account</Link></p></form>);
}

export function Signup() {
  const f = useForm(); const [done, setDone] = useState(false);
  const [email, setEmail] = useState(""); const [password, setPassword] = useState("");
  const [role, setRole] = useState<"creator" | "brand">("creator"); const [terms, setTerms] = useState(false);
  const submit = (e: FormEvent) => { e.preventDefault(); void f.run(async () => {
    await api("/auth/signup", { body: { email, password, role, accept_terms: terms } }); setDone(true); }); };
  if (done) return (<div className="authbox"><h1>Check your email</h1>
    <Notice kind="ok">If that address can be used, we have sent a confirmation link. It works for 24 hours.</Notice>
    <Link to="/login" className="small">Back to sign in</Link></div>);
  return (<form className="authbox" onSubmit={submit}><h1>Create account</h1>
    {f.error && <Notice kind="error">{f.error}</Notice>}
    <div className="stack">
      <div className="field"><label htmlFor="role">I am a</label>
        <select id="role" value={role} onChange={e => setRole(e.target.value as "creator" | "brand")}>
          <option value="creator">Creator</option><option value="brand">Brand</option></select></div>
      <Field label="Email" type="email" autoComplete="email" required value={email} onChange={e => setEmail(e.target.value)} />
      <Field label="Password" type="password" autoComplete="new-password" required minLength={10} maxLength={128}
        hint="At least 10 characters. A few random words works well." value={password} onChange={e => setPassword(e.target.value)} />
      <label className="small" style={{ display: "flex", gap: 10, alignItems: "flex-start" }}>
        <input type="checkbox" required checked={terms} onChange={e => setTerms(e.target.checked)} style={{ width: 18, minHeight: 18, marginTop: 3 }} />
        <span>I agree to the <a href="/privacy" target="_blank" rel="noreferrer">privacy policy</a> and terms.</span></label>
    </div>
    <button className="btn" disabled={f.busy}>{f.busy ? "Creating…" : "Create account"}</button>
    <p className="small mute">Already registered? <Link to="/login">Sign in</Link></p></form>);
}

export function VerifyEmail() {
  const [sp] = useSearchParams(); const token = sp.get("token") ?? "";
  const [state, setState] = useState<"working" | "ok" | "bad">("working"); const [msg, setMsg] = useState("");
  useEffect(() => { if (!token) { setState("bad"); setMsg("This link is incomplete."); return; }
    api("/auth/verify-email", { body: { token } }).then(() => setState("ok")).catch(e => { setState("bad"); setMsg(e instanceof ApiError ? e.message : "Could not verify."); }); }, [token]);
  return (<div className="authbox"><h1>Confirm email</h1>
    {state === "working" && <p className="mute" role="status">Checking your link…</p>}
    {state === "ok" && <><Notice kind="ok">Your email is confirmed.</Notice><Link className="btn" style={{ textAlign: "center", lineHeight: "48px", textDecoration: "none" }} to="/login">Sign in</Link></>}
    {state === "bad" && <Notice kind="error">{msg}</Notice>}</div>);
}

export function Forgot() {
  const f = useForm(); const [done, setDone] = useState(false); const [email, setEmail] = useState("");
  if (done) return (<div className="authbox"><h1>Check your email</h1><Notice kind="ok">If an account exists for that address, a reset link is on its way. It works once for one hour.</Notice></div>);
  return (<form className="authbox" onSubmit={e => { e.preventDefault(); void f.run(async () => { await api("/auth/forgot", { body: { email } }); setDone(true); }); }}>
    <h1>Reset password</h1>{f.error && <Notice kind="error">{f.error}</Notice>}
    <Field label="Email" type="email" required value={email} onChange={e => setEmail(e.target.value)} />
    <button className="btn" disabled={f.busy}>Send reset link</button><Link className="small" to="/login">Back to sign in</Link></form>);
}

export function Reset() {
  const [sp] = useSearchParams(); const token = sp.get("token") ?? ""; const f = useForm();
  const [password, setPassword] = useState(""); const [done, setDone] = useState(false);
  if (done) return (<div className="authbox"><h1>Password changed</h1><Notice kind="ok">You have been signed out everywhere. Sign in with your new password.</Notice><Link to="/login">Sign in</Link></div>);
  return (<form className="authbox" onSubmit={e => { e.preventDefault(); void f.run(async () => { await api("/auth/reset", { body: { token, password } }); setDone(true); }); }}>
    <h1>New password</h1>{f.error && <Notice kind="error">{f.error}</Notice>}
    <Field label="New password" type="password" autoComplete="new-password" required minLength={10} maxLength={128} value={password} onChange={e => setPassword(e.target.value)} />
    <button className="btn" disabled={f.busy || !token}>Change password</button></form>);
}

export function Mfa() {
  const { user, loading, refresh } = useAuth(); const nav = useNavigate(); const f = useForm(); const [code, setCode] = useState("");
  if (loading) return <div className="spin" role="status">Loading…</div>;
  if (!user) return <Navigate to="/login" replace />;
  return (<form className="authbox" onSubmit={e => { e.preventDefault(); void f.run(async () => {
    await api("/auth/mfa/verify", { body: { code } }); await refresh(); nav("/", { replace: true }); }); }}>
    <h1>Two-step check</h1><p className="small mute">Enter the 6-digit code from your authenticator app.</p>
    {f.error && <Notice kind="error">{f.error}</Notice>}
    <Field label="Code" inputMode="numeric" autoComplete="one-time-code" maxLength={6} pattern="[0-9]{6}" required value={code} onChange={e => setCode(e.target.value)} />
    <button className="btn" disabled={f.busy}>Verify</button></form>);
}
