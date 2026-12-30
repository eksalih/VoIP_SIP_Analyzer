import { useEffect, useRef, useState } from "react";
import type { Page } from "../../App";
import { api } from "../../utils/api";
import { useAuth } from "../../utils/AuthContext";
import ChangePasswordDialog from "./ChangePasswordDialog";
import Icon, { type IconName } from "./Icons";
import { currentTheme, setTheme, type Theme } from "../../utils/theme";
import "../../App.css";

interface Props {
  currentPage: Page;
  onNavigate: (p: Page) => void;
  allowedPages: Page[];
  badges?: Partial<Record<Page, number>>;
  onOpenSearch: () => void;
}

const NAV_ITEMS: { id: Page; label: string }[] = [
  { id: "overview",  label: "Overview" },
  { id: "dashboard", label: "Call Log" },
  { id: "live",      label: "Live Calls" },
  { id: "followup",  label: "Follow-up" },
  { id: "alerts",    label: "Alerts" },
  { id: "analytics", label: "Analytics" },
  { id: "replay",    label: "Replay Test" },
  { id: "users",     label: "Users" },
  { id: "settings",  label: "Settings" },
  { id: "audit",     label: "Audit Log" },
];

const COLLAPSE_KEY = "magicalsip.sidebar";

export default function Sidebar({ currentPage, onNavigate, allowedPages, badges = {}, onOpenSearch }: Props) {
  const { user, logout } = useAuth();
  const [showPassword, setShowPassword] = useState(false);
  // Show the version the backend actually reports, so the badge can never drift
  // from the running build. Fallback is shown until /health answers (or if it fails).
  const [version, setVersion] = useState("v2.3.0");
  // On narrow screens the sidebar is a menu opened from the top bar
  const [open, setOpen] = useState(false);
  const menuBtn = useRef<HTMLButtonElement>(null);
  const [collapsed, setCollapsed] = useState(() => {
    try { return localStorage.getItem(COLLAPSE_KEY) === "1"; } catch { return false; }
  });
  const [theme, setThemeState] = useState<Theme>(currentTheme);
  const toggleCollapsed = () => {
    setCollapsed((c) => {
      try { localStorage.setItem(COLLAPSE_KEY, c ? "0" : "1"); } catch { /* keep for this visit only */ }
      return !c;
    });
  };
  const toggleTheme = () => {
    const next: Theme = theme === "dark" ? "light" : "dark";
    setTheme(next);
    setThemeState(next);
  };
  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") { setOpen(false); menuBtn.current?.focus(); }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open]);
  useEffect(() => {
    api.health().then((h) => h.version && setVersion(`v${h.version}`)).catch(() => {});
  }, []);

  return (
    <>
    <header className="topbar">
      <button
        ref={menuBtn}
        className="menu-btn"
        aria-label={open ? "Close menu" : "Open menu"}
        title={open ? "Close menu" : "Open menu"}
        aria-expanded={open}
        aria-controls="main-menu"
        onClick={() => setOpen(!open)}
      >
        <Icon name={open ? "close" : "menu"} size={22} />
      </button>
      <span className="topbar-title">Magicalsip</span>
      <button className="menu-btn topbar-search" aria-label="Search" title="Search" onClick={onOpenSearch}>
        <Icon name="search" size={20} />
      </button>
    </header>
    <aside id="main-menu" className={`sidebar ${open ? "open" : ""} ${collapsed ? "collapsed" : ""}`}>
      <div className="sidebar-brand">
        <span className="brand-icon"><Icon name="live" size={22} /></span>
        <span className="brand-text">Magicalsip</span>
        <button className="icon-btn collapse-btn" onClick={toggleCollapsed}
                aria-label={collapsed ? "Expand sidebar" : "Collapse sidebar"}
                aria-expanded={!collapsed} aria-controls="main-menu"
                title={collapsed ? "Expand sidebar" : "Collapse sidebar"}>
          <Icon name={collapsed ? "expand" : "collapse"} size={16} />
        </button>
      </div>
      <button className="search-trigger" onClick={() => { onOpenSearch(); setOpen(false); }} title="Search (Ctrl+K)">
        <Icon name="search" size={16} />
        <span className="nav-label">Search</span>
        <kbd className="nav-label">Ctrl K</kbd>
      </button>
      <nav className="sidebar-nav" aria-label="Main">
        {NAV_ITEMS.filter((i) => allowedPages.includes(i.id)).map((item) => (
          <button
            key={item.id}
            className={`nav-item ${currentPage === item.id ? "active" : ""}`}
            aria-current={currentPage === item.id ? "page" : undefined}
            title={collapsed ? item.label : undefined}
            aria-label={badges[item.id] ? `${item.label}, ${badges[item.id]} new` : item.label}
            onClick={() => { onNavigate(item.id); setOpen(false); }}
          >
            <span className="nav-icon"><Icon name={item.id as IconName} /></span>
            <span className="nav-label">{item.label}</span>
            {!!badges[item.id] && <span className="nav-badge">{badges[item.id]}</span>}
          </button>
        ))}
      </nav>
      <div className="sidebar-user">
        <div className="nav-label">
          <div>{user.display_name || user.username}</div>
          <div className="role">{user.role}</div>
          <div style={{ marginTop: 6 }}>
            <button onClick={() => setShowPassword(true)}>Change password</button>
            <button onClick={logout}>Sign out</button>
          </div>
        </div>
      </div>
      <div className="sidebar-footer">
        <span className="version-badge nav-label">{version}</span>
        <button className="icon-btn" onClick={toggleTheme}
                aria-label={theme === "dark" ? "Switch to light theme" : "Switch to dark theme"}
                title={theme === "dark" ? "Switch to light theme" : "Switch to dark theme"}>
          <Icon name={theme === "dark" ? "sun" : "moon"} size={16} />
        </button>
      </div>
      {showPassword && <ChangePasswordDialog onClose={() => setShowPassword(false)} />}
    </aside>
    </>
  );
}
