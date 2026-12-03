import { Link, NavLink, Navigate, Outlet } from "react-router-dom";
import { useAuth, type Role } from "./auth";
import { Notice } from "./ui";

export function PublicLayout() {
  const { user } = useAuth();
  return (<div className="wrap">
    <header className="topbar"><a className="logo" href="/">V Score</a>
      <nav className="nav">{user ? <Link to="/">Open app</Link> : <><Link to="/login">Sign in</Link><Link to="/signup">Create account</Link></>}</nav></header>
    <Outlet /></div>);
}

// Backend enforces every permission. This guard only decides what to *show*; a wrong guess here can never grant access.
export function Protected({ role }: { role: Role }) {
  const { user, loading, signOut } = useAuth();
  if (loading) return <div className="spin" role="status">Loading…</div>;
  if (!user) return <Navigate to="/login" replace />;
  if (user.role !== role) return <Navigate to="/" replace />;
  if (user.mfa_enabled && !user.mfa_ok) return <Navigate to="/mfa" replace />;
  if (user.role === "admin" && !user.mfa_enabled)
    return (<div className="wrap"><div className="authbox"><h1>Two-step needed</h1>
      <Notice kind="warn">Admin accounts must have two-step verification. Ask the platform owner to set it up with the command line tool.</Notice>
      <button className="btn ghost" onClick={() => void signOut()}>Sign out</button></div></div>);
  const links: Record<Role, [string, string][]> = { creator: [["/creator", "Dashboard"]], brand: [["/brand", "Dashboard"]], admin: [["/admin", "Overview"]] };
  return (<div className="wrap">
    <header className="topbar"><a className="logo" href="/">V Score</a>
      <nav className="nav" aria-label="Main">
        {links[user.role].map(([to, label]) => <NavLink key={to} to={to} end className={({ isActive }) => (isActive ? "active" : "")}>{label}</NavLink>)}
        <span className="mute small">{user.email}</span>
        <button onClick={() => void signOut()}>Sign out</button></nav></header>
    <main className="page"><Outlet /></main></div>);
}
