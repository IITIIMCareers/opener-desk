import { useEffect, useState, type FormEvent } from "react";
import { Link } from "react-router-dom";
import { api, ApiError } from "../api";
import { Field, Notice } from "../ui";

// One-time creation of the first admin. Not linked anywhere; the server only allows it while no admin exists.
export function Setup() {
  const [open, setOpen] = useState<boolean | null>(null);
  const [step, setStep] = useState<1 | 2 | 3>(1);
  const [token, setToken] = useState(""); const [email, setEmail] = useState(""); const [password, setPassword] = useState("");
  const [code, setCode] = useState(""); const [ticket, setTicket] = useState(""); const [secret, setSecret] = useState("");
  const [busy, setBusy] = useState(false); const [error, setError] = useState("");
  useEffect(() => { api<{ open: boolean }>("/setup/status").then(r => setOpen(r.open)).catch(() => setOpen(false)); }, []);
  const run = async (fn: () => Promise<void>) => { setBusy(true); setError("");
    try { await fn(); } catch (e) { setError(e instanceof ApiError ? e.message : "Something went wrong."); } finally { setBusy(false); } };
  if (open === null) return <div className="spin" role="status">Loading…</div>;
  if (!open) return (<div className="authbox"><h1>Setup closed</h1><Notice>This page is only available until the first admin exists, and only when a setup token is configured.</Notice><Link to="/login">Sign in</Link></div>);
  if (step === 3) return (<div className="authbox"><h1>Admin created</h1><Notice kind="ok">Your admin account is ready. Sign in with your password, then the code from your authenticator app. You can now delete ADMIN_SETUP_TOKEN in Render.</Notice><Link className="btn" style={{ textAlign: "center", lineHeight: "48px", textDecoration: "none" }} to="/login">Sign in</Link></div>);
  const begin = (e: FormEvent) => { e.preventDefault(); void run(async () => {
    const r = await api<{ secret: string; ticket: string }>("/setup/begin", { body: { token, email, password } }); setSecret(r.secret); setTicket(r.ticket); setStep(2); }); };
  const finish = (e: FormEvent) => { e.preventDefault(); void run(async () => { await api("/setup/finish", { body: { token, ticket, code } }); setStep(3); }); };
  if (step === 2) return (<form className="authbox" onSubmit={finish}><h1>Two-step code</h1>
    <p className="small">In an authenticator app (Google Authenticator, Microsoft Authenticator, Authy), choose <b>add account</b>, then <b>enter a setup key</b>, and type this key:</p>
    <p style={{ fontFamily: "monospace", fontSize: 18, letterSpacing: ".08em", wordBreak: "break-all" }} aria-label="Setup key">{secret}</p>
    <Notice kind="warn">Nothing is created until you enter a valid 6-digit code from the app.</Notice>
    {error && <Notice kind="error">{error}</Notice>}
    <Field label="Code from the app" inputMode="numeric" autoComplete="one-time-code" maxLength={6} pattern="[0-9]{6}" required value={code} onChange={e => setCode(e.target.value)} />
    <button className="btn" disabled={busy}>Create admin</button></form>);
  return (<form className="authbox" onSubmit={begin}><h1>First admin</h1>
    {error && <Notice kind="error">{error}</Notice>}
    <div className="stack">
      <Field label="Setup token" type="password" autoComplete="off" required value={token} onChange={e => setToken(e.target.value)} hint="The ADMIN_SETUP_TOKEN value from Render." />
      <Field label="Admin email" type="email" required value={email} onChange={e => setEmail(e.target.value)} hint="Use an address that is not already registered." />
      <Field label="Admin password" type="password" autoComplete="new-password" required minLength={10} maxLength={128} value={password} onChange={e => setPassword(e.target.value)} />
    </div>
    <button className="btn" disabled={busy}>Continue</button></form>);
}
