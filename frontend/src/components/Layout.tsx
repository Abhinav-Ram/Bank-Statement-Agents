import { type ReactNode, useEffect, useState } from "react";
import { NavLink } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { api, type Health } from "../api/client";

const LINKS = [
  { to: "/", label: "Upload", end: true },
  { to: "/statements", label: "Statements" },
  { to: "/chat", label: "Ask" },
  { to: "/evals", label: "Evals" },
];

function ThemeToggle() {
  const [dark, setDark] = useState(
    () => document.documentElement.getAttribute("data-theme") === "dark");
  useEffect(() => {
    const t = dark ? "dark" : "corporate";
    document.documentElement.setAttribute("data-theme", t);
    try { localStorage.setItem("theme", t); } catch { /* private mode */ }
  }, [dark]);
  return (
    <label className="swap swap-rotate btn btn-ghost btn-circle" title="Toggle dark mode">
      <input type="checkbox" checked={dark} onChange={(e) => setDark(e.target.checked)}
             aria-label="Dark mode" />
      <svg className="swap-off h-5 w-5 fill-current" viewBox="0 0 24 24"><path d="M12 7a5 5 0 1 0 0 10 5 5 0 0 0 0-10Zm0-5 1.5 3h-3L12 2Zm0 20-1.5-3h3L12 22ZM2 12l3-1.5v3L2 12Zm20 0-3 1.5v-3L22 12ZM4.9 4.9l3.2 1-2.1 2.1-1.1-3.1Zm14.2 14.2-3.2-1 2.1-2.1 1.1 3.1ZM4.9 19.1l1-3.2 2.1 2.1-3.1 1.1Zm14.2-14.2-1 3.2-2.1-2.1 3.1-1.1Z"/></svg>
      <svg className="swap-on h-5 w-5 fill-current" viewBox="0 0 24 24"><path d="M21.6 15.3A9.5 9.5 0 0 1 8.7 2.4 9.5 9.5 0 1 0 21.6 15.3Z"/></svg>
    </label>
  );
}

function HealthDot() {
  const { data, isError } = useQuery({ queryKey: ["health"], queryFn: () => api<Health>("/health"),
                                       refetchInterval: 60_000 });
  const ok = data?.db.ok && !isError;
  const tip = isError ? "API unreachable" :
    !data ? "Checking…" :
    `API ok · DB ${data.db.ok ? "ok" : "down"} · LLM ${data.llm.ok ? data.chat_model : "unavailable"}`;
  return (
    <div className="tooltip tooltip-left" data-tip={tip}>
      <span className={`status ${!data && !isError ? "status-neutral" : ok ? (data?.llm.ok ? "status-success" : "status-warning") : "status-error"}`} />
    </div>
  );
}

export default function Layout({ children }: { children: ReactNode }) {
  return (
    <div className="min-h-screen bg-base-200">
      <div className="navbar bg-base-100 shadow-sm px-2 sm:px-4 sticky top-0 z-30">
        <div className="flex-1 flex items-center gap-2 min-w-0">
          <NavLink to="/" className="btn btn-ghost px-2 text-lg font-semibold whitespace-nowrap">
            <span className="text-primary">₹</span> Statement Agents
          </NavLink>
          <ul className="menu menu-horizontal px-1 hidden md:flex gap-1">
            {LINKS.map((l) => (
              <li key={l.to}>
                <NavLink to={l.to} end={l.end}
                         className={({ isActive }) => (isActive ? "menu-active" : "")}>{l.label}</NavLink>
              </li>
            ))}
          </ul>
        </div>
        <div className="flex-none flex items-center gap-1">
          <HealthDot />
          <ThemeToggle />
          <div className="dropdown dropdown-end md:hidden">
            <div tabIndex={0} role="button" className="btn btn-ghost btn-circle" aria-label="Menu">
              <svg className="h-5 w-5" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path strokeWidth="2" strokeLinecap="round" d="M4 6h16M4 12h16M4 18h16"/></svg>
            </div>
            <ul tabIndex={0} className="menu dropdown-content bg-base-100 rounded-box z-40 mt-2 w-44 p-2 shadow">
              {LINKS.map((l) => (
                <li key={l.to}><NavLink to={l.to} end={l.end}>{l.label}</NavLink></li>
              ))}
            </ul>
          </div>
        </div>
      </div>
      <main className="mx-auto max-w-6xl px-4 py-6">{children}</main>
    </div>
  );
}
