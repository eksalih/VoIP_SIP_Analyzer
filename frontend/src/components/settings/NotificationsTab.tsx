import { useCallback, useEffect, useState } from "react";
import { api } from "../../utils/api";
import ConfirmDialog from "../shared/ConfirmDialog";
import type { ChannelList, NotificationChannel } from "../../types";
import { Check, Field } from "./SettingsField";

const DEFAULT_NAMES: Record<string, string> = { email: "Email", slack: "Slack", teams: "Microsoft Teams", webhook: "Webhook" };

interface Draft {
  id: number | null;                 // null = a new method
  type: string;
  name: string;
  enabled: boolean;
  for_alerts: boolean;
  for_summary: boolean;
  min_severity: string;
  // type-specific, as typed
  url: string; host: string; port: string; security: string; user: string; from: string; to: string; password: string;
  secretSet: Record<string, boolean>;
  clearSecret: boolean;
}

function blank(type: string, taken: string[]): Draft {
  let name = DEFAULT_NAMES[type] ?? type;
  for (let i = 2; taken.includes(name); i++) name = `${DEFAULT_NAMES[type] ?? type} ${i}`;
  return { id: null, type, name, enabled: true, for_alerts: true, for_summary: true, min_severity: "warning",
    url: "", host: "", port: "587", security: "starttls", user: "", from: "", to: "", password: "",
    secretSet: {}, clearSecret: false };
}

function fromChannel(c: NotificationChannel): Draft {
  const g = (k: string) => String(c.config[k] ?? "");
  return { id: c.id, type: c.type, name: c.name, enabled: c.enabled, for_alerts: c.for_alerts, for_summary: c.for_summary,
    min_severity: c.min_severity, url: "", host: g("host"), port: g("port") || "587", security: g("security") || "starttls",
    user: g("user"), from: g("from"), to: g("to"), password: "", secretSet: c.secrets_set, clearSecret: false };
}

function toInput(d: Draft) {
  const config: Record<string, string | number> = {};
  if (d.type === "email") {
    Object.assign(config, { host: d.host, port: d.port, security: d.security, user: d.user, from: d.from, to: d.to });
    if (d.password) config.password = d.password; else if (d.clearSecret) config.password = "";
  } else if (d.url) config.url = d.url;
  return { name: d.name, enabled: d.enabled, for_alerts: d.for_alerts, for_summary: d.for_summary,
    min_severity: d.min_severity, config, ...(d.id === null ? { type: d.type } : {}) };
}

function describe(c: NotificationChannel): string {
  const where = c.type === "email" ? `to ${String(c.config.to ?? "")}` : "";
  const what = [c.for_alerts && `alerts from ${c.min_severity}`, c.for_summary && "scheduled summary"].filter(Boolean).join(" and ");
  return [c.type_label, where, what ? `sends ${what}` : "sends nothing yet"].filter(Boolean).join(" · ");
}

function MethodForm({ draft, setDraft, onSave, onCancel, busy, error }:
  { draft: Draft; setDraft: (d: Draft) => void; onSave: () => void; onCancel: () => void; busy: boolean; error: string | null }) {
  const set = (patch: Partial<Draft>) => setDraft({ ...draft, ...patch });
  const secretKey = draft.type === "email" ? "password" : "url";
  const isSet = draft.secretSet[secretKey] && !draft.clearSecret;
  const typed = draft.type === "email" ? draft.password : draft.url;
  const label = draft.type === "slack" ? "Slack webhook address" : draft.type === "teams" ? "Teams workflow address" : "Webhook address";

  return (
    <div className="ov-panel settings-form method-form">
      <h3>{draft.id === null ? `Add ${DEFAULT_NAMES[draft.type] ?? draft.type}` : `Edit ${draft.name}`}</h3>
      <div className="field-grid">
        <Field label="Name" help="Shown in the list and in delivery messages.">
          <input className="search-input" value={draft.name} onChange={(e) => set({ name: e.target.value })} />
        </Field>

        {draft.type !== "email" && (
          <Field label={label} help="Stored encrypted and never shown again.">
            <div className="field-inline">
              <input className="search-input" type="password" autoComplete="off" value={draft.url}
                     placeholder={isSet ? "Saved. Type to replace it." : ""}
                     onChange={(e) => set({ url: e.target.value, clearSecret: false })} />
            </div>
          </Field>
        )}

        {draft.type === "email" && (
          <>
            <Field label="Mail server"><input className="search-input" value={draft.host} onChange={(e) => set({ host: e.target.value })} /></Field>
            <Field label="Port"><input className="search-input" inputMode="numeric" value={draft.port} onChange={(e) => set({ port: e.target.value })} /></Field>
            <Field label="Connection">
              <select className="search-input" value={draft.security} onChange={(e) => set({ security: e.target.value })}>
                <option value="starttls">STARTTLS (usually port 587)</option>
                <option value="ssl">SSL/TLS (usually port 465)</option>
                <option value="none">Not encrypted</option>
              </select>
            </Field>
            <Field label="Username"><input className="search-input" autoComplete="off" value={draft.user} onChange={(e) => set({ user: e.target.value })} /></Field>
            <Field label="Password" help="Stored encrypted and never shown again.">
              <div className="field-inline">
                <input className="search-input" type="password" autoComplete="off" value={draft.password}
                       placeholder={isSet ? "Saved. Type to replace it." : ""}
                       onChange={(e) => set({ password: e.target.value, clearSecret: false })} />
                {isSet && !typed && (
                  <button type="button" className="action-btn" onClick={() => set({ clearSecret: true })}>Remove</button>
                )}
              </div>
            </Field>
            <Field label="Send from" help="Defaults to the username.">
              <input className="search-input" value={draft.from} onChange={(e) => set({ from: e.target.value })} />
            </Field>
            <Field label="Recipients" help="Separate several addresses with commas.">
              <input className="search-input" value={draft.to} onChange={(e) => set({ to: e.target.value })} />
            </Field>
          </>
        )}
      </div>

      <fieldset className="check-group">
        <legend className="field-label">This method</legend>
        <Check label="Is turned on" checked={draft.enabled} onChange={(v) => set({ enabled: v })} />
        <Check label="Receives alerts" checked={draft.for_alerts} onChange={(v) => set({ for_alerts: v })} />
        <Check label="Receives the scheduled summary" checked={draft.for_summary} onChange={(v) => set({ for_summary: v })} />
      </fieldset>
      {draft.for_alerts && (
        <div className="field-grid field-grid-gap">
          <Field label="Alert level" help="Warnings are less urgent than critical alerts.">
            <select className="search-input" value={draft.min_severity} onChange={(e) => set({ min_severity: e.target.value })}>
              <option value="warning">Warning and above</option>
              <option value="critical">Critical only</option>
            </select>
          </Field>
        </div>
      )}

      {error && <div className="upload-error-banner" role="alert">{error}</div>}
      <div className="settings-actions">
        <button className="action-btn primary" onClick={onSave} disabled={busy}>{draft.id === null ? "Add method" : "Save method"}</button>
        <button className="action-btn" onClick={onCancel} disabled={busy}>Cancel</button>
      </div>
    </div>
  );
}

