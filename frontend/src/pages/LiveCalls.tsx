import { Ext } from "../utils/extensions";
import { useCallback, useEffect, useState } from "react";
import { api } from "../utils/api";
import { useAuth } from "../utils/AuthContext";
import { formatDateTime, formatDuration, parseServerTime, shortCallId } from "../utils/format";
import StatusBadge from "../components/shared/StatusBadge";
import CaptureBanner from "../components/shared/CaptureBanner";
import ListenPanel from "../components/calls/ListenPanel";
import type { Call, CaptureStatus } from "../types";

const REFRESH_MS = 3000;

function stage(c: Call): string {
  if (c.answer_time) return "Talking";
  if (c.ring_time) return "Ringing";
  return "Dialing";
}

/** Seconds a call has lasted so far: talk time once answered, otherwise time since it started. */
function elapsed(c: Call, now: number): number | null {
  const from = c.answer_time ?? c.start_time;
  if (!from) return null;
  return Math.max(0, Math.floor((now - parseServerTime(from).getTime()) / 1000));
}

// Same lines the alerts and the call details page use
function mosClass(mos: number): string {
  return mos < 3.1 ? "poor" : mos < 3.6 ? "fair" : "good";
}

export default function LiveCalls({ onSelectCall }: { onSelectCall: (id: number) => void }) {
  const { can } = useAuth();
  const viewAll = can("calls.view_all");
  const [active, setActive] = useState<Call[]>([]);
  const [recent, setRecent] = useState<Call[]>([]);
  const [status, setStatus] = useState<CaptureStatus | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loaded, setLoaded] = useState(false);
  const [now, setNow] = useState(() => Date.now());
  const canListen = can("calls.listen");
  const [listenOn, setListenOn] = useState(false);      // an admin has switched live listening on
  const [listening, setListening] = useState<Call | null>(null);

  useEffect(() => {
    if (canListen) api.getListenStatus().then((r) => setListenOn(r.enabled)).catch(() => setListenOn(false));
  }, [canListen]);

  // Tick once a second so the timers run between the 3-second refreshes
  useEffect(() => {
    const t = setInterval(() => { if (!document.hidden) setNow(Date.now()); }, 1000);
    return () => clearInterval(t);
  }, []);

  const load = useCallback(async () => {
    try {
      const [live, finished] = await Promise.all([
        api.getCalls({ status: "IN_PROGRESS", source: "live", limit: 100 }),
        api.getCalls({ source: "live", limit: 30 }),
      ]);
      setActive(live);
      setRecent(finished.filter((c) => c.status !== "IN_PROGRESS").slice(0, 15));
      if (viewAll) setStatus(await api.getCaptureStatus());
      setError(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not refresh");
    } finally {
      setLoaded(true);
    }
  }, [viewAll]);

  useEffect(() => {
    load();
    const timer = setInterval(() => { if (!document.hidden) load(); }, REFRESH_MS);
    return () => clearInterval(timer);
  }, [load]);

  const rows = (calls: Call[], live: boolean) => calls.map((c) => (
    <tr key={c.id} className="call-row" onClick={() => onSelectCall(c.id)}>
      <td>{formatDateTime(c.start_time)}</td>
      <td><Ext value={c.caller} /></td>
      <td><Ext value={c.called} /></td>
      <td>{live ? <span className="live-stage">{stage(c)}</span> : <StatusBadge status={c.status} size="sm" />}</td>
      {live && <td className="live-time">{formatDuration(elapsed(c, now))}</td>}
      {live && (
        <td>
          {c.mos !== null && c.mos !== undefined
            ? <span className={`mos-pill ${mosClass(c.mos)}`} title="Estimated call quality, 1 to 4.5">{c.mos.toFixed(1)}</span>
            : ""}
        </td>
      )}
      {!live && <td>{formatDuration(c.total_duration)}</td>}
      {!live && <td>{c.has_audio ? "🔊" : ""}</td>}
      <td style={{ opacity: 0.6 }}>{shortCallId(c.call_id)}</td>
      {live && canListen && listenOn && (
        <td>
          {c.answer_time && (
            <button className="action-btn" aria-label={`Listen to ${c.caller} to ${c.called}`}
                    onClick={(e) => { e.stopPropagation(); setListening(c); }}>Listen</button>
          )}
        </td>
      )}
    </tr>
  ));

  return (
    <div className="page">
      <div className="page-header">
        <h1 className="page-title">Live Calls</h1>
        <p className="page-subtitle">
          {viewAll ? "Calls on the monitored lines right now" : "Live calls for your extensions"} · refreshes every few seconds
        </p>
      </div>

      {viewAll && status && <CaptureBanner s={status} />}
      {listening && <ListenPanel key={listening.id} call={listening} onClose={() => setListening(null)} />}
      {error && <div className="upload-error-banner">{error}</div>}

      {!loaded ? (
        <div className="loading-state"><div className="spinner" /></div>
      ) : active.length === 0 && recent.length === 0 ? (
        <div className="empty-state">
          <p>No calls yet. Live calls appear here as soon as one starts.</p>
        </div>
      ) : (
        <>
          {active.length > 0 && (
            <>
              <h3 className="live-heading">In progress ({active.length})</h3>
              <div className="table-wrap" tabIndex={0} role="region" aria-label="Table, scrolls sideways on small screens">
                <table className="calls-table">
                  <thead><tr><th>Started</th><th>From</th><th>To</th><th>State</th><th>Time</th><th>Quality</th><th>Call-ID</th>{canListen && listenOn && <th><span className="sr-only">Listen</span></th>}</tr></thead>
                  <tbody>{rows(active, true)}</tbody>
                </table>
              </div>
            </>
          )}
          {recent.length > 0 && (
            <>
              <h3 className="live-heading">Just finished</h3>
              <div className="table-wrap" tabIndex={0} role="region" aria-label="Table, scrolls sideways on small screens">
                <table className="calls-table">
                  <thead><tr><th>Started</th><th>From</th><th>To</th><th>Result</th><th>Duration</th><th>Rec</th><th>Call-ID</th></tr></thead>
                  <tbody>{rows(recent, false)}</tbody>
                </table>
              </div>
            </>
          )}
        </>
      )}
    </div>
  );
}
