import { useCallback, useEffect, useState } from "react";
import { api } from "../../utils/api";
import { formatDateTime } from "../../utils/format";
import type { ApiKeyInfo, Department } from "../../types";
import ConfirmDialog from "../shared/ConfirmDialog";
import { Check, Field } from "./SettingsField";

const EXPIRY = [{ v: "", l: "Never" }, { v: "30", l: "30 days" }, { v: "90", l: "90 days" }, { v: "365", l: "1 year" }];

export default function ApiKeysTab() {
  const [keys, setKeys] = useState<ApiKeyInfo[] | null>(null);
  const [depts, setDepts] = useState<Department[]>([]);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [open, setOpen] = useState(false);
  const [name, setName] = useState("");
  const [deptIds, setDeptIds] = useState<number[]>([]);
  const [recordings, setRecordings] = useState(false);
  const [expiry, setExpiry] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [created, setCreated] = useState<{ name: string; token: string } | null>(null);
  const [copied, setCopied] = useState(false);
  const [removing, setRemoving] = useState<ApiKeyInfo | null>(null);

  const load = useCallback(() => {
    setLoadError(null);
    Promise.all([api.getApiKeys(), api.getDepartments()]).then(([k, d]) => { setKeys(k.tokens); setDepts(d.departments); })
      .catch((e) => setLoadError(e instanceof Error ? e.message : "The API keys could not be loaded."));
  }, []);
  useEffect(load, [load]);

  async function create() {
    setBusy(true); setError(null);
    try {
      const r = await api.createApiKey({ name, department_ids: deptIds, allow_recordings: recordings, expires_days: expiry ? Number(expiry) : null });
      setCreated({ name: r.name, token: r.token }); setCopied(false);
      setOpen(false); setName(""); setDeptIds([]); setRecordings(false); setExpiry("");
      load();
    } catch (e) {
      setError(e instanceof Error ? e.message : "The key could not be created. Try again.");
    } finally { setBusy(false); }
  }

  async function copy() {
    if (!created) return;
    try { await navigator.clipboard.writeText(created.token); setCopied(true); } catch { setCopied(false); }
  }

  const deptName = (id: number) => depts.find((d) => d.id === id)?.name ?? "removed department";
  const scope = (k: ApiKeyInfo) => (k.department_ids.length ? k.department_ids.map(deptName).join(", ") : "All calls") + (k.allow_recordings ? " · recordings" : "");

  if (loadError) {
    return (
      <div className="ov-panel upload-error-banner banner-row" role="alert">
        <span>{loadError}</span><button className="action-btn" onClick={load}>Try again</button>
      </div>
    );
  }
  if (!keys) return <div className="loading-state"><div className="spinner" /></div>;

  return (
    <div>
      <div className="ov-panel settings-form">
        <div className="method-head">
          <h3>API keys</h3>
          {!open && <button className="action-btn primary" onClick={() => { setOpen(true); setCreated(null); setError(null); }}>Create a key</button>}
        </div>
        <p className="form-help settings-note">
          Let another system read call data, for example a BI tool. Keys are read-only, can be limited to departments, and work like
          <code> Authorization: Bearer msk_…</code> on any API address.
        </p>

        {created && (
          <div className="key-reveal" role="status">
            <strong>Copy the key for {created.name} now. It is not shown again.</strong>
            <code className="key-value">{created.token}</code>
            <div className="settings-actions">
              <button className="action-btn primary" onClick={copy}>{copied ? "Copied" : "Copy key"}</button>
              <button className="action-btn" onClick={() => setCreated(null)}>I have saved it</button>
            </div>
          </div>
        )}

        {open && (
          <div>
            <div className="field-grid field-grid-gap">
              <Field label="Name" help="What uses this key, for example Power BI.">
                <input className="search-input" value={name} maxLength={60} autoFocus onChange={(e) => setName(e.target.value)} />
              </Field>
              <Field label="Expires">
                <select className="search-input" value={expiry} onChange={(e) => setExpiry(e.target.value)}>
                  {EXPIRY.map((o) => <option key={o.v} value={o.v}>{o.l}</option>)}
                </select>
              </Field>
            </div>
            {depts.length > 0 && (
              <fieldset className="day-picker">
                <legend className="form-label">Departments</legend>
                {depts.map((d) => (
                  <Check key={d.id} label={d.name} checked={deptIds.includes(d.id)}
                         onChange={(on) => setDeptIds(on ? [...deptIds, d.id] : deptIds.filter((x) => x !== d.id))} />
                ))}
                <span className="form-help">{deptIds.length ? "This key sees only calls of the chosen departments." : "None chosen: this key sees all calls."}</span>
              </fieldset>
            )}
            <Check label="Allow playing and downloading recordings" help="Off by default. Anyone holding the key could fetch call audio."
                   checked={recordings} onChange={setRecordings} />
            <div className="settings-actions">
              <button className="action-btn primary" disabled={busy || !name.trim()} onClick={create}>{busy ? "Creating…" : "Create key"}</button>
              <button className="action-btn" onClick={() => { setOpen(false); setError(null); }}>Cancel</button>
            </div>
          </div>
        )}
        {error && <div className="upload-error-banner" role="alert">{error}</div>}
      </div>

      <div className="ov-panel">
        {keys.length === 0 ? (
          <div className="empty-state">
            <strong>No API keys yet</strong>
            <p>Create one to let another system read call data.</p>
            {!open && <button className="action-btn primary" onClick={() => setOpen(true)}>Create a key</button>}
          </div>
        ) : (
          <ul className="method-list">
            {keys.map((k) => (
              <li key={k.id} className="method-item">
                <div className="method-main">
                  <div className="alert-title">{k.name} <span className="alert-meta">{k.prefix}…</span></div>
                  <div className="alert-detail">{scope(k)}</div>
                  <div className="alert-meta">
                    {k.last_used_at ? `Last used ${formatDateTime(k.last_used_at)}` : "Never used"}
                    {k.expires_at ? ` · expires ${formatDateTime(k.expires_at)}` : ""}
                    {k.created_by ? ` · created by ${k.created_by}` : ""}
                  </div>
                </div>
                <div className="alert-actions"><button onClick={() => setRemoving(k)}>Revoke</button></div>
              </li>
            ))}
          </ul>
        )}
      </div>

      {removing && (
        <ConfirmDialog
          title={`Revoke the key ${removing.name}?`}
          message="Anything using this key stops working straight away. This cannot be undone."
          confirmLabel={`Revoke ${removing.name}`}
          onConfirm={async () => { await api.deleteApiKey(removing.id); load(); }}
          onClose={() => setRemoving(null)}
        />
      )}
    </div>
  );
}
