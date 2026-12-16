import { useCallback, useEffect, useState } from "react";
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

  const load = useCallback(async () => {
    try {
      setItems(await api.getAlerts(showAll ? "all" : "open"));
      setError(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not load alerts");
    } finally {
      setLoaded(true);
    }
  }, [showAll]);

  useEffect(() => {
    load();
    const t = setInterval(() => { if (!document.hidden) load(); }, 15000);
    return () => clearInterval(t);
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
