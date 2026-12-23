import { useCallback, useEffect, useState } from "react";
import { api } from "../../utils/api";
import { useExtensionNames } from "../../utils/extensions";
import ConfirmDialog from "../shared/ConfirmDialog";
import { Field } from "./SettingsField";

interface Row { extension: string; name: string; }

export default function ExtensionsTab() {
  const { reload } = useExtensionNames();
  const [rows, setRows] = useState<Row[] | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [ext, setExt] = useState("");
  const [name, setName] = useState("");
  const [editing, setEditing] = useState<string | null>(null);
  const [editName, setEditName] = useState("");
  const [bulk, setBulk] = useState("");
  const [showBulk, setShowBulk] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const [removing, setRemoving] = useState<Row | null>(null);
  const [filter, setFilter] = useState("");

  const load = useCallback(() => {
    setLoadError(null);
    api.getExtensions().then((r) => setRows(r.extensions)).catch((e) =>
      setLoadError(e instanceof Error ? e.message : "The extension names could not be loaded."));
  }, []);
  useEffect(load, [load]);

  const changed = () => { load(); reload(); };

  async function run(fn: () => Promise<void>) {
    setBusy(true); setError(null); setNote(null);
    try { await fn(); } catch (e) { setError(e instanceof Error ? e.message : "That did not work. Try again."); }
    finally { setBusy(false); }
  }

  const add = () => run(async () => {
    await api.setExtensionName(ext.trim(), name);
    setNote(`${name.trim()} saved for ${ext.trim()}.`);
    setExt(""); setName(""); changed();
  });
  const saveEdit = (row: Row) => run(async () => {
    await api.setExtensionName(row.extension, editName);
    setEditing(null); setNote(`${row.extension} renamed.`); changed();
  });
  const importBulk = () => run(async () => {
    const r = await api.importExtensionNames(bulk);
    const skipped = r.skipped_lines.length
      ? ` Skipped line${r.skipped_lines.length > 1 ? "s" : ""} ${r.skipped_lines.slice(0, 10).join(", ")}${r.skipped_lines.length > 10 ? "…" : ""}: use "1001,Reception".`
      : "";
    setNote(`${r.added} added, ${r.updated} updated.${skipped}`);
    if (!r.skipped_lines.length) { setBulk(""); setShowBulk(false); }
    changed();
  });

  const shown = (rows ?? []).filter((r) => {
    const f = filter.trim().toLowerCase();
    return !f || r.extension.toLowerCase().includes(f) || r.name.toLowerCase().includes(f);
  });

  return (
    <div>
      <div className="ov-panel settings-form">
        <h3>Extension names</h3>
        <p className="form-help settings-note">A name shows beside the number everywhere calls are listed, for example "Reception 1001".</p>
        <div className="field-grid field-grid-gap">
          <Field label="Extension">
            <input className="search-input" value={ext} maxLength={32} placeholder="1001" onChange={(e) => setExt(e.target.value)} />
          </Field>
          <Field label="Name">
            <input className="search-input" value={name} maxLength={100} placeholder="Reception"
                   onChange={(e) => setName(e.target.value)}
                   onKeyDown={(e) => { if (e.key === "Enter" && ext.trim() && name.trim() && !busy) add(); }} />
          </Field>
        </div>
        <div className="settings-actions">
          <button className="action-btn primary" disabled={busy || !ext.trim() || !name.trim()} onClick={add}>Save name</button>
          <button className="action-btn" onClick={() => setShowBulk(!showBulk)} aria-expanded={showBulk}>Import a list</button>
        </div>
        {showBulk && (
          <div>
            <Field label="One extension per line" help='Write each line as 1001,Reception. Existing names are updated.'>
              <textarea className="search-input" rows={6} value={bulk} onChange={(e) => setBulk(e.target.value)}
                        placeholder={"1001,Reception\n1002,Sales"} />
            </Field>
            <div className="settings-actions">
              <button className="action-btn primary" disabled={busy || !bulk.trim()} onClick={importBulk}>Import names</button>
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
            <strong>No extension names yet</strong>
            <p>Add a name above, or import a list, so calls read "Reception" instead of a bare number.</p>
          </div>
        ) : (
          <>
            <div className="method-head">
              <h3>{rows.length} named extension{rows.length > 1 ? "s" : ""}</h3>
              {rows.length > 8 && (
                <Field label="Find an extension">
                  <input className="search-input" value={filter} onChange={(e) => setFilter(e.target.value)} placeholder="Number or name" />
                </Field>
              )}
            </div>
            {shown.length === 0 ? <p className="form-help">No match. Try a shorter search.</p> : (
              <ul className="method-list">
                {shown.map((r) => (
                  <li key={r.extension} className="method-item">
                    {editing === r.extension ? (
                      <>
                        <div className="method-main">
                          <div className="alert-detail">{r.extension}</div>
                          <input className="search-input" autoFocus value={editName} maxLength={100} aria-label={`Name for ${r.extension}`}
                                 onChange={(e) => setEditName(e.target.value)}
                                 onKeyDown={(e) => {
                                   if (e.key === "Enter" && editName.trim()) saveEdit(r);
                                   if (e.key === "Escape") setEditing(null);
                                 }} />
                        </div>
                        <div className="alert-actions">
                          <button disabled={busy || !editName.trim()} onClick={() => saveEdit(r)}>Save</button>
                          <button onClick={() => setEditing(null)}>Cancel</button>
                        </div>
                      </>
                    ) : (
                      <>
                        <div className="method-main">
                          <div className="alert-title">{r.name}</div>
                          <div className="alert-detail">{r.extension}</div>
                        </div>
                        <div className="alert-actions">
                          <button disabled={busy} onClick={() => { setEditing(r.extension); setEditName(r.name); setNote(null); }}>Edit</button>
                          <button disabled={busy} onClick={() => setRemoving(r)}>Remove</button>
                        </div>
                      </>
                    )}
                  </li>
                ))}
              </ul>
            )}
          </>
        )}
      </div>

      {removing && (
        <ConfirmDialog
          title={`Remove the name ${removing.name}?`}
          message={`Extension ${removing.extension} will show as a plain number again. Its calls are not affected.`}
          confirmLabel={`Remove ${removing.name}`}
          onConfirm={async () => { await api.deleteExtensionName(removing.extension); setNote(`Name removed from ${removing.extension}.`); changed(); }}
          onClose={() => setRemoving(null)}
        />
      )}
    </div>
  );
}
