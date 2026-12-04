import { useEffect, useState, type FormEvent } from "react";
import { Link, Navigate, useNavigate, useSearchParams } from "react-router-dom";
import { api, ApiError } from "../api";
import { useAuth, type User } from "../auth";
import { Field, GoogleButton, Notice } from "../ui";

const LOGIN_ERRORS: Record<string, string> = {
  google_cancelled: "Google sign-in was cancelled. You can try again.",
  google_failed: "Google sign-in could not be completed. Please try again.",
  email_unverified: "Google says that email address is not verified, so we cannot use it.",
  use_password: "Administrator accounts sign in with email, password and a two-step code.",
  account_disabled: "This account is not active. Contact support if you think this is a mistake.",
};
const CONFIG = { google: false };
fetch("/api/config").then(r => r.json()).then(c => { CONFIG.google = !!c.google; }).catch(() => undefined);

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
  const [sp] = useSearchParams(); const urlErr = LOGIN_ERRORS[sp.get("error") ?? ""] ?? "";
  const [g, setG] = useState(CONFIG.google); const [pw, setPw] = useState(false);
  useEffect(() => { fetch("/api/config").then(r => r.json()).then(c => { setG(!!c.google); setPw(!c.google); }).catch(() => setPw(true)); }, []);
  return (<form className="authbox" onSubmit={submit}><h1>Sign in</h1>
    {(f.error || urlErr) && <Notice kind="error">{f.error || urlErr}</Notice>}
    {g && <div className="stack"><GoogleButton role="creator" /><p className="small mute">New here? <Link to="/signup">See what you could earn</Link></p>
      {!pw && <button type="button" className="linkbtn small" onClick={() => setPw(true)}>Admin or password sign-in</button>}</div>}
    {(pw || !g) && <><div className="stack">
      <Field label="Email" type="email" autoComplete="username" required value={email} onChange={e => setEmail(e.target.value)} />
      <Field label="Password" type="password" autoComplete="current-password" required value={password} onChange={e => setPassword(e.target.value)} />
    </div>
    <button className="btn" disabled={f.busy}>{f.busy ? "Signing in…" : "Sign in"}</button>
    <p className="small mute"><Link to="/forgot">Forgot password?</Link></p></>}</form>);
}

export function Signup() {
  const [role, setRole] = useState<"creator" | "brand">("creator");
  const [g, setG] = useState(CONFIG.google); const [ready, setReady] = useState(false);
  useEffect(() => { fetch("/api/config").then(r => r.json()).then(c => { setG(!!c.google); setReady(true); }).catch(() => setReady(true)); }, []);
  return (<div className="authbox"><h1>Create account</h1>
    <div className="row" role="group" aria-label="I am a">
      <button type="button" className={role === "creator" ? "btn" : "btn ghost"} aria-pressed={role === "creator"} onClick={() => setRole("creator")}>Creator</button>
      <button type="button" className={role === "brand" ? "btn" : "btn ghost"} aria-pressed={role === "brand"} onClick={() => setRole("brand")}>Brand</button></div>
    {role === "creator" && <Notice>First see what you could earn each month. It takes about a minute and needs no sign-up.<br /><a className="btn" href="/" style={{ marginTop: 10 }}>See my potential earnings</a></Notice>}
    {ready && !g && <Notice kind="warn">Google sign-up is not switched on yet.</Notice>}
    {g && <div className="stack"><GoogleButton role={role} label={role === "creator" ? "Skip, just sign up with Google" : "Sign up with Google"} />
      <p className="small mute">No password and no confirmation email. By continuing you agree to the <a href="/privacy" target="_blank" rel="noreferrer">privacy policy</a> and terms.</p></div>}
    <p className="small mute">Already registered? <Link to="/login">Sign in</Link></p></div>);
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
