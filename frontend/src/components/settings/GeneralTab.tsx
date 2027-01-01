import { useState } from "react";
import { api } from "../../utils/api";
import type { SettingsResponse } from "../../types";
import { Check, Field } from "./SettingsField";

const KEYS = ["NOTIFY_BASE_URL", "ALERT_MOS_WARN", "ALERT_MOS_CRIT", "ALERT_ONE_WAY_MIN_SECONDS",
  "RECORDINGS_RETENTION_DAYS", "RECORDINGS_MAX_GB", "CALLS_RETENTION_DAYS", "AUDIT_RETENTION_DAYS", "BUSINESS_DAYS", "BUSINESS_START", "BUSINESS_END", "BUSINESS_TIMEZONE"] as const;
const DAYS: [string, string][] = [["mon", "Mon"], ["tue", "Tue"], ["wed", "Wed"], ["thu", "Thu"], ["fri", "Fri"], ["sat", "Sat"], ["sun", "Sun"]];
const DEFAULTS: Record<string, string> = {
  ALERT_MOS_WARN: "3.6", ALERT_MOS_CRIT: "3.1", ALERT_ONE_WAY_MIN_SECONDS: "5",
  RECORDINGS_RETENTION_DAYS: "180", RECORDINGS_MAX_GB: "0", CALLS_RETENTION_DAYS: "0", AUDIT_RETENTION_DAYS: "0",
  BUSINESS_DAYS: "mon,tue,wed,thu,fri", BUSINESS_START: "09:00", BUSINESS_END: "17:00", BUSINESS_TIMEZONE: "UTC",
};

function initial(s: SettingsResponse) {
  const f: Record<string, string> = {};
  for (const k of KEYS) f[k] = s.settings[k]?.value || DEFAULTS[k] || "";
  f.ALERTS_ENABLED = (s.settings.ALERTS_ENABLED?.value || "true") === "false" ? "false" : "true";
  f.PREDICTIVE_ALERTS_ENABLED = (s.settings.PREDICTIVE_ALERTS_ENABLED?.value || "true") === "false" ? "false" : "true";
  f.LIVE_LISTEN_ENABLED = s.settings.LIVE_LISTEN_ENABLED?.value === "true" ? "true" : "false";
  f.BUSINESS_HOURS_ENABLED = s.settings.BUSINESS_HOURS_ENABLED?.value === "true" ? "true" : "false";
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
    for (const k of Object.keys(form)) if (form[k] !== saved[k]) values[k] = k === "ALERTS_ENABLED" || k === "PREDICTIVE_ALERTS_ENABLED" || k === "BUSINESS_HOURS_ENABLED" || k === "LIVE_LISTEN_ENABLED" ? form[k] === "true" : form[k];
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
        <Check label="Warn early: a disk that will fill up soon, far fewer or more calls than usual, and call quality getting worse"
               checked={form.PREDICTIVE_ALERTS_ENABLED === "true"} onChange={(v) => set("PREDICTIVE_ALERTS_ENABLED", v ? "true" : "false")} />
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
        <h3>Live listening</h3>
        <Check label="Allow listening to calls in progress"
               help="Admins can always listen once this is on; each supervisor needs the listen permission set on their user. Adds a Listen button to Live Calls. Every session is recorded in the audit log with who listened and for how long. Only G.711 calls work. Check your local rules on monitoring calls before you turn this on."
               checked={form.LIVE_LISTEN_ENABLED === "true"} onChange={(v) => set("LIVE_LISTEN_ENABLED", v ? "true" : "false")} />
      </div>

      <div className="ov-panel settings-form">
        <h3>Business hours</h3>
        <Check label="Flag calls outside business hours" help="Adds an After hours filter to the call log and counts them in the overview and the scheduled summary."
               checked={form.BUSINESS_HOURS_ENABLED === "true"} onChange={(v) => set("BUSINESS_HOURS_ENABLED", v ? "true" : "false")} />
        {form.BUSINESS_HOURS_ENABLED === "true" && (
          <>
            <fieldset className="day-picker">
              <legend className="form-label">Working days</legend>
              {DAYS.map(([d, label]) => (
                <Check key={d} label={label} checked={form.BUSINESS_DAYS.split(",").includes(d)}
                       onChange={(on) => {
                         const cur = new Set(form.BUSINESS_DAYS.split(",").filter(Boolean));
                         on ? cur.add(d) : cur.delete(d);
                         set("BUSINESS_DAYS", DAYS.map(([x]) => x).filter((x) => cur.has(x)).join(","));
                       }} />
              ))}
            </fieldset>
            <div className="field-grid field-grid-gap">
              <Field label="Opens">
                <input className="search-input" type="time" value={form.BUSINESS_START} onChange={(e) => set("BUSINESS_START", e.target.value)} />
              </Field>
              <Field label="Closes" help="Set it earlier than the opening time for an overnight shift.">
                <input className="search-input" type="time" value={form.BUSINESS_END} onChange={(e) => set("BUSINESS_END", e.target.value)} />
              </Field>
              <Field label="Time zone" help="For example Asia/Dubai.">
                <input className="search-input" value={form.BUSINESS_TIMEZONE} onChange={(e) => set("BUSINESS_TIMEZONE", e.target.value)} />
              </Field>
            </div>
          </>
        )}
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
        <h3>History</h3>
        <div className="field-grid">
          <Field label="Keep calls for (days)" help="0 keeps them forever. Older calls are deleted with their events, alerts and recordings. At least 7 days when set. Export or back up first if you need them.">
            <input className="search-input" inputMode="numeric" value={form.CALLS_RETENTION_DAYS} onChange={(e) => set("CALLS_RETENTION_DAYS", e.target.value)} />
          </Field>
          <Field label="Keep the audit log for (days)" help="0 keeps it forever. At least 30 days when set.">
            <input className="search-input" inputMode="numeric" value={form.AUDIT_RETENTION_DAYS} onChange={(e) => set("AUDIT_RETENTION_DAYS", e.target.value)} />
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
