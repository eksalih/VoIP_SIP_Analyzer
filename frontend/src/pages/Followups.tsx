import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../utils/api";
import { formatDateTime } from "../utils/format";
import { Ext } from "../utils/extensions";
import type { FollowupCaller } from "../types";

const WINDOWS = [{ days: 1, label: "Today" }, { days: 7, label: "7 days" }, { days: 30, label: "30 days" }];

export default function Followups({ onSelectCall }: { onSelectCall: (id: number) => void }) {
  const [days, setDays] = useState(7);
  const [items, setItems] = useState<FollowupCaller[]>([]);
  const [loaded, setLoaded] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const latest = useRef(0);

  const load = useCallback(async () => {
    const mine = ++latest.current;
    try {
      const r = await api.getFollowups(days);
      if (mine !== latest.current) return;
      setItems(r.callers);
      setError(null);
    } catch (e) {
      if (mine !== latest.current) return;
      setError(e instanceof Error ? e.message : "The list could not be loaded.");
    } finally {
      if (mine === latest.current) setLoaded(true);
    }
  }, [days]);

  useEffect(() => {
    load();
    const t = setInterval(() => { if (!document.hidden) load(); }, 30000);
    return () => { clearInterval(t); latest.current++; };
  }, [load]);

  async function done(c: FollowupCaller) {
    try {
      await api.markFollowupsDone(c.call_ids);
      setItems((cur) => cur.filter((x) => x.caller !== c.caller));
    } catch (e) {
      setError(e instanceof Error ? e.message : "The calls could not be marked as done.");
    }
  }

  return (
    <div className="page">
      <div className="page-header">
        <h1 className="page-title">Follow-up</h1>
        <p className="page-subtitle">Callers who were missed and have not been reached since</p>
      </div>

      <div className="filter-chips" role="group" aria-label="Time window">
        {WINDOWS.map((w) => (
          <button key={w.days} className={days === w.days ? "active" : ""} aria-pressed={days === w.days}
                  onClick={() => { setDays(w.days); setLoaded(false); }}>{w.label}</button>
        ))}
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
          <strong>Nobody is waiting for a call back</strong>
          <p>A caller shows up here after a missed call, until they are called back, get through, or you mark them done.</p>
          {days < 30 && <button className="action-btn primary" onClick={() => { setDays(30); setLoaded(false); }}>Look back 30 days</button>}
        </div>
      ) : (
        <div className="alert-list">
          {items.map((c) => (
            <div key={c.caller} className="alert-card warning">
              <div className="alert-body">
                <div className="alert-title"><Ext value={c.caller} /> · {c.count} missed {c.count === 1 ? "call" : "calls"}</div>
                <div className="alert-detail">
                  Tried to reach {c.extensions.map((e, i) => (
                    <span key={e.extension}>{i > 0 && ", "}<Ext value={e.extension} /></span>
                  ))}
                </div>
                <div className="alert-meta">Last missed {formatDateTime(c.last_missed)}</div>
              </div>
              <div className="alert-actions">
                <button onClick={() => onSelectCall(c.latest_call_id)}>View call</button>
                <button onClick={() => done(c)}>Mark done</button>
              </div>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
