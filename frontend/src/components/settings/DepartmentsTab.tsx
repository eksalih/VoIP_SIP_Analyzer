import { useCallback, useEffect, useState } from "react";
import { api } from "../../utils/api";
import type { Department, SettingsResponse } from "../../types";
import ConfirmDialog from "../shared/ConfirmDialog";
import { Field } from "./SettingsField";

interface Form { name: string; extensions: string; mos_warn: string; mos_crit: string; one_way: string; }
const EMPTY: Form = { name: "", extensions: "", mos_warn: "", mos_crit: "", one_way: "" };

const num = (s: string) => (s.trim() === "" ? null : Number(s));

function summary(d: Department) {
  const parts: string[] = [];
  if (d.mos_warn !== null) parts.push(`warning below ${d.mos_warn}`);
  if (d.mos_crit !== null) parts.push(`critical below ${d.mos_crit}`);
  if (d.one_way_min_seconds !== null) parts.push(`one-way audio after ${d.one_way_min_seconds}s`);
  return parts.length ? parts.join(", ") : "General alert limits";
}

export default function DepartmentsTab({ general }: { general: SettingsResponse | null }) {
  const [rows, setRows] = useState<Department[] | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [form, setForm] = useState<Form>(EMPTY);
  const [editing, setEditing] = useState<number | null>(null);     // null while adding a new one
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const [removing, setRemoving] = useState<Department | null>(null);

  const g = (k: string, d: string) => general?.settings[k]?.value || d;

  const load = useCallback(() => {
    setLoadError(null);
    api.getDepartments().then((r) => setRows(r.departments)).catch((e) =>
      setLoadError(e instanceof Error ? e.message : "The departments could not be loaded."));
  }, []);
  useEffect(load, [load]);

  const set = (k: keyof Form, v: string) => setForm({ ...form, [k]: v });

  function startEdit(d: Department) {
    setEditing(d.id); setOpen(true); setError(null); setNote(null);
    setForm({ name: d.name, extensions: d.extensions.join(", "),
      mos_warn: d.mos_warn?.toString() ?? "", mos_crit: d.mos_crit?.toString() ?? "", one_way: d.one_way_min_seconds?.toString() ?? "" });
  }
  function startAdd() { setEditing(null); setOpen(true); setForm(EMPTY); setError(null); setNote(null); }

  async function save() {
    setBusy(true); setError(null); setNote(null);
    try {
      await api.saveDepartment(editing, {
        name: form.name, extensions: form.extensions,
        mos_warn: num(form.mos_warn), mos_crit: num(form.mos_crit), one_way_min_seconds: num(form.one_way),
      });
      setNote(`${form.name.trim()} saved.`);
      setOpen(false); setForm(EMPTY); setEditing(null); load();
    } catch (e) {
      setError(e instanceof Error ? e.message : "The department could not be saved. Try again.");
    } finally { setBusy(false); }
  }

  return (
    <div>
      <div className="ov-panel settings-form">
        <div className="method-head">
          <h3>Departments</h3>
          {!open && <button className="action-btn primary" onClick={startAdd}>Add a department</button>}
        </div>
        <p className="form-help settings-note">
          Group extensions, for example Sales or Support, and give a group its own alert limits.
          Anything left empty uses the general limits (quality warning {g("ALERT_MOS_WARN", "3.6")}, critical {g("ALERT_MOS_CRIT", "3.1")}, one-way audio after {g("ALERT_ONE_WAY_MIN_SECONDS", "5")}s).
        </p>

        {open && (
          <div>
            <div className="field-grid field-grid-gap">
              <Field label="Department name">
                <input className="search-input" value={form.name} maxLength={60} autoFocus onChange={(e) => set("name", e.target.value)} />
              </Field>
            </div>
            <Field label="Extensions" help="Separate with commas, spaces or new lines. An extension can belong to one department.">
              <textarea className="search-input" rows={3} value={form.extensions} onChange={(e) => set("extensions", e.target.value)} />
            </Field>
            <div className="field-grid field-grid-gap">
              <Field label="Warning below quality score" help="From 1 to 4.5. Empty uses the general limit.">
                <input className="search-input" inputMode="decimal" value={form.mos_warn} onChange={(e) => set("mos_warn", e.target.value)} />
              </Field>
              <Field label="Critical below quality score">
                <input className="search-input" inputMode="decimal" value={form.mos_crit} onChange={(e) => set("mos_crit", e.target.value)} />
              </Field>
              <Field label="One-way audio after (seconds)">
                <input className="search-input" inputMode="numeric" value={form.one_way} onChange={(e) => set("one_way", e.target.value)} />
              </Field>
            </div>
            <div className="settings-actions">
              <button className="action-btn primary" disabled={busy || !form.name.trim()} onClick={save}>
                {editing === null ? "Add department" : "Save department"}
              </button>
              <button className="action-btn" onClick={() => { setOpen(false); setError(null); }}>Cancel</button>
            </div>
          </div>
        )}
        {error && <div className="upload-error-banner" role="alert">{error}</div>}
        {note && <div className="alert-meta settings-note" role="status">{note}</div>}
      </div>

      <div className="ov-panel">
        {loadError ? (
          <div className="upload-error-banner banner-row" role="alert">
            <span>{loadError}</span><button className="action-btn" onClick={load}>Try again</button>
          </div>
        ) : rows === null ? (
          <div className="loading-state"><div className="spinner" /></div>
        ) : rows.length === 0 ? (
          <div className="empty-state">
            <strong>No departments yet</strong>
            <p>Add one to give a group of extensions its own call-quality and one-way audio limits.</p>
            {!open && <button className="action-btn primary" onClick={startAdd}>Add a department</button>}
          </div>
        ) : (
          <ul className="method-list">
            {rows.map((d) => (
              <li key={d.id} className="method-item">
                <div className="method-main">
                  <div className="alert-title">{d.name}</div>
                  <div className="alert-detail">
                    {d.extensions.length === 0 ? "No extensions yet" : `${d.extensions.length} extension${d.extensions.length > 1 ? "s" : ""}: ${d.extensions.slice(0, 8).join(", ")}${d.extensions.length > 8 ? "…" : ""}`}
                  </div>
                  <div className="alert-meta">{summary(d)}</div>
                </div>
                <div className="alert-actions">
                  <button disabled={busy} onClick={() => startEdit(d)}>Edit</button>
                  <button disabled={busy} onClick={() => setRemoving(d)}>Remove</button>
                </div>
              </li>
            ))}
          </ul>
        )}
      </div>

      {removing && (
        <ConfirmDialog
          title={`Remove the department ${removing.name}?`}
          message="Its extensions go back to the general alert limits. Calls and past alerts are not affected."
          confirmLabel={`Remove ${removing.name}`}
          onConfirm={async () => { await api.deleteDepartment(removing.id); setNote(`${removing.name} removed.`); load(); }}
          onClose={() => setRemoving(null)}
        />
      )}
    </div>
  );
}
