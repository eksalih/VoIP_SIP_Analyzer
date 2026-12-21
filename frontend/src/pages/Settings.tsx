import { useCallback, useEffect, useState } from "react";
import { api } from "../utils/api";
import type { NotificationTestResult, SettingsResponse } from "../types";

const SECTION_LABELS: Record<string, string> = {
  calls: "Call totals by outcome",
  answer_rate: "Answer rate",
  talk_time: "Average talk time",
  busiest: "Busiest extensions",
  most_missed: "Most missed extensions",
  recordings: "Number of recordings",
  alerts: "Alerts raised",
};
const SECRETS = ["NOTIFY_WEBHOOK_URL", "NOTIFY_SMTP_PASSWORD"] as const;

type Form = Record<string, string>;

function toForm(s: SettingsResponse): Form {
  const f: Form = {};
  for (const [k, v] of Object.entries(s.settings)) if (v.value !== undefined) f[k] = v.value;
  // Defaults the page shows when nothing is saved yet
  f.NOTIFY_WEBHOOK_FORMAT ||= "generic";
  f.NOTIFY_MIN_SEVERITY ||= "warning";
  f.REPORT_SCHEDULE ||= "off";
  f.REPORT_HOUR ||= "8";
  f.REPORT_TIMEZONE ||= "UTC";
  f.REPORT_TOP_N ||= "5";
  f.NOTIFY_SMTP_PORT ||= "587";
  f.REPORT_SECTIONS ||= s.report_sections.join(",");
  f.REPORT_CHANNELS ||= "webhook,email";
  f.SECURITY = f.NOTIFY_SMTP_SSL === "true" ? "ssl" : f.NOTIFY_SMTP_STARTTLS === "false" ? "none" : "starttls";
  return f;
}

function describe(r: NotificationTestResult): string {
  if (!r.configured) return "Nothing was sent: no channel is set up for this.";
  return Object.entries(r.channels)
    .map(([c, v]) => `${c}: ${v === "ok" ? "delivered" : "failed"}${r.errors[c] ? ` (${r.errors[c]})` : ""}`)
    .join(" · ");
}

function Field({ label, help, children }: { label: string; help?: string; children: React.ReactNode }) {
  return (
    <label className="field">
      <span className="field-label">{label}</span>
      {children}
      {help && <span className="form-help">{help}</span>}
    </label>
  );
}

