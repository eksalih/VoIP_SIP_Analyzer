import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../utils/api";
import { formatDateTime } from "../utils/format";
import { useAuth } from "../utils/AuthContext";
import { can } from "../utils/auth";
import type { AlertItem, NotificationStatus } from "../types";

interface Props {
  onSelectCall: (id: number) => void;
  onChanged: () => void;
}

function NotificationPanel() {
  const [status, setStatus] = useState<NotificationStatus | null>(null);
  const [result, setResult] = useState<string | null>(null);
  const [sending, setSending] = useState(false);

  useEffect(() => { api.getNotificationStatus().then(setStatus).catch(() => {}); }, []);

  async function sendTest() {
    setSending(true);
    setResult(null);
    try {
      const r = await api.sendTestNotification();
      if (!r.configured) {
        setResult("Nothing was sent: no notification channel is set up.");
        return;
      }
      const parts = Object.entries(r.channels).map(([c, v]) =>
        v === "ok" ? `${c}: delivered${r.errors[c] ? ` (${r.errors[c]})` : ""}` : `${c}: failed${r.errors[c] ? ` (${r.errors[c]})` : ""}`);
      setResult(parts.join(" · "));
    } catch (e) {
      setResult(e instanceof Error ? e.message : "Could not send the test");
    } finally {
      setSending(false);
    }
  }

  if (!status) return null;
  return (
    <div className="ov-panel notify-panel">
      <div>
        <strong>Notifications</strong>
        <div className="alert-detail">
          {status.channels.length === 0
            ? "Not set up. Add a webhook or email settings to .env to be told about alerts outside the app."
            : `Sent to ${status.channels.join(" and ")} for ${status.min_severity} alerts and above.`}
        </div>
        {result && <div className="alert-meta" role="status">{result}</div>}
      </div>
      {status.channels.length > 0 && (
        <button className="notify-btn" onClick={sendTest} disabled={sending}>
          {sending ? "Sending…" : "Send test notification"}
        </button>
      )}
    </div>
  );
}

export default function Alerts({ onSelectCall, onChanged }: Props) {
  const { user } = useAuth();
  const [items, setItems] = useState<AlertItem[]>([]);
  const [showAll, setShowAll] = useState(false);
  const [loaded, setLoaded] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const latest = useRef(0);   // only the newest request may update the list

  const load = useCallback(async () => {
    const mine = ++latest.current;
    try {
      const list = await api.getAlerts(showAll ? "all" : "open");
      if (mine !== latest.current) return;      // Open/All was switched while this was loading
      setItems(list);
      setError(null);
    } catch (e) {
      if (mine !== latest.current) return;
      setError(e instanceof Error ? e.message : "Could not load alerts");
    } finally {
      if (mine === latest.current) setLoaded(true);
    }
  }, [showAll]);

  useEffect(() => {
    load();
    const t = setInterval(() => { if (!document.hidden) load(); }, 15000);
    return () => { clearInterval(t); latest.current++; };
  }, [load]);

  async function acknowledge(id: number) {
    try {
      await api.acknowledgeAlert(id);
      await load();
      onChanged();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not acknowledge the alert");
    }
  }

  return (
    <div className="page">
      <div className="page-header">
        <h1 className="page-title">Alerts</h1>
        <p className="page-subtitle">Poor call quality, one-way audio and capture problems on live calls</p>
      </div>

      {can(user, "users.manage") && <NotificationPanel />}

      <div className="ov-window">
        <button className={!showAll ? "active" : ""} onClick={() => setShowAll(false)}>Open</button>
        <button className={showAll ? "active" : ""} onClick={() => setShowAll(true)}>All</button>
      </div>

      {error && <div className="upload-error-banner">{error}</div>}

      {!loaded ? (
        <div className="loading-state"><div className="spinner" /></div>
      ) : items.length === 0 ? (
        <div className="empty-state"><p>{showAll ? "No alerts yet." : "No open alerts."}</p></div>
      ) : (
        <div className="alert-list">
          {items.map((a) => {
            const done = !!a.acknowledged_at || !!a.resolved_at;
            return (
              <div key={a.id} className={`alert-card ${a.severity} ${done ? "done" : ""}`}>
                <div className="alert-body">
                  <div className="alert-title">{a.title}</div>
                  {a.detail && <div className="alert-detail">{a.detail}</div>}
                  <div className="alert-meta">
                    {formatDateTime(a.created_at)}
                    {a.resolved_at && " · resolved"}
                    {a.acknowledged_by && ` · acknowledged by ${a.acknowledged_by}`}
                  </div>
                  {a.notify_error && !a.notified_at && (
                    <div className="alert-meta">Notification not delivered: {a.notify_error}</div>
                  )}
                  {a.notify_error && a.notified_at && (
                    <div className="alert-meta">Notification note: {a.notify_error}</div>
                  )}
                </div>
                <div className="alert-actions">
                  {a.call_id !== null && <button onClick={() => onSelectCall(a.call_id!)}>View call</button>}
                  {!done && <button onClick={() => acknowledge(a.id)}>Acknowledge</button>}
                </div>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}
