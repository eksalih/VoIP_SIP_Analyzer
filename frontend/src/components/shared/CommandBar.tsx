import { useEffect, useMemo, useRef, useState } from "react";
import type { Page } from "../../App";
import { api } from "../../utils/api";
import { formatTime } from "../../utils/format";
import type { Call } from "../../types";
import Icon, { type IconName } from "./Icons";
import { useDialogFocus } from "../../utils/useDialogFocus";
import { useExtensionNames, useExtLabel } from "../../utils/extensions";

export const PAGE_LABELS: Record<Page, string> = {
  overview: "Overview", dashboard: "Call Log", live: "Live Calls", followup: "Follow-up", alerts: "Alerts", analytics: "Analytics",
  replay: "Replay Test", users: "Users", settings: "Settings", audit: "Audit Log",
};

interface Props {
  allowedPages: Page[];
  onNavigate: (p: Page) => void;
  onOpenCall: (id: number) => void;
  onClose: () => void;
}

type Item = { key: string; icon: IconName; title: string; hint: string; run: () => void };

/** Ctrl/Cmd+K: jump to a page, or find a call by number or call id. */
export default function CommandBar({ allowedPages, onNavigate, onOpenCall, onClose }: Props) {
  const [q, setQ] = useState("");
  const [calls, setCalls] = useState<Call[]>([]);
  const [failed, setFailed] = useState(false);
  const [sel, setSel] = useState(0);
  const { names } = useExtensionNames();
  const label = useExtLabel();
  const input = useRef<HTMLInputElement>(null);
  const box = useRef<HTMLDivElement>(null);
  useDialogFocus(box, onClose);
  const latest = useRef(0);

  useEffect(() => { input.current?.focus(); }, []);

  useEffect(() => {
    const term = q.trim();
    setFailed(false);
    const mine = ++latest.current;            // also invalidates a response still on its way for the old text
    if (term.length < 2) { setCalls([]); return; }
    const t = setTimeout(() => {
      // A typed name finds the extensions that carry it, so "recep" finds Reception's calls too
      const wanted = term.toLowerCase();
      const byName = Object.entries(names).filter(([, n]) => n.toLowerCase().includes(wanted)).map(([e]) => e);
      Promise.all([term, ...byName.slice(0, 3)].map((s) => api.getCalls({ search: s, limit: 6 })))
        .then((lists) => {
          const seen = new Set<number>();
          return lists.flat().filter((c) => !seen.has(c.id) && seen.add(c.id)).slice(0, 6);
        })
        .then((r) => { if (mine === latest.current) setCalls(r); })
        .catch(() => { if (mine === latest.current) { setCalls([]); setFailed(true); } });
    }, 200);
    return () => clearTimeout(t);
  }, [q, names]);

  const items: Item[] = useMemo(() => {
    const term = q.trim().toLowerCase();
    const pages: Item[] = allowedPages
      .filter((p) => !term || PAGE_LABELS[p].toLowerCase().includes(term))
      .map((p) => ({ key: `p-${p}`, icon: p as IconName, title: PAGE_LABELS[p], hint: "Go to page",
                     run: () => onNavigate(p) }));
    const found: Item[] = calls.map((c) => ({
      key: `c-${c.id}`, icon: "phone", title: `${label(c.caller)} → ${label(c.called)}`,
      hint: `${c.status.replace("_", " ").toLowerCase()} · ${c.start_time ? formatTime(c.start_time) : ""}`,
      run: () => onOpenCall(c.id),
    }));
    return [...found, ...pages];
  }, [q, calls, allowedPages, onNavigate, onOpenCall]);

  useEffect(() => { setSel(0); }, [items.length]);

  const choose = (i: Item | undefined) => { if (i) { i.run(); onClose(); } };

  const onKey = (e: React.KeyboardEvent) => {
    if (e.key === "ArrowDown") { e.preventDefault(); setSel((s) => Math.min(s + 1, items.length - 1)); }
    else if (e.key === "ArrowUp") { e.preventDefault(); setSel((s) => Math.max(s - 1, 0)); }
    else if (e.key === "Enter") { e.preventDefault(); choose(items[sel]); }
  };

  return (
    <div className="cmd-overlay" onMouseDown={(e) => { if (e.target === e.currentTarget) onClose(); }}>
      <div ref={box} className="cmd-box" role="dialog" aria-modal="true" aria-label="Search" onKeyDown={onKey}>
        <div className="cmd-input-row">
          <Icon name="search" />
          <input ref={input} value={q} onChange={(e) => setQ(e.target.value)} aria-label="Search pages and calls"
                 placeholder="Search a page, an extension or a call ID" role="combobox"
                 aria-expanded={items.length > 0} aria-autocomplete="list" aria-controls="cmd-list" aria-activedescendant={items[sel] ? `cmd-${items[sel].key}` : undefined} />
          <kbd>Esc</kbd>
        </div>
        <div className="sr-only" role="status" aria-live="polite">{items.length === 0 ? "No results" : `${items.length} result${items.length > 1 ? "s" : ""}`}</div>
        <ul id="cmd-list" className="cmd-list" role="listbox">
          {items.map((it, i) => (
            <li key={it.key} id={`cmd-${it.key}`} role="option" aria-selected={i === sel}
                className={`cmd-item${i === sel ? " sel" : ""}`}
                onMouseMove={() => setSel(i)} onClick={() => choose(it)}>
              <Icon name={it.icon} />
              <span className="cmd-title">{it.title}</span>
              <span className="cmd-hint">{it.hint}</span>
            </li>
          ))}
          {items.length === 0 && (
            <li className="cmd-empty" role="presentation">
              {failed ? "Search could not run. Try again." : q.trim().length < 2 ? "Type to search." : "No match. Try a shorter number."}
            </li>
          )}
        </ul>
      </div>
    </div>
  );
}
