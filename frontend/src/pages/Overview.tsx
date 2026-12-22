import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../utils/api";
import { useAuth } from "../utils/AuthContext";
import { can } from "../utils/auth";
import { formatBytes, formatDuration, parseServerTime } from "../utils/format";
import CaptureBanner from "../components/shared/CaptureBanner";
import type { CaptureStatus, Overview as OverviewData } from "../types";

const HOURS = 24;            // a dashboard is a fixed glance; date ranges live in Analytics
const REFRESH_MS = 30000;

export default function Overview({ onOpenCallLog }: { onOpenCallLog: () => void }) {
  const { user } = useAuth();
  const viewAll = can(user, "calls.view_all");
  const [data, setData] = useState<OverviewData | null>(null);
  const [status, setStatus] = useState<CaptureStatus | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [exporting, setExporting] = useState<"csv" | "pdf" | null>(null);
  const latest = useRef(0);   // only the newest request may update the page

  const load = useCallback(async () => {
    const mine = ++latest.current;
    try {
      const d = await api.getOverview(HOURS);
      const s = viewAll ? await api.getCaptureStatus() : null;
      if (mine !== latest.current) return;
      setData(d);
      if (s) setStatus(s);
      setError(null);
    } catch (e) {
      if (mine !== latest.current) return;
      setError(e instanceof Error ? e.message : "The overview could not be loaded.");
    }
  }, [viewAll]);

  useEffect(() => {
    load();
    const t = setInterval(() => { if (!document.hidden) load(); }, REFRESH_MS);
    return () => { clearInterval(t); latest.current++; };
  }, [load]);

  const max = data ? Math.max(1, ...data.hourly.map((h) => h.total)) : 1;
  // Label roughly every fourth bar (every sixth on a phone) so the axis stays readable
  const narrow = typeof window !== "undefined" && window.matchMedia("(max-width: 767.98px)").matches;
  const step = data ? Math.max(1, Math.ceil(data.hourly.length / (narrow ? 4 : 8))) : 1;

  const others = data
    ? [
        data.rejected > 0 && `${data.rejected} rejected`,
        data.failed > 0 && `${data.failed} failed`,
        data.in_progress > 0 && `${data.in_progress} in progress`,
      ].filter(Boolean).join(" · ")
    : "";

  const download = async (format: "csv" | "pdf") => {
    setExporting(format);
    try {
      await api.downloadFile(`/overview/export?format=${format}&hours=${HOURS}`);
    } catch (e) {
      setError(e instanceof Error ? e.message : "The file could not be downloaded.");
    } finally {
      setExporting(null);
    }
  };

  return (
    <div className="page">
      <div className="page-header page-header-row">
        <div>
          <h1 className="page-title">Overview</h1>
          <p className="page-subtitle">
            {viewAll ? "All monitored calls" : "Calls for your extensions"} · last {HOURS} hours
          </p>
        </div>
        <div className="header-actions">
          {(["csv", "pdf"] as const).map((f) => (
            <button key={f} className={`export-btn${f === "pdf" ? " pdf" : ""}`}
                    disabled={!data || exporting !== null} onClick={() => download(f)}>
              {exporting === f ? "Preparing…" : `Download ${f.toUpperCase()}`}
            </button>
          ))}
        </div>
      </div>

      {viewAll && status && <CaptureBanner s={status} />}
      {error && (
        <div className="upload-error-banner banner-row" role="alert">
          <span>{error}</span>
          <button className="action-btn" onClick={load}>Try again</button>
        </div>
      )}

      {!data ? (
        !error && <div className="loading-state"><div className="spinner" /></div>
      ) : data.total === 0 ? (
        <div className="empty-state">
          <strong>No calls in the last {HOURS} hours</strong>
          <p>
            {viewAll
              ? "Calls show up here once live capture is running or a capture file is uploaded."
              : "Calls for your extensions show up here as soon as they happen."}
          </p>
          {viewAll && <button className="action-btn primary" onClick={onOpenCallLog}>Open Call Log</button>}
        </div>
      ) : (
        <>
          <div className="kpi-grid">
            <div className="kpi-card">
              <span className="kpi-value">{data.total}</span>
              <span className="kpi-label">Calls</span>
              {others && <span className="kpi-meta">{others}</span>}
            </div>
            <div className="kpi-card answered">
              <span className="kpi-value">{data.answered}</span>
              <span className="kpi-label">Answered</span>
              {data.avg_talk_seconds !== null && (
                <span className="kpi-meta">avg talk {formatDuration(data.avg_talk_seconds)}</span>
              )}
            </div>
            <div className="kpi-card missed">
              <span className="kpi-value">{data.missed}</span>
              <span className="kpi-label">Missed</span>
            </div>
            {data.answer_rate !== null && (
              <div className="kpi-card">
                <span className="kpi-value">{data.answer_rate}%</span>
                <span className="kpi-label">Answer rate</span>
              </div>
            )}
            {data.recordings.count > 0 && (
              <div className="kpi-card">
                <span className="kpi-value">{data.recordings.count}</span>
                <span className="kpi-label">Recordings</span>
                {(data.recordings.bytes !== undefined || !!data.recordings.missing) && (
                  <span className="kpi-meta">
                    {data.recordings.bytes !== undefined && formatBytes(data.recordings.bytes)}
                    {data.recordings.missing
                      ? `${data.recordings.bytes !== undefined ? " · " : ""}${data.recordings.missing} file${data.recordings.missing > 1 ? "s" : ""} missing`
                      : ""}
                  </span>
                )}
              </div>
            )}
          </div>

          <div className="ov-panel">
            <h3>Calls per hour</h3>
            <div className="ov-bars">
              {data.hourly.map((h) => (
                <div
                  key={h.hour}
                  className="ov-bar"
                  title={`${parseServerTime(h.hour).toLocaleString([], { weekday: "short", hour: "numeric" })}: ${h.total} calls (${h.answered} answered, ${h.missed} missed)`}
                >
                  <span className="o" style={{ height: `${(h.other / max) * 100}%` }} />
                  <span className="m" style={{ height: `${(h.missed / max) * 100}%` }} />
                  <span className="a" style={{ height: `${(h.answered / max) * 100}%` }} />
                </div>
              ))}
            </div>
            <div className="ov-axis">
              {data.hourly.map((h, i) => (
                <span key={h.hour}>
                  {i % step === 0 ? parseServerTime(h.hour).toLocaleTimeString([], { hour: "numeric" }) : ""}
                </span>
              ))}
            </div>
            <div className="ov-legend">
              <span><i style={{ background: "var(--green)" }} />Answered</span>
              <span><i style={{ background: "var(--orange)" }} />Missed</span>
              <span><i style={{ background: "var(--gray)" }} />Other</span>
            </div>
          </div>

          <div className="ov-lists">
            <div className="ov-panel">
              <h3>{viewAll ? "Busiest extensions" : "Your extensions"}</h3>
              <ul className="ov-rank">
                {data.busiest_extensions.map((e) => (
                  <li key={e.extension}><span>{e.extension}</span><b>{e.calls} calls</b></li>
                ))}
              </ul>
            </div>
            {data.most_missed_extensions.length > 0 && (
              <div className="ov-panel">
                <h3>Most missed calls</h3>
                <ul className="ov-rank">
                  {data.most_missed_extensions.map((e) => (
                    <li key={e.extension}><span>{e.extension}</span><b>{e.missed} missed</b></li>
                  ))}
                </ul>
              </div>
            )}
          </div>
        </>
      )}
    </div>
  );
}
