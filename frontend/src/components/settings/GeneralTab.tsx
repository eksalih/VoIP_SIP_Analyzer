import { useState } from "react";
import { api } from "../../utils/api";
import type { SettingsResponse } from "../../types";
import { Check, Field } from "./SettingsField";

const KEYS = ["NOTIFY_BASE_URL", "ALERT_MOS_WARN", "ALERT_MOS_CRIT", "ALERT_ONE_WAY_MIN_SECONDS",
  "RECORDINGS_RETENTION_DAYS", "RECORDINGS_MAX_GB"] as const;
const DEFAULTS: Record<string, string> = {
  ALERT_MOS_WARN: "3.6", ALERT_MOS_CRIT: "3.1", ALERT_ONE_WAY_MIN_SECONDS: "5",
  RECORDINGS_RETENTION_DAYS: "180", RECORDINGS_MAX_GB: "0",
};

function initial(s: SettingsResponse) {
  const f: Record<string, string> = {};
  for (const k of KEYS) f[k] = s.settings[k]?.value || DEFAULTS[k] || "";
  f.ALERTS_ENABLED = (s.settings.ALERTS_ENABLED?.value || "true") === "false" ? "false" : "true";
  return f;
}

export default function GeneralTab({ data, onSaved }: { data: SettingsResponse; onSaved: (s: SettingsResponse) => void }) {
  const [saved, setSaved] = useState(initial(data));
  const [form, setForm] = useState(saved);
  const [error, setError] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const dirty = Object.keys(form).some((k) => form[k] !== saved[k]);
  const set = (k: string, v: string) => { setForm({ ...form, [k]: v }); setNote(null); };

  async function save() {
    setBusy(true); setError(null); setNote(null);
    const values: Record<string, string | boolean> = {};
    for (const k of Object.keys(form)) if (form[k] !== saved[k]) values[k] = k === "ALERTS_ENABLED" ? form[k] === "true" : form[k];
    try {
      const s = await api.saveSettings(values);
      const f = initial(s);
      setSaved(f); setForm(f); onSaved(s); setNote("Settings saved.");
    } catch (e) {
      setError(e instanceof Error ? e.message : "The settings could not be saved. Try again.");
    } finally { setBusy(false); }
  }

  return (
    <div role="tabpanel" aria-label="General">
      <div className="ov-panel settings-form">
        <h3>Alerts</h3>
        <Check label="Raise alerts for poor call quality, one-way audio and a stopped capture service"
               checked={form.ALERTS_ENABLED === "true"} onChange={(v) => set("ALERTS_ENABLED", v ? "true" : "false")} />
        <div className="field-grid field-grid-gap">
          <Field label="Warning below quality score" help="Estimated call quality from 1 to 4.5.">
            <input className="search-input" inputMode="decimal" value={form.ALERT_MOS_WARN} onChange={(e) => set("ALERT_MOS_WARN", e.target.value)} />
          </Field>
          <Field label="Critical below quality score">
            <input className="search-input" inputMode="decimal" value={form.ALERT_MOS_CRIT} onChange={(e) => set("ALERT_MOS_CRIT", e.target.value)} />
          </Field>
          <Field label="One-way audio after (seconds)" help="Talk time before one-way audio counts as a problem.">
            <input className="search-input" inputMode="numeric" value={form.ALERT_ONE_WAY_MIN_SECONDS} onChange={(e) => set("ALERT_ONE_WAY_MIN_SECONDS", e.target.value)} />
          </Field>
        </div>
      </div>

      <div className="ov-panel settings-form">
        <h3>Recordings</h3>
        <div className="field-grid">
          <Field label="Keep recordings for (days)" help="0 keeps them forever. Call records and quality data are always kept.">
            <input className="search-input" inputMode="numeric" value={form.RECORDINGS_RETENTION_DAYS} onChange={(e) => set("RECORDINGS_RETENTION_DAYS", e.target.value)} />
          </Field>
          <Field label="Size limit (GB)" help="0 means no limit. The oldest recordings are deleted first.">
            <input className="search-input" inputMode="numeric" value={form.RECORDINGS_MAX_GB} onChange={(e) => set("RECORDINGS_MAX_GB", e.target.value)} />
          </Field>
        </div>
      </div>

      <div className="ov-panel settings-form">
        <h3>Address</h3>
        <div className="field-grid">
          <Field label="Link to Magicalsip" help="Added to notification messages, for example https://magicalsip.example.com">
            <input className="search-input" value={form.NOTIFY_BASE_URL} onChange={(e) => set("NOTIFY_BASE_URL", e.target.value)} />
          </Field>
        </div>
      </div>

      {error && <div className="upload-error-banner" role="alert">{error}</div>}
      {note && <div className="alert-meta settings-note" role="status">{note}</div>}
      <div className="settings-actions">
        <button className="action-btn primary" onClick={save} disabled={busy || !dirty}>Save settings</button>
      </div>
    </div>
  );
}
