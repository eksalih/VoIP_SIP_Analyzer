import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../utils/api";
import GeneralTab from "../components/settings/GeneralTab";
import NotificationsTab from "../components/settings/NotificationsTab";
import SummaryTab from "../components/settings/SummaryTab";
import ExtensionsTab from "../components/settings/ExtensionsTab";
import ApiKeysTab from "../components/settings/ApiKeysTab";
import BackupsTab from "../components/settings/BackupsTab";
import DepartmentsTab from "../components/settings/DepartmentsTab";
import type { SettingsResponse } from "../types";

const TABS = [
  { id: "general", label: "General" },
  { id: "notifications", label: "Notifications" },
  { id: "summary", label: "Scheduled summary" },
  { id: "extensions", label: "Extension names" },
  { id: "departments", label: "Departments" },
  { id: "apikeys", label: "API keys" },
  { id: "backups", label: "Backups" },
] as const;
type TabId = typeof TABS[number]["id"];

export default function Settings() {
  const [tab, setTab] = useState<TabId>("general");
  const [data, setData] = useState<SettingsResponse | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const refs = useRef<Record<string, HTMLButtonElement | null>>({});

  const load = useCallback(() => {
    setLoadError(null);
    api.getSettings().then(setData).catch((e) =>
      setLoadError(e instanceof Error ? e.message : "The settings could not be loaded."));
  }, []);
  useEffect(load, [load]);

  // Arrow keys move between tabs, as in a standard tab list
  function onKey(e: React.KeyboardEvent, i: number) {
    const next = e.key === "ArrowRight" ? (i + 1) % TABS.length : e.key === "ArrowLeft" ? (i + TABS.length - 1) % TABS.length
      : e.key === "Home" ? 0 : e.key === "End" ? TABS.length - 1 : -1;
    if (next >= 0) { e.preventDefault(); setTab(TABS[next].id); refs.current[TABS[next].id]?.focus(); }
  }

  return (
    <div className="page">
      <div className="page-header">
        <h1 className="page-title">Settings</h1>
        <p className="page-subtitle">System-wide settings for alerts, notifications and reports</p>
      </div>

      <div className="settings-tabs" role="tablist" aria-label="Settings sections">
        {TABS.map((t, i) => (
          <button key={t.id} role="tab" id={`tab-${t.id}`} aria-controls="settings-panel" aria-selected={tab === t.id} tabIndex={tab === t.id ? 0 : -1}
                  ref={(el) => { refs.current[t.id] = el; }} className={tab === t.id ? "active" : ""}
                  onClick={() => setTab(t.id)} onKeyDown={(e) => onKey(e, i)}>
            {t.label}
          </button>
        ))}
      </div>

      <div id="settings-panel" role="tabpanel" aria-labelledby={`tab-${tab}`}>
      {tab === "extensions" ? (
        <ExtensionsTab />
      ) : tab === "apikeys" ? (
        <ApiKeysTab />
      ) : tab === "backups" ? (
        <BackupsTab />
      ) : tab === "departments" ? (
        <DepartmentsTab general={data} />
      ) : loadError ? (
        <div className="upload-error-banner banner-row" role="alert">
          <span>{loadError}</span>
          <button className="action-btn" onClick={load}>Try again</button>
        </div>
      ) : !data ? (
        <div className="loading-state"><div className="spinner" /></div>
      ) : tab === "general" ? (
        <GeneralTab data={data} onSaved={setData} />
      ) : tab === "notifications" ? (
        <NotificationsTab />
      ) : (
        <SummaryTab data={data} onSaved={setData} onOpenNotifications={() => setTab("notifications")} />
      )}
      </div>
    </div>
  );
}
