import type { CallStatus } from "../types";

export const STATUS_COLORS: Record<CallStatus, string> = {
  ANSWERED:  "#4caf50",
  MISSED:    "#ff9800",
  REJECTED:  "#f44336",
  FAILED:    "#9e9e9e",
  CANCELLED: "#2196f3",
  UNKNOWN:   "#607d8b",
  IN_PROGRESS: "#00acc1",
};

export const STATUS_BG: Record<CallStatus, string> = {
  ANSWERED:  "#e8f5e9",
  MISSED:    "#fff3e0",
  REJECTED:  "#ffebee",
  FAILED:    "#f5f5f5",
  CANCELLED: "#e3f2fd",
  UNKNOWN:   "#eceff1",
  IN_PROGRESS: "#e0f7fa",
};

export function formatDuration(seconds: number | null): string {
  if (seconds === null || seconds === undefined) return "—";
  if (seconds < 60) return `${Math.round(seconds)}s`;
  const m = Math.floor(seconds / 60);
  const s = Math.round(seconds % 60);
  return `${m}m ${s}s`;
}

/**
 * The server stores times in UTC without a timezone marker ("2026-11-24T10:49:20").
 * A browser would read that as local time and show it hours off, so it is parsed as UTC
 * and displayed in the viewer's own timezone.
 */
export function parseServerTime(iso: string): Date {
  return new Date(/(Z|[+-]\d\d:?\d\d)$/.test(iso) ? iso : `${iso}Z`);
}

/** Local date and time with milliseconds, for SIP message timestamps. */
export function formatDateTimeMs(iso: string | null): string {
  if (!iso) return "—";
  const d = parseServerTime(iso);
  const pad = (n: number, w = 2) => String(n).padStart(w, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ` +
    `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}.${pad(d.getMilliseconds(), 3)}`;
}

export function formatDateTime(iso: string | null): string {
  if (!iso) return "—";
  return parseServerTime(iso).toLocaleString(undefined, {
    month: "short", day: "numeric",
    hour: "2-digit", minute: "2-digit", second: "2-digit",
  });
}

export function formatTime(iso: string | null): string {
  if (!iso) return "—";
  return parseServerTime(iso).toLocaleTimeString(undefined, {
    hour: "2-digit", minute: "2-digit", second: "2-digit",
  });
}

export function shortCallId(callId: string): string {
  return callId.length > 24 ? `${callId.slice(0, 12)}…${callId.slice(-8)}` : callId;
}

export function sipEventLabel(event: { sip_method?: string | null; sip_response_code?: number | null; sip_response_text?: string | null }): string {
  if (event.sip_response_code) {
    return `${event.sip_response_code} ${event.sip_response_text || ""}`.trim();
  }
  return event.sip_method || "?";
}

export function formatBytes(n: number): string {
  if (n < 1024) return `${n} B`;
  const units = ["KB", "MB", "GB", "TB"];
  let v = n / 1024, i = 0;
  while (v >= 1024 && i < units.length - 1) { v /= 1024; i++; }
  return `${v < 10 ? v.toFixed(1) : Math.round(v)} ${units[i]}`;
}
