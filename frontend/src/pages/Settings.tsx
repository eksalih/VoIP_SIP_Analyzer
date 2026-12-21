import { useEffect, useState } from "react";
import { api } from "../utils/api";
import type { NotificationStatus, ReportStatus } from "../types";

function NotificationPanel() {
  const [status, setStatus] = useState<NotificationStatus | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [result, setResult] = useState<string | null>(null);
  const [sending, setSending] = useState(false);

  const load = () => {
    setLoadError(null);
    api.getNotificationStatus().then(setStatus).catch((e) =>
      setLoadError(e instanceof Error ? e.message : "The notification settings could not be loaded."));
  };
  useEffect(load, []);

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
        `${c}: ${v === "ok" ? "delivered" : "failed"}${r.errors[c] ? ` (${r.errors[c]})` : ""}`);
      setResult(parts.join(" · "));
    } catch (e) {
      setResult(e instanceof Error ? e.message : "The test could not be sent.");
    } finally {
      setSending(false);
    }
  }

  if (loadError) {
    return (
      <div className="upload-error-banner banner-row" role="alert">
        <span>{loadError}</span>
        <button className="action-btn" onClick={load}>Try again</button>
      </div>
    );
  }
  if (!status) return <div className="loading-state"><div className="spinner" /></div>;

  return (
    <div className="ov-panel notify-panel">
      <div>
        <h3>Alert notifications</h3>
        <div className="alert-detail">
          {status.channels.length === 0
            ? "Not set up. Add a webhook or email settings to the .env file to be told about alerts outside the app."
            : `Sent to ${status.channels.join(" and ")} for ${status.min_severity} alerts and above.`}
        </div>
        {result && <div className="alert-meta" role="status">{result}</div>}
      </div>
      {status.channels.length > 0 && (
        <button className="action-btn" onClick={sendTest} disabled={sending}>
          {sending ? "Sending…" : "Send test notification"}
        </button>
      )}
    </div>
  );
}

function ReportPanel() {
  const [status, setStatus] = useState<ReportStatus | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [text, setText] = useState<string | null>(null);
  const [result, setResult] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const load = () => {
    setLoadError(null);
    api.getReportStatus().then(setStatus).catch((e) =>
      setLoadError(e instanceof Error ? e.message : "The summary settings could not be loaded."));
  };
  useEffect(load, []);

  const period = status?.schedule === "weekly" ? "weekly" : "daily";

  async function preview() {
    setBusy(true); setResult(null);
    try { setText((await api.getReportPreview(period)).body); }
    catch (e) { setResult(e instanceof Error ? e.message : "The preview could not be built."); }
    finally { setBusy(false); }
  }

  async function sendNow() {
    setBusy(true); setResult(null);
    try {
      const r = await api.sendReportNow(period);
      setResult(!r.configured
        ? "Nothing was sent: no notification channel is set up."
        : Object.entries(r.channels).map(([c, v]) =>
            `${c}: ${v === "ok" ? "delivered" : "failed"}${r.errors[c] ? ` (${r.errors[c]})` : ""}`).join(" · "));
    } catch (e) { setResult(e instanceof Error ? e.message : "The summary could not be sent."); }
    finally { setBusy(false); }
  }

  if (loadError) {
    return (
      <div className="upload-error-banner banner-row" role="alert">
        <span>{loadError}</span>
        <button className="action-btn" onClick={load}>Try again</button>
      </div>
    );
  }
  if (!status) return <div className="loading-state"><div className="spinner" /></div>;

  const hh = String(status.hour).padStart(2, "0");
  return (
    <div className="ov-panel">
      <div className="notify-panel">
        <div>
          <h3>Scheduled summary</h3>
          <div className="alert-detail">
            {status.schedule === "off"
              ? "Off. Set REPORT_SCHEDULE to daily or weekly in the .env file to receive a summary of calls and alerts."
              : `Sent ${status.schedule === "weekly" ? "every Monday" : "every day"} at ${hh}:00 (${status.timezone}) to ${status.channels.join(" and ") || "no channel yet"}.`}
          </div>
        </div>
        <div className="report-actions">
          <button className="action-btn" onClick={preview} disabled={busy}>Preview summary</button>
          {status.channels.length > 0 && (
            <button className="action-btn" onClick={sendNow} disabled={busy}>Send summary now</button>
          )}
        </div>
      </div>
      {text && <pre className="report-preview">{text}</pre>}
      {result && <div className="alert-meta" role="status">{result}</div>}
    </div>
  );
}

export default function Settings() {
  return (
    <div className="page">
      <div className="page-header">
        <h1 className="page-title">Settings</h1>
        <p className="page-subtitle">Choose how Magicalsip tells you about alerts</p>
      </div>
      <NotificationPanel />
      <ReportPanel />
    </div>
  );
}