export default function NotificationsTab() {
  const [list, setList] = useState<ChannelList | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [draft, setDraft] = useState<Draft | null>(null);
  const [formError, setFormError] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [removing, setRemoving] = useState<NotificationChannel | null>(null);
  const [pick, setPick] = useState("");

  const load = useCallback(() => {
    setLoadError(null);
    api.getChannels().then(setList).catch((e) =>
      setLoadError(e instanceof Error ? e.message : "The notification methods could not be loaded."));
  }, []);
  useEffect(load, [load]);

  if (loadError) {
    return (
      <div className="upload-error-banner banner-row" role="alert">
        <span>{loadError}</span>
        <button className="action-btn" onClick={load}>Try again</button>
      </div>
    );
  }
  if (!list) return <div className="loading-state"><div className="spinner" /></div>;

  async function save() {
    if (!draft) return;
    setBusy(true); setFormError(null);
    try {
      if (draft.id === null) await api.createChannel(toInput(draft) as never);
      else await api.updateChannel(draft.id, toInput(draft) as never);
      setDraft(null); setNote(draft.id === null ? "Notification method added." : "Notification method saved.");
      load();
    } catch (e) {
      setFormError(e instanceof Error ? e.message : "That could not be saved. Try again.");
    } finally { setBusy(false); }
  }

  async function test(c: NotificationChannel) {
    setBusy(true); setNote(null);
    try {
      const r = await api.testChannel(c.id);
      setNote(r.ok ? `${c.name}: test message delivered.` : `${c.name}: test failed${r.error ? ` (${r.error})` : ""}.`);
    } catch (e) {
      setNote(e instanceof Error ? e.message : "The test could not be sent. Try again.");
    } finally { setBusy(false); }
  }

  const names = list.channels.map((c) => c.name);
  const start = (type: string) => { setDraft(blank(type, names)); setFormError(null); setNote(null); setPick(""); };

  return (
    <div role="tabpanel" aria-label="Notifications">
      <div className="ov-panel settings-form">
        <div className="method-head">
          <h3>Notification methods</h3>
          <Field label="Add a notification method">
            <select className="search-input" value={pick} disabled={!!draft}
                    onChange={(e) => e.target.value && start(e.target.value)}>
              <option value="">Choose a type…</option>
              {list.types.map((t) => <option key={t.id} value={t.id}>{t.label}</option>)}
            </select>
          </Field>
        </div>

        {list.channels.length === 0 && !draft ? (
          <div className="empty-state">
            <strong>No notification methods yet</strong>
            <p>Add email, Slack, Teams or a webhook to be told about alerts and receive the scheduled summary outside the app.</p>
            <button className="action-btn primary" onClick={() => start("email")}>Add email</button>
          </div>
        ) : (
          <ul className="method-list">
            {list.channels.map((c) => (
              <li key={c.id} className={`method-item ${c.enabled ? "" : "off"}`}>
                <div className="method-main">
                  <div className="alert-title">{c.name}{!c.enabled && <span className="method-off"> · off</span>}</div>
                  <div className="alert-detail">{describe(c)}</div>
                </div>
                <div className="alert-actions">
                  <button disabled={busy} onClick={() => test(c)}>Send test</button>
                  <button disabled={busy || !!draft} onClick={() => { setDraft(fromChannel(c)); setFormError(null); setNote(null); }}>Edit</button>
                  <button disabled={busy} onClick={() => setRemoving(c)}>Remove</button>
                </div>
              </li>
            ))}
          </ul>
        )}
        {note && <div className="alert-meta settings-note" role="status">{note}</div>}
      </div>

      {draft && <MethodForm draft={draft} setDraft={setDraft} onSave={save} busy={busy} error={formError}
                            onCancel={() => { setDraft(null); setFormError(null); }} />}

      {removing && (
        <ConfirmDialog
          title={`Remove ${removing.name}?`}
          message={`${removing.name} will stop receiving alerts and summaries. This cannot be undone.`}
          confirmLabel={`Remove ${removing.name}`}
          onConfirm={async () => { await api.deleteChannel(removing.id); setNote(`${removing.name} removed.`); load(); }}
          onClose={() => setRemoving(null)}
        />
      )}
    </div>
  );
}
