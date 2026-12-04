import { useState } from "react";
import { api, ApiError } from "./api";
import type { ReactNode, InputHTMLAttributes } from "react";

export function Field({ label, hint, ...p }: { label: string; hint?: string } & InputHTMLAttributes<HTMLInputElement>) {
  const id = "f-" + label.toLowerCase().replace(/\W+/g, "-");
  return (<div className="field"><label htmlFor={id}>{label}</label><input id={id} {...p} />{hint && <div className="hint">{hint}</div>}</div>);
}
export const Notice = ({ kind = "info", children }: { kind?: "info" | "error" | "ok" | "warn"; children: ReactNode }) =>
  <div className={`notice ${kind === "info" ? "" : kind}`} role={kind === "error" ? "alert" : "status"}>{children}</div>;
export const Card = ({ title, children }: { title?: string; children: ReactNode }) =>
  <section className="card">{title && <h2>{title}</h2>}{children}</section>;

// Provenance badge: every metric shown later must carry one of these. Colour is never the only signal (text always shown).
export type Provenance = "verified" | "selfrep" | "derived";
const LABEL: Record<Provenance, string> = { verified: "Verified by Instagram", selfrep: "Self-reported", derived: "Derived" };
export const ProvenanceBadge = ({ kind }: { kind: Provenance }) => <span className={`badge ${kind}`}>{kind === "verified" ? "✓ " : ""}{LABEL[kind]}</span>;

// "Continue with Google": asks the server for Google's address (state, PKCE and nonce live on the server) and goes there.
export function GoogleButton({ role, label = "Continue with Google" }: { role: "creator" | "brand"; label?: string }) {
  const [busy, setBusy] = useState(false); const [err, setErr] = useState("");
  const go = async () => { setBusy(true); setErr("");
    try { const r = await api<{ url: string }>("/auth/google/start", { body: { role } }); window.location.href = r.url; }
    catch (e) { setBusy(false); setErr(e instanceof ApiError ? e.message : "Could not start Google sign-in."); } };
  return (<><button type="button" className="btn" onClick={go} disabled={busy}>{busy ? "Opening Google…" : label}</button>
    {err && <Notice kind="error">{err}</Notice>}</>);
}

// Monthly potential: an honest illustration = value of one reel x collaborations per month. Never a promise.
const inr = (n: number) => Math.round(n).toLocaleString("en-IN");
export function MonthlyPotential({ low, high }: { low: number; high: number }) {
  const [n, setN] = useState(2);
  return (<div><p className="big" aria-live="polite">{inr(low * n)} to {inr(high * n)} <small>V Points / month</small></p>
    <label htmlFor="collabs" className="small">Brand collaborations per month: <b>{n}</b></label>
    <input id="collabs" type="range" min={1} max={8} step={1} value={n} onChange={e => setN(+e.target.value)} style={{ width: "100%" }} />
    <p className="small mute">An illustration, not a promise: the estimated value of one reel times the collaborations you choose. 1 V Point = ₹1.</p></div>);
}
