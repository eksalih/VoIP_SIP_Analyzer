import { useCallback, useEffect, useState } from "react";
import { api } from "../../utils/api";
import { formatBytes, formatDateTime } from "../../utils/format";
import type { BackupInfo, BackupList } from "../../types";
import ConfirmDialog from "../shared/ConfirmDialog";
import { Check, Field } from "./SettingsField";

export default function BackupsTab() {
  const [data, setData] = useState<BackupList | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const [removing, setRemoving] = useState<BackupInfo | null>(null);
  const [auto, setAuto] = useState({ enabled: true, hour: "2", keep: "7" });
  const [dirty, setDirty] = useState(false);

  const load = useCallback(() => {
    setLoadError(null);
    api.getBackups().then((r) => {
      setData(r);
      setAuto({ enabled: r.automatic.enabled, hour: String(r.automatic.hour), keep: String(r.automatic.keep) });
      setDirty(false);
    }).catch((e) => setLoadError(e instanceof Error ? e.message : "The backups could not be loaded."));
  }, []);
  useEffect(load, [load]);

  async function run(fn: () => Promise<unknown>, done: string) {
    setBusy(true); setError(null); setNote(null);
    try { await fn(); setNote(done); load(); }
    catch (e) { setError(e instanceof Error ? e.message : "That did not work. Try again."); }
    finally { setBusy(false); }
  }

  const saveAuto = () => run(() => api.saveSettings({
    BACKUP_ENABLED: auto.enabled ? "true" : "false", BACKUP_HOUR: auto.hour, BACKUP_KEEP: auto.keep,
  }), "Automatic backup settings saved.");

  if (loadError) {
    return (
      <div className="ov-panel upload-error-banner banner-row" role="alert">
        <span>{loadError}</span><button className="action-btn" onClick={load}>Try again</button>
      </div>
    );
  }
  if (!data) return <div className="loading-state"><div className="spinner" /></div>;

  const set = (k: keyof typeof auto, v: string | boolean) => { setAuto({ ...auto, [k]: v }); setDirty(true); };

  return (
    <div>
      <div className="ov-panel settings-form">
        <div className="method-head">
          <h3>Database backups</h3>
          {data.supported && (
            <button className="action-btn primary" disabled={busy} onClick={() => run(() => api.createBackup(), "Backup created.")}>
              {busy ? "Working…" : "Back up now"}
            </button>
          )}
        </div>
        {!data.supported ? (
          <p className="form-help settings-note">Backups from here work with the built-in SQLite database. Back up a PostgreSQL database with pg_dump.</p>
        ) : (
          <>
            <p className="form-help settings-note">
              A backup holds users, calls, settings, names, departments and the audit log. It does not hold call recordings:
              copy the recordings folder for those. Saved webhook addresses and mail passwords are encrypted with the server's
              AUTH_SECRET, so keep that value safe, or they cannot be read after a restore. Backups are kept in {data.folder} on the server, so also copy them to another machine.
            </p>
            <Check label="Back up automatically every day" checked={auto.enabled} onChange={(v) => set("enabled", v)} />
            {auto.enabled && (
              <div className="field-grid field-grid-gap">
                <Field label="Hour of the day (0 to 23)" help="In the time zone of the scheduled summary.">
                  <input className="search-input" inputMode="numeric" value={auto.hour} onChange={(e) => set("hour", e.target.value)} />
                </Field>
                <Field label="Automatic backups to keep" help="Older automatic ones are removed. Manual backups are kept.">
                  <input className="search-input" inputMode="numeric" value={auto.keep} onChange={(e) => set("keep", e.target.value)} />
                </Field>
              </div>
            )}
            <div className="settings-actions">
              <button className="action-btn primary" disabled={busy || !dirty} onClick={saveAuto}>Save</button>
            </div>
          </>
        )}
        {error && <div className="upload-error-banner" role="alert">{error}</div>}
        {note && <div className="alert-meta settings-note" role="status">{note}</div>}
      </div>

      {data.supported && (
        <div className="ov-panel">
          {data.backups.length === 0 ? (
            <div className="empty-state">
              <strong>No backups yet</strong>
              <p>Create one now, or wait for the first automatic backup.</p>
              <button className="action-btn primary" disabled={busy} onClick={() => run(() => api.createBackup(), "Backup created.")}>Back up now</button>
            </div>
          ) : (
            <ul className="method-list">
              {data.backups.map((b) => (
                <li key={b.name} className="method-item">
                  <div className="method-main">
                    <div className="alert-title">{formatDateTime(b.created_at)} · {b.kind === "auto" ? "Automatic" : "Manual"}</div>
                    <div className="alert-detail">
                      {formatBytes(b.bytes)}
                      {b.counts.calls !== undefined && ` · ${b.counts.calls.toLocaleString()} calls`}
                      {b.counts.users !== undefined && ` · ${b.counts.users} users`}
                    </div>
                    <div className="alert-meta">{b.name}</div>
                  </div>
                  <div className="alert-actions">
                    <button disabled={busy} onClick={() => run(() => api.downloadFile(`/backups/${encodeURIComponent(b.name)}/download`), "Download started.")}>Download</button>
                    <button disabled={busy} onClick={() => setRemoving(b)}>Delete</button>
                  </div>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}

      <div className="ov-panel settings-form">
        <h3>Restoring a backup</h3>
        <p className="form-help settings-note">Restoring replaces the whole database, so it is done on the server with the app stopped. The current database is kept next to it.</p>
        <pre className="code-block">{`make restore FILE=data/backups/<backup>.zip`}</pre>
      </div>

      {removing && (
        <ConfirmDialog
          title={`Delete the backup from ${formatDateTime(removing.created_at)}?`}
          message="The file is removed from the server and cannot be brought back."
          confirmLabel="Delete backup"
          onConfirm={async () => { await api.deleteBackup(removing.name); setNote("Backup deleted."); load(); }}
          onClose={() => setRemoving(null)}
        />
      )}
    </div>
  );
}
