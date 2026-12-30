import { useState } from "react";
import { api } from "../../utils/api";
import type { SettingsResponse } from "../../types";
import { Check, Field } from "./SettingsField";

const SECTION_LABELS: Record<string, string> = {
  calls: "Call totals by outcome",
  answer_rate: "Answer rate",
  talk_time: "Average talk time",
  busiest: "Busiest extensions",
  most_missed: "Most missed extensions",
  recordings: "Number of recordings",
  alerts: "Alerts raised",
  after_hours: "Calls outside business hours",
};
const KEYS = ["REPORT_SCHEDULE", "REPORT_HOUR", "REPORT_TIMEZONE", "REPORT_TOP_N"] as const;
const DEFAULTS: Record<string, string> = { REPORT_SCHEDULE: "off", REPORT_HOUR: "8", REPORT_TIMEZONE: "UTC", REPORT_TOP_N: "5" };

function initial(s: SettingsResponse) {
  const f: Record<string, string> = {};
  for (const k of KEYS) f[k] = s.settings[k]?.value || DEFAULTS[k];
  f.REPORT_SECTIONS = s.settings.REPORT_SECTIONS?.value || s.report_sections.join(",");
  return f;
}

export default function SummaryTab({ data, onSaved, onOpenNotifications }:
  { data: SettingsResponse; onSaved: (s: SettingsResponse) => void; onOpenNotifications: () => void }) {
  const [saved, setSaved] = useState(initial(data));
  const [form, setForm] = useState(saved);
  const [error, setError] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const [preview, setPreview] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const dirty = Object.keys(form).some((k) => form[k] !== saved[k]);
  const set = (k: string, v: string) => { setForm({ ...form, [k]: v }); setNote(null); };
  const chosen = form.REPORT_SECTIONS.split(",").filter(Boolean);
  const period = form.REPORT_SCHEDULE === "weekly" ? "weekly" : "daily";

  const toggle = (sec: string, on: boolean) => {
    const next = new Set(chosen);
    on ? next.add(sec) : next.delete(sec);
    set("REPORT_SECTIONS", data.report_sections.filter((x) => next.has(x)).join(","));
  };

  async function save() {
    if (chosen.length === 0) { setError("Pick at least one part for the summary."); return; }
    setBusy(true); setError(null); setNote(null);
    const values: Record<string, string> = {};
    for (const k of Object.keys(form)) if (form[k] !== saved[k]) values[k] = form[k];
    try {
      const s = await api.saveSettings(values);
      const f = initial(s);
      setSaved(f); setForm(f); onSaved(s); setNote("Settings saved.");
    } catch (e) {
      setError(e instanceof Error ? e.message : "The settings could not be saved. Try again.");
    } finally { setBusy(false); }
  }

  async function run(kind: "preview" | "send") {
    setBusy(true); setError(null); setNote(null); setPreview(null);
    try {
      if (kind === "preview") setPreview((await api.getReportPreview(period)).body);
      else {
        const r = await api.sendReportNow(period);
        setNote(!r.configured
          ? "Nothing was sent: no notification method is set to receive the summary."
          : Object.entries(r.channels).map(([c, v]) => `${c}: ${v === "ok" ? "delivered" : "failed"}${r.errors[c] ? ` (${r.errors[c]})` : ""}`).join(" · "));
      }
    } catch (e) {
      setError(e instanceof Error ? e.message : "That did not work. Try again.");
    } finally { setBusy(false); }
  }

  return (
    <div role="tabpanel" aria-label="Scheduled summary">
      <div className="ov-panel settings-form">
        <h3>When</h3>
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
        </div>
        <p className="form-help settings-hint">
          The summary goes to every notification method set to receive it.{" "}
          <button type="button" className="link-btn" onClick={onOpenNotifications}>Choose notification methods</button>
        </p>
      </div>

      <div className="ov-panel settings-form">
        <h3>What it contains</h3>
        <fieldset className="check-group check-group-first">
          <legend className="field-label">Include</legend>
          {data.report_sections.map((sec) => (
            <Check key={sec} label={SECTION_LABELS[sec] ?? sec} checked={chosen.includes(sec)} onChange={(v) => toggle(sec, v)} />
          ))}
        </fieldset>
        <div className="field-grid field-grid-gap">
          <Field label="Extensions listed" help="How many busiest and most missed extensions to show.">
            <select className="search-input" value={form.REPORT_TOP_N} onChange={(e) => set("REPORT_TOP_N", e.target.value)}>
              {[1, 2, 3, 4, 5].map((n) => <option key={n} value={n}>{n}</option>)}
            </select>
          </Field>
        </div>
      </div>

      {error && <div className="upload-error-banner" role="alert">{error}</div>}
      {note && <div className="alert-meta settings-note" role="status">{note}</div>}
      <div className="settings-actions">
        <button className="action-btn primary" onClick={save} disabled={busy || !dirty}>Save settings</button>
        <button className="action-btn" disabled={busy || dirty} title={dirty ? "Save your changes first" : undefined} onClick={() => run("preview")}>Preview summary</button>
        <button className="action-btn" disabled={busy || dirty} title={dirty ? "Save your changes first" : undefined} onClick={() => run("send")}>Send summary now</button>
      </div>
      {preview && <pre className="report-preview">{preview}</pre>}
    </div>
  );
}