export default function Settings() {
  const [data, setData] = useState<SettingsResponse | null>(null);
  const [form, setForm] = useState<Form>({});
  const [saved, setSaved] = useState<Form>({});
  const [secretText, setSecretText] = useState<Record<string, string>>({});
  const [clear, setClear] = useState<Record<string, boolean>>({});
  const [loadError, setLoadError] = useState<string | null>(null);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [preview, setPreview] = useState<string | null>(null);

  const load = useCallback(() => {
    setLoadError(null);
    api.getSettings().then((s) => {
      const f = toForm(s);
      setData(s); setForm(f); setSaved(f); setSecretText({}); setClear({});
    }).catch((e) => setLoadError(e instanceof Error ? e.message : "The settings could not be loaded."));
  }, []);
  useEffect(load, [load]);

  if (loadError) {
    return (
      <div className="page">
        <div className="upload-error-banner banner-row" role="alert">
          <span>{loadError}</span>
          <button className="action-btn" onClick={load}>Try again</button>
        </div>
      </div>
    );
  }
  if (!data) return <div className="page"><div className="loading-state"><div className="spinner" /></div></div>;

  const set = (k: string, v: string) => { setForm({ ...form, [k]: v }); setNote(null); };
  const list = (k: string) => form[k].split(",").filter(Boolean);
  const toggle = (k: string, item: string, on: boolean) => {
    const order = k === "REPORT_SECTIONS" ? data.report_sections : ["webhook", "email"];
    const next = new Set(list(k));
    on ? next.add(item) : next.delete(item);
    set(k, order.filter((x) => next.has(x)).join(","));
  };
  const secretIsSet = (k: string) => !!data.settings[k]?.set && !clear[k];
  const fromEnv = Object.entries(data.settings).filter(([, v]) => v.source === "environment").length;

  const dirty =
    Object.keys(form).some((k) => form[k] !== saved[k]) ||
    SECRETS.some((k) => secretText[k]) || SECRETS.some((k) => clear[k]);

  async function save() {
    setSaveError(null); setNote(null);
    if (list("REPORT_SECTIONS").length === 0) { setSaveError("Pick at least one part for the summary."); return; }
    if (list("REPORT_CHANNELS").length === 0) { setSaveError("Pick at least one place to send the summary."); return; }
    const values: Record<string, string | boolean | number> = {};
    for (const k of Object.keys(form)) {
      if (k === "SECURITY" || form[k] === saved[k]) continue;
      values[k] = form[k];
    }
    if (form.SECURITY !== saved.SECURITY) {
      values.NOTIFY_SMTP_SSL = form.SECURITY === "ssl";
      values.NOTIFY_SMTP_STARTTLS = form.SECURITY === "starttls";
      values.NOTIFY_SMTP_ALLOW_PLAINTEXT = form.SECURITY === "none";
    }
    for (const k of SECRETS) {
      if (secretText[k]) values[k] = secretText[k];
      else if (clear[k]) values[k] = "";
    }
    setBusy(true);
    try {
      const s = await api.saveSettings(values);
      const f = toForm(s);
      setData(s); setForm(f); setSaved(f); setSecretText({}); setClear({});
      setNote("Settings saved.");
    } catch (e) {
      setSaveError(e instanceof Error ? e.message : "The settings could not be saved. Try again.");
    } finally { setBusy(false); }
  }

  async function run(action: () => Promise<NotificationTestResult | string>) {
    setBusy(true); setNote(null); setSaveError(null); setPreview(null);
    try {
      const r = await action();
      if (typeof r === "string") setPreview(r); else setNote(describe(r));
    } catch (e) {
      setSaveError(e instanceof Error ? e.message : "That did not work. Try again.");
    } finally { setBusy(false); }
  }

  const period = form.REPORT_SCHEDULE === "weekly" ? "weekly" : "daily";
  const secretField = (k: typeof SECRETS[number], label: string, help: string) => (
    <Field label={label} help={help}>
      <div className="field-inline">
        <input
          className="search-input" type="password" autoComplete="off" value={secretText[k] ?? ""}
          placeholder={secretIsSet(k) ? "Saved. Type to replace it." : ""}
          onChange={(e) => { setSecretText({ ...secretText, [k]: e.target.value }); setClear({ ...clear, [k]: false }); setNote(null); }}
        />
        {secretIsSet(k) && (
          <button type="button" className="action-btn" onClick={() => { setClear({ ...clear, [k]: true }); setSecretText({ ...secretText, [k]: "" }); setNote(null); }}>
            Remove
          </button>
        )}
      </div>
    </Field>
  );

  return (
    <div className="page">
      <div className="page-header">
        <h1 className="page-title">Settings</h1>
        <p className="page-subtitle">Choose how Magicalsip tells you about alerts and what the summary contains</p>
      </div>

      {fromEnv > 0 && (
        <div className="alert-meta settings-note">
          {fromEnv} setting{fromEnv > 1 ? "s are" : " is"} still read from the server's .env file. Saving a value here replaces it, and you can then remove it from .env.
        </div>
      )}

      <div className="ov-panel settings-form">
        <h3>Alert notifications</h3>
        <div className="field-grid">
          {secretField("NOTIFY_WEBHOOK_URL", "Webhook address", "Slack, Teams or any service that accepts a JSON post. Leave empty to not use a webhook.")}
          <Field label="Webhook format">
            <select className="search-input" value={form.NOTIFY_WEBHOOK_FORMAT} onChange={(e) => set("NOTIFY_WEBHOOK_FORMAT", e.target.value)}>
              <option value="generic">Generic JSON</option>
              <option value="slack">Slack</option>
              <option value="teams">Microsoft Teams</option>
            </select>
          </Field>
          <Field label="Send alerts from" help="Warnings are less urgent than critical alerts.">
            <select className="search-input" value={form.NOTIFY_MIN_SEVERITY} onChange={(e) => set("NOTIFY_MIN_SEVERITY", e.target.value)}>
              <option value="warning">Warning and above</option>
              <option value="critical">Critical only</option>
            </select>
          </Field>
          <Field label="Link to Magicalsip" help="Added to messages, for example https://magicalsip.example.com">
            <input className="search-input" value={form.NOTIFY_BASE_URL} onChange={(e) => set("NOTIFY_BASE_URL", e.target.value)} />
          </Field>
        </div>
      </div>

      <div className="ov-panel settings-form">
        <h3>Email</h3>
        <div className="field-grid">
          <Field label="Mail server">
            <input className="search-input" value={form.NOTIFY_SMTP_HOST} onChange={(e) => set("NOTIFY_SMTP_HOST", e.target.value)} />
          </Field>
          <Field label="Port">
            <input className="search-input" inputMode="numeric" value={form.NOTIFY_SMTP_PORT} onChange={(e) => set("NOTIFY_SMTP_PORT", e.target.value)} />
          </Field>
          <Field label="Connection">
            <select className="search-input" value={form.SECURITY} onChange={(e) => set("SECURITY", e.target.value)}>
              <option value="starttls">STARTTLS (usually port 587)</option>
              <option value="ssl">SSL/TLS (usually port 465)</option>
              <option value="none">Not encrypted</option>
            </select>
          </Field>
          <Field label="Username">
            <input className="search-input" autoComplete="off" value={form.NOTIFY_SMTP_USER} onChange={(e) => set("NOTIFY_SMTP_USER", e.target.value)} />
          </Field>
          {secretField("NOTIFY_SMTP_PASSWORD", "Password", "Stored encrypted and never shown again.")}
          <Field label="Send from" help="Defaults to the username.">
            <input className="search-input" value={form.NOTIFY_EMAIL_FROM} onChange={(e) => set("NOTIFY_EMAIL_FROM", e.target.value)} />
          </Field>
          <Field label="Alert recipients" help="Separate several addresses with commas.">
            <input className="search-input" value={form.NOTIFY_EMAIL_TO} onChange={(e) => set("NOTIFY_EMAIL_TO", e.target.value)} />
          </Field>
        </div>
      </div>

      <div className="ov-panel settings-form">
        <h3>Scheduled summary</h3>
        <div className="field-grid">
          <Field label="Send">
            <select className="search-input" value={form.REPORT_SCHEDULE} onChange={(e) => set("REPORT_SCHEDULE", e.target.value)}>
              <option value="off">Never</option>
              <option value="daily">Every day</option>
              <option value="weekly">Every Monday</option>
            </select>
          </Field>
          <Field label="At hour (0 to 23)">
            <input className="search-input" inputMode="numeric" value={form.REPORT_HOUR} onChange={(e) => set("REPORT_HOUR", e.target.value)} />
          </Field>
          <Field label="Time zone" help="For example Asia/Dubai">
            <input className="search-input" value={form.REPORT_TIMEZONE} onChange={(e) => set("REPORT_TIMEZONE", e.target.value)} />
          </Field>
          <Field label="Summary recipients" help="Leave empty to use the alert recipients.">
            <input className="search-input" value={form.REPORT_EMAIL_TO} onChange={(e) => set("REPORT_EMAIL_TO", e.target.value)} />
          </Field>
          <Field label="Extensions listed" help="How many busiest and most missed extensions to show.">
            <select className="search-input" value={form.REPORT_TOP_N} onChange={(e) => set("REPORT_TOP_N", e.target.value)}>
              {[1, 2, 3, 4, 5].map((n) => <option key={n} value={n}>{n}</option>)}
            </select>
          </Field>
        </div>
        <fieldset className="check-group">
          <legend className="field-label">Send it to</legend>
          {["webhook", "email"].map((c) => (
            <label key={c} className="check">
              <input type="checkbox" checked={list("REPORT_CHANNELS").includes(c)} onChange={(e) => toggle("REPORT_CHANNELS", c, e.target.checked)} />
              {c === "webhook" ? "Webhook" : "Email"}
            </label>
          ))}
        </fieldset>
        <fieldset className="check-group">
          <legend className="field-label">Include</legend>
          {data.report_sections.map((sec) => (
            <label key={sec} className="check">
              <input type="checkbox" checked={list("REPORT_SECTIONS").includes(sec)} onChange={(e) => toggle("REPORT_SECTIONS", sec, e.target.checked)} />
              {SECTION_LABELS[sec] ?? sec}
            </label>
          ))}
        </fieldset>
      </div>

      {saveError && <div className="upload-error-banner" role="alert">{saveError}</div>}
      {note && <div className="alert-meta settings-note" role="status">{note}</div>}

      <div className="settings-actions">
        <button className="action-btn primary" onClick={save} disabled={busy || !dirty}>Save settings</button>
        <button className="action-btn" disabled={busy || dirty} title={dirty ? "Save your changes first" : undefined}
                onClick={() => run(() => api.sendTestNotification())}>Send test notification</button>
        <button className="action-btn" disabled={busy || dirty} title={dirty ? "Save your changes first" : undefined}
                onClick={() => run(async () => (await api.getReportPreview(period)).body)}>Preview summary</button>
        <button className="action-btn" disabled={busy || dirty} title={dirty ? "Save your changes first" : undefined}
                onClick={() => run(() => api.sendReportNow(period))}>Send summary now</button>
      </div>
      {preview && <pre className="report-preview">{preview}</pre>}
    </div>
  );
}
