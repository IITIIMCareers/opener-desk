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
