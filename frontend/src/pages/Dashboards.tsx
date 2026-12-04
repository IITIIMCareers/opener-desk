import { useEffect, useState } from "react";
import { api, ApiError } from "../api";
import { useAuth } from "../auth";
import { Card, MonthlyPotential, Notice, ProvenanceBadge } from "../ui";

type Card = { handle: string; source: string; result: { rates: { reel: { low: number; high: number } }; score: number; tier: string } };

export function CreatorHome() {
  const { user } = useAuth(); const [card, setCard] = useState<Card | null | undefined>(undefined);
  useEffect(() => { api<{ card: Card | null }>("/creator/estimate").then(r => setCard(r.card)).catch(() => setCard(null)); }, []);
  return (<><h1>Welcome</h1>
    <p className="small mute">Signed in as {user?.email}</p>
    {card === undefined ? <div className="spin" role="status">Loading…</div> : card ? (
      <Card title="What you could earn each month">
        <p className="small mute">From your V Score estimate for @{card.handle}, <ProvenanceBadge kind={card.source === "instagram" ? "verified" : "selfrep"} /></p>
        <MonthlyPotential low={card.result.rates.reel.low} high={card.result.rates.reel.high} /></Card>
    ) : (
      <Card title="What you could earn each month">
        <p>Get your estimate first, then it will be saved here.</p><p><a className="btn" href="/">See my potential earnings</a></p></Card>)}
    <Notice>Your profile, Instagram connection and campaigns are the next things to be built. Nothing here is invented.</Notice>
    <Card title="How your numbers are labelled">
      <p className="small mute">Every figure carries one of these labels. They are never mixed into one number.</p>
      <div className="row"><ProvenanceBadge kind="verified" /><ProvenanceBadge kind="selfrep" /><ProvenanceBadge kind="derived" /></div></Card></>);
}

export function BrandHome() {
  const { user } = useAuth();
  return (<><h1>Your brand account</h1>
    <Notice>You're signed in as {user?.email}. Brand profile, campaigns and creator discovery are the next things to be built.</Notice></>);
}

type AdminUser = { id: string; email: string; role: string; status: string; last_login_at: string | null; created_at: string };
type MailStatus = { backend: string; ready: boolean; problems: string[]; events_available: boolean; events: { created_at: string; purpose: string; ok: boolean; reason: string }[] };
type Entry = { id: string; action: string; target_type: string | null; reason: string | null; created_at: string };

export function AdminHome() {
  const [mail, setMail] = useState<MailStatus | null>(null); const [testMsg, setTestMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const [users, setUsers] = useState<AdminUser[]>([]); const [log, setLog] = useState<Entry[]>([]); const [err, setErr] = useState("");
  const load = () => Promise.all([api<{ users: AdminUser[] }>("/admin/users"), api<{ entries: Entry[] }>("/admin/audit-log?limit=20"), api<MailStatus>("/admin/email-status")])
    .then(([u, l, m]) => { setUsers(u.users); setLog(l.entries); setMail(m); }).catch(e => setErr(e instanceof ApiError ? e.message : "Could not load."));
  useEffect(() => { void load(); }, []);
  const change = async (u: AdminUser) => {
    const verb = u.status === "active" ? "suspend" : "restore";
    const reason = window.prompt(`Reason to ${verb} ${u.email} (recorded in the audit log):`);
    if (!reason || reason.trim().length < 5) return;
    try { await api(`/admin/users/${u.id}/${verb}`, { body: { reason: reason.trim() } }); await load(); }
    catch (e) { setErr(e instanceof ApiError ? e.message : "Failed."); }
  };
  const sendTest = async () => { setTestMsg(null);
    try { const r = await api<{ ok: boolean; reason: string }>("/admin/email-test", { method: "POST", body: {} });
      setTestMsg({ ok: r.ok, text: r.ok ? "Sent. Check your inbox (and spam)." : r.reason }); await load(); }
    catch (e) { setTestMsg({ ok: false, text: e instanceof ApiError ? e.message : "Failed." }); } };
  const verify = async (u: AdminUser) => {
    const reason = window.prompt(`Confirm ${u.email}'s email by hand. Reason (recorded in the audit log):`);
    if (!reason || reason.trim().length < 5) return;
    try { await api(`/admin/users/${u.id}/verify-email`, { body: { reason: reason.trim() } }); await load(); }
    catch (e) { setErr(e instanceof ApiError ? e.message : "Failed."); } };
  const d = (s: string | null) => (s ? new Date(s).toLocaleString() : "never");
  return (<><h1>Admin</h1>{err && <Notice kind="error">{err}</Notice>}
    <Card title="Email">
      {mail && <p className="small">Method: <b>{mail.backend}</b> · {mail.ready ? "settings complete" : "settings incomplete"}</p>}
      {mail && mail.problems.length > 0 && <Notice kind="warn">Fix in Render: {mail.problems.join("; ")}</Notice>}
      {mail && !mail.events_available && <Notice kind="warn">The email log table is missing. Run the SQL for migration 0003 in Supabase.</Notice>}
      <div className="row"><button className="btn ghost" onClick={() => void sendTest()}>Send test email to me</button></div>
      {testMsg && <Notice kind={testMsg.ok ? "ok" : "error"}>{testMsg.text}</Notice>}
      {mail && mail.events.length > 0 && <ul style={{ margin: 0, paddingLeft: 18 }}>{mail.events.map((e, i) => <li key={i} className="small">{new Date(e.created_at).toLocaleString()} · {e.purpose} · {e.ok ? "OK" : "FAILED"} · {e.reason}</li>)}</ul>}
    </Card>
    <Card title={`Users (${users.length})`}><div style={{ overflowX: "auto" }}>
      <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 14 }}>
        <thead><tr style={{ textAlign: "left" }}><th>Email</th><th>Role</th><th>Status</th><th>Last sign-in</th><th /></tr></thead>
        <tbody>{users.map(u => (<tr key={u.id} style={{ borderTop: "1px solid var(--line)" }}><td>{u.email}</td><td>{u.role}</td><td>{u.status}</td><td>{d(u.last_login_at)}</td>
          <td>{u.status === "pending_email" && <button className="btn ghost" style={{ minHeight: 34, marginRight: 8 }} onClick={() => void verify(u)}>Verify email</button>}{u.role !== "admin" && (u.status === "active" || u.status === "suspended") && <button className="btn ghost" style={{ minHeight: 34 }} onClick={() => void change(u)}>{u.status === "active" ? "Suspend" : "Restore"}</button>}</td></tr>))}</tbody></table></div></Card>
    <Card title="Recent admin activity"><ul style={{ margin: 0, paddingLeft: 18 }}>{log.map(e => <li key={e.id} className="small">{d(e.created_at)} · {e.action}{e.reason ? ` · ${e.reason}` : ""}</li>)}</ul></Card></>);
}
