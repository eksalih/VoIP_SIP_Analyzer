import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../utils/api";
import { formatDateTime } from "../utils/format";
import type { AlertItem } from "../types";

interface Props {
  onSelectCall: (id: number) => void;
  onChanged: () => void;
}

export default function Alerts({ onSelectCall, onChanged }: Props) {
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
      setError(e instanceof Error ? e.message : "The alerts could not be loaded.");
    } finally {
      if (mine === latest.current) setLoaded(true);
    }
  }, [showAll]);

  useEffect(() => {
    load();
    const t = setInterval(() => { if (!document.hidden) load(); }, 15000);
    return () => { clearInterval(t); latest.current++; };
  }, [load]);

  async function run(action: () => Promise<unknown>, failure: string) {
    try {
      await action();
      await load();
      onChanged();
    } catch (e) {
      setError(e instanceof Error ? e.message : failure);
    }
  }

  const isDone = (a: AlertItem) => !!a.acknowledged_at || !!a.resolved_at;
  const openCount = items.filter((a) => !isDone(a)).length;

  return (
    <div className="page">
      <div className="page-header page-header-row">
        <div>
          <h1 className="page-title">Alerts</h1>
          <p className="page-subtitle">Poor call quality, one-way audio and capture problems on live calls</p>
        </div>
        {openCount > 1 && (
          <button
            className="action-btn"
            onClick={() => run(() => api.acknowledgeAllAlerts(), "The alerts could not be acknowledged.")}
          >
            Acknowledge all
          </button>
        )}
      </div>

      <div className="filter-chips" role="group" aria-label="Show alerts">
        <button className={!showAll ? "active" : ""} aria-pressed={!showAll} onClick={() => setShowAll(false)}>Open</button>
        <button className={showAll ? "active" : ""} aria-pressed={showAll} onClick={() => setShowAll(true)}>All</button>
      </div>

      {error && (
        <div className="upload-error-banner banner-row" role="alert">
          <span>{error}</span>
          <button className="action-btn" onClick={load}>Try again</button>
        </div>
      )}

      {!loaded ? (
        !error && <div className="loading-state"><div className="spinner" /></div>
      ) : items.length === 0 ? (
        <div className="empty-state">
          <strong>{showAll ? "No alerts yet" : "No open alerts"}</strong>
          <p>An alert appears here when a live call has poor quality or one-way audio, or when capture stops.</p>
          {!showAll && <button className="action-btn primary" onClick={() => setShowAll(true)}>Show all alerts</button>}
        </div>
      ) : (
        <div className="alert-list">
          {items.map((a) => (
            <div key={a.id} className={`alert-card ${a.severity} ${isDone(a) ? "done" : ""}`}>
              <div className="alert-body">
                <div className="alert-title">{a.title}</div>
                {a.detail && <div className="alert-detail">{a.detail}</div>}
                <div className="alert-meta">
                  {formatDateTime(a.created_at)}
                  {a.resolved_at && " · resolved"}
                  {a.acknowledged_by && ` · acknowledged by ${a.acknowledged_by}`}
                </div>
                {a.notify_error && (
                  <div className="alert-meta">
                    {a.notified_at ? "Notification note" : "Notification not delivered"}: {a.notify_error}
                  </div>
                )}
              </div>
              <div className="alert-actions">
                {a.call_id !== null && <button onClick={() => onSelectCall(a.call_id!)}>View call</button>}
                {!isDone(a) && (
                  <button onClick={() => run(() => api.acknowledgeAlert(a.id), "The alert could not be acknowledged.")}>
                    Acknowledge
                  </button>
                )}
              </div>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
