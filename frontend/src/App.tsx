import { useCallback, useEffect, useState } from "react";
import Overview from "./pages/Overview";
import Followups from "./pages/Followups";
import Dashboard from "./pages/Dashboard";
import CallDetail from "./pages/CallDetail";
import Analytics from "./pages/Analytics";
import ReplayTest from "./pages/ReplayTest";
import Login from "./pages/Login";
import LiveCalls from "./pages/LiveCalls";
import Users from "./pages/Users";
import Audit from "./pages/Audit";
import Alerts from "./pages/Alerts";
import Settings from "./pages/Settings";
import Sidebar from "./components/shared/Sidebar";
import CommandBar from "./components/shared/CommandBar";
import { api } from "./utils/api";
import { AUTH_EXPIRED_EVENT, can, getToken, setToken } from "./utils/auth";
import { AuthContext } from "./utils/AuthContext";
import { ExtensionNamesProvider } from "./utils/extensions";
import type { AuthUser, CallStatus } from "./types";
import "./App.css";

export type Page = "overview" | "followup" | "alerts" | "settings" | "dashboard" | "live" | "analytics" | "replay" | "users" | "audit";

export default function App() {
  const [user, setUser] = useState<AuthUser | null>(null);
  const [checking, setChecking] = useState(() => getToken() !== null);
  const [notice, setNotice] = useState<string | undefined>();
  const [page, setPage] = useState<Page>("overview");
  const [selectedCallId, setSelectedCallId] = useState<number | null>(null);
  const [alertCount, setAlertCount] = useState(0);
  const [searching, setSearching] = useState(false);
  const [logStatus, setLogStatus] = useState<CallStatus | "ALL">("ALL");

  const logout = useCallback(() => {
    setToken(null);
    setUser(null);
    setSelectedCallId(null);
    setPage("overview");
  }, []);

  // Restore the session from a saved token
  useEffect(() => {
    if (!getToken()) return;
    api.me().then(setUser).catch(() => { /* a 401 already signs out via AUTH_EXPIRED_EVENT; a network error keeps the saved token */ }).finally(() => setChecking(false));
  }, []);

  // The server rejected our token (expired / account disabled)
  useEffect(() => {
    const onExpired = () => { logout(); setNotice("Your session has ended. Please sign in again."); };
    window.addEventListener(AUTH_EXPIRED_EVENT, onExpired);
    return () => window.removeEventListener(AUTH_EXPIRED_EVENT, onExpired);
  }, [logout]);

  // Open-alert badge for the people who can see alerts
  const canSeeAlerts = !!user && can(user, "alerts.view");
  const refreshAlertCount = useCallback(() => {
    if (canSeeAlerts) api.getAlertCount().then((r) => setAlertCount(r.open)).catch(() => {});
  }, [canSeeAlerts]);
  useEffect(() => {
    refreshAlertCount();
    const t = setInterval(() => { if (!document.hidden) refreshAlertCount(); }, 30000);
    return () => clearInterval(t);
  }, [refreshAlertCount]);

  // Ctrl/Cmd+K opens the search from anywhere once signed in
  useEffect(() => {
    if (!user) return;
    const onKey = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") { e.preventDefault(); setSearching(true); }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [user]);

  if (checking) return null;
  if (!user) {
    return <Login notice={notice} onLoggedIn={(u) => { setNotice(undefined); setUser(u); }} />;
  }

  // Pages a role may not use are never offered; fall back to the call log.
  const allowed: Page[] = ["overview", "dashboard", "live", "followup"];
  if (can(user, "alerts.view")) allowed.push("alerts");
  if (can(user, "calls.view_all")) allowed.push("analytics");
  if (can(user, "analysis.use")) allowed.push("replay");
  if (can(user, "users.manage")) allowed.push("users", "settings");
  if (can(user, "audit.view")) allowed.push("audit");
  const current: Page = allowed.includes(page) ? page : "overview";

  return (
    <AuthContext.Provider value={{ user, logout }}>
      <ExtensionNamesProvider>
      <div className="app-layout">
        <Sidebar
          currentPage={current}
          allowedPages={allowed}
          badges={{ alerts: alertCount }}
          onNavigate={(p) => { setPage(p); setSelectedCallId(null); }}
          onOpenSearch={() => setSearching(true)}
        />
        {searching && (
          <CommandBar
            allowedPages={allowed}
            onNavigate={(p) => { setPage(p); setSelectedCallId(null); }}
            onOpenCall={(id) => { setPage("dashboard"); setSelectedCallId(id); }}
            onClose={() => setSearching(false)}
          />
        )}
        <main className="app-main">
          {current === "overview" && <Overview alertCount={alertCount} onOpenCallLog={(s) => { setLogStatus(s ?? "ALL"); setSelectedCallId(null); setPage("dashboard"); }} />}
          {current === "dashboard" && selectedCallId === null && <Dashboard key={logStatus} initialStatus={logStatus} onSelectCall={setSelectedCallId} />}
          {current === "dashboard" && selectedCallId !== null && (
            <CallDetail callId={selectedCallId} onBack={() => setSelectedCallId(null)} />
          )}
          {current === "live" && selectedCallId === null && <LiveCalls onSelectCall={setSelectedCallId} />}
          {current === "live" && selectedCallId !== null && (
            <CallDetail callId={selectedCallId} onBack={() => setSelectedCallId(null)} />
          )}
          {current === "followup" && <Followups onSelectCall={(id) => { setSelectedCallId(id); setPage("dashboard"); }} />}
          {current === "alerts" && (
            <Alerts
              onChanged={refreshAlertCount}
              onSelectCall={(id) => { setSelectedCallId(id); setPage("dashboard"); }}
            />
          )}
          {current === "analytics" && <Analytics />}
          {current === "replay" && <ReplayTest />}
          {current === "users" && <Users />}
          {current === "settings" && <Settings />}
          {current === "audit" && (
            <Audit onSelectCall={(id) => { setSelectedCallId(id); setPage("dashboard"); }} />
          )}
        </main>
      </div>
      </ExtensionNamesProvider>
    </AuthContext.Provider>
  );
}
