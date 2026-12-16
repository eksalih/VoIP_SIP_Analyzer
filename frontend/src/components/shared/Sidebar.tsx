import { useEffect, useState } from "react";
import type { Page } from "../../App";
import { api } from "../../utils/api";
import { useAuth } from "../../utils/AuthContext";
import ChangePasswordDialog from "./ChangePasswordDialog";
import "../../App.css";

interface Props {
  currentPage: Page;
  onNavigate: (p: Page) => void;
  allowedPages: Page[];
  badges?: Partial<Record<Page, number>>;
}

const NAV_ITEMS: { id: Page; label: string; icon: string }[] = [
  { id: "overview",  label: "Overview",    icon: "🏠" },
  { id: "dashboard", label: "Call Log",    icon: "📋" },
  { id: "live",      label: "Live Calls",  icon: "🔴" },
  { id: "alerts",    label: "Alerts",      icon: "🔔" },
  { id: "analytics", label: "Analytics",  icon: "📊" },
  { id: "replay",    label: "Replay Test", icon: "🔁" },
  { id: "users",     label: "Users",       icon: "👥" },
  { id: "audit",     label: "Audit Log",   icon: "🛡" },
];

export default function Sidebar({ currentPage, onNavigate, allowedPages, badges = {} }: Props) {
  const { user, logout } = useAuth();
  const [showPassword, setShowPassword] = useState(false);
  // Show the version the backend actually reports, so the badge can never drift
  // from the running build. Fallback is shown until /health answers (or if it fails).
  const [version, setVersion] = useState("v2.3.0");
  useEffect(() => {
    api.health().then((h) => h.version && setVersion(`v${h.version}`)).catch(() => {});
  }, []);

  return (
    <aside className="sidebar">
      <div className="sidebar-brand">
        <span className="brand-icon">📡</span>
        <span className="brand-text">Magicalsip</span>
      </div>
      <nav className="sidebar-nav">
        {NAV_ITEMS.filter((i) => allowedPages.includes(i.id)).map((item) => (
          <button
            key={item.id}
            className={`nav-item ${currentPage === item.id ? "active" : ""}`}
            onClick={() => onNavigate(item.id)}
          >
            <span className="nav-icon">{item.icon}</span>
            <span>{item.label}</span>
            {!!badges[item.id] && <span className="nav-badge">{badges[item.id]}</span>}
          </button>
        ))}
      </nav>
      <div className="sidebar-user">
        <div>{user.display_name || user.username}</div>
        <div className="role">{user.role}</div>
        <div style={{ marginTop: 6 }}>
          <button onClick={() => setShowPassword(true)}>Change password</button>
          <button onClick={logout}>Sign out</button>
        </div>
      </div>
      <div className="sidebar-footer">
        <span className="version-badge">{version}</span>
      </div>
      {showPassword && <ChangePasswordDialog onClose={() => setShowPassword(false)} />}
    </aside>
  );
}
