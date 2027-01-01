import type { Call, Analytics, UploadResult, BatchUploadResult, CaptureFile, AuthUser, AdminUser, AuditEntry, CaptureStatus, Overview, AlertItem, SettingsResponse, ChannelList, ChannelInput, NotificationChannel, ReportPreview, NotificationTestResult, FollowupCaller, Department, DepartmentInput, BackupInfo, BackupList, ApiKeyInfo } from "../types";
import { AUTH_EXPIRED_EVENT, getToken, setToken } from "./auth";

const BASE = import.meta.env.VITE_API_URL || "http://localhost:8000";

/** WebSocket address of an API path (same host as the API, ws or wss to match). */
export function wsUrl(path: string): string {
  const base = BASE.startsWith("http") ? BASE : window.location.origin + BASE;
  return base.replace(/^http/, "ws") + path;
}

function withAuth(opts?: RequestInit): RequestInit {
  const token = getToken();
  if (!token) return opts ?? {};
  return { ...opts, headers: { ...(opts?.headers as Record<string, string> | undefined), Authorization: `Bearer ${token}` } };
}

/** Turns whatever the server sent into one readable sentence (FastAPI sends a list for invalid input). */
function errorText(detail: unknown, status: number): string {
  if (typeof detail === "string" && detail.trim()) return detail;
  if (Array.isArray(detail)) {
    const parts = detail
      .map((d) => (d && typeof d === "object" && "msg" in d ? String((d as { msg: unknown }).msg) : ""))
      .filter(Boolean);
    if (parts.length) return `Check the values and try again: ${parts.join("; ")}`;
  }
  if (status === 403) return "You do not have permission to do that.";
  if (status === 404) return "That no longer exists. Refresh the page and try again.";
  if (status >= 500) return "Something went wrong on the server. Try again in a moment.";
  return `The request failed (${status}).`;
}

async function apiFetch<T>(path: string, opts?: RequestInit): Promise<T> {
  let res: Response;
  try {
    res = await fetch(`${BASE}${path}`, withAuth(opts));
  } catch {
    throw new Error("Cannot reach the server. Check that Magicalsip is running and your connection, then try again.");
  }
  if (res.status === 401 && !path.startsWith("/auth/login")) {
    setToken(null);
    window.dispatchEvent(new Event(AUTH_EXPIRED_EVENT));
  }
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(errorText((err as { detail?: unknown }).detail, res.status));
  }
  if (res.status === 204) return undefined as T;
  return res.json();
}

export const api = {
  getCalls: (params?: { status?: string; search?: string; limit?: number; captureFileId?: number; vendor?: string; source?: string; afterHours?: boolean }) => {
    const q = new URLSearchParams();
    if (params?.status) q.set("status", params.status);
    if (params?.search) q.set("search", params.search);
    if (params?.limit) q.set("limit", String(params.limit));
    if (params?.captureFileId) q.set("capture_file_id", String(params.captureFileId));
    if (params?.vendor) q.set("vendor", params.vendor);
    if (params?.source) q.set("source", params.source);
    if (params?.afterHours) q.set("after_hours", "true");
    return apiFetch<Call[]>(`/calls?${q.toString()}`);
  },

  getCaptureStatus: () => apiFetch<CaptureStatus>("/capture/status"),

  getAlerts: (status: "open" | "all") => apiFetch<AlertItem[]>(`/alerts?status=${status}`),

  getListenStatus: () => apiFetch<{ enabled: boolean }>("/listen/status"),

  getFollowups: (days: number) => apiFetch<{ days: number; callers: FollowupCaller[] }>(`/followups?days=${days}`),

  markFollowupsDone: (callIds: number[]) =>
    apiFetch<{ marked: number }>("/followups/done", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ call_ids: callIds }) }),

  getAlertCount: () => apiFetch<{ open: number }>("/alerts/count"),

  acknowledgeAlert: (id: number) => apiFetch<AlertItem>(`/alerts/${id}/acknowledge`, { method: "POST" }),

  acknowledgeAllAlerts: () => apiFetch<{ acknowledged: number }>("/alerts/acknowledge-all", { method: "POST" }),

  getSettings: () => apiFetch<SettingsResponse>("/settings"),

  saveSettings: (values: Record<string, string | boolean | number>) =>
    apiFetch<SettingsResponse>("/settings", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ values }),
    }),

  getApiKeys: () => apiFetch<{ tokens: ApiKeyInfo[] }>("/api-keys"),

  createApiKey: (body: { name: string; department_ids: number[]; allow_recordings: boolean; expires_days: number | null }) =>
    apiFetch<ApiKeyInfo & { token: string }>("/api-keys", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }),

  deleteApiKey: (id: number) => apiFetch<void>(`/api-keys/${id}`, { method: "DELETE" }),

  getBackups: () => apiFetch<BackupList>("/backups"),

  createBackup: () => apiFetch<BackupInfo>("/backups", { method: "POST" }),

  deleteBackup: (name: string) => apiFetch<void>(`/backups/${encodeURIComponent(name)}`, { method: "DELETE" }),

  getDepartments: () => apiFetch<{ departments: Department[] }>("/departments"),

  saveDepartment: (id: number | null, body: DepartmentInput) => apiFetch<Department>(
    id === null ? "/departments" : `/departments/${id}`,
    { method: id === null ? "POST" : "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }),

  deleteDepartment: (id: number) => apiFetch<void>(`/departments/${id}`, { method: "DELETE" }),

  getExtensions: () => apiFetch<{ extensions: { extension: string; name: string }[] }>("/extensions"),

  setExtensionName: (ext: string, name: string) => apiFetch<{ extension: string; name: string }>(
    `/extensions/${encodeURIComponent(ext)}`,
    { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ name }) }),

  deleteExtensionName: (ext: string) => apiFetch<void>(`/extensions/${encodeURIComponent(ext)}`, { method: "DELETE" }),

  importExtensionNames: (text: string) => apiFetch<{ added: number; updated: number; skipped_lines: number[] }>(
    "/extensions/import",
    { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ text }) }),

  getChannels: () => apiFetch<ChannelList>("/notifications/channels"),

  createChannel: (body: ChannelInput) => apiFetch<NotificationChannel>("/notifications/channels", {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  }),

  updateChannel: (id: number, body: Partial<ChannelInput>) => apiFetch<NotificationChannel>(`/notifications/channels/${id}`, {
    method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  }),

  deleteChannel: (id: number) => apiFetch<void>(`/notifications/channels/${id}`, { method: "DELETE" }),

  testChannel: (id: number) => apiFetch<{ ok: boolean; error: string | null }>(`/notifications/channels/${id}/test`, { method: "POST" }),

  getReportPreview: (period: "daily" | "weekly") => apiFetch<ReportPreview>(`/reports/preview?period=${period}`),

  sendReportNow: (period: "daily" | "weekly") =>
    apiFetch<NotificationTestResult>(`/reports/send-now?period=${period}`, { method: "POST" }),

  getOutlook: () => apiFetch<{ disks: { label: string; free: number; total: number; days_left: number | null; level: string | null }[] }>("/overview/outlook"),
  getOverview: (hours: number) => apiFetch<Overview>(`/overview?hours=${hours}`),

  getCall: (id: number) => apiFetch<Call>(`/calls/${id}`),

  getCallEvents: (id: number) => apiFetch<Call["events"]>(`/calls/${id}/events`),

  getCallMedia: (id: number) => apiFetch<import("../types").RTPStream[]>(`/calls/${id}/media`),

  // <audio> and <a> cannot send an Authorization header, so recordings are fetched with the
  // token and played from a blob URL (v2.3.0). Seeking works because the whole file is local.
  fetchCallAudio: async (id: number, download = false): Promise<Blob> => {
    const res = await fetch(`${BASE}/calls/${id}/audio${download ? "?download=1" : ""}`, withAuth());
    if (res.status === 401) {
      setToken(null);
      window.dispatchEvent(new Event(AUTH_EXPIRED_EVENT));
    }
    if (!res.ok) {
      const err = await res.json().catch(() => ({ detail: res.statusText }));
      throw new Error(err.detail || `HTTP ${res.status}`);
    }
    return res.blob();
  },

  /** Authenticated file download (CSV/PDF exports): a plain link cannot send the login token. */
  downloadFile: async (path: string): Promise<void> => {
    let res: Response;
    try {
      res = await fetch(`${BASE}${path}`, withAuth());
    } catch {
      throw new Error("Cannot reach the server. Check that Magicalsip is running and your connection, then try again.");
    }
    if (res.status === 401) {
      setToken(null);
      window.dispatchEvent(new Event(AUTH_EXPIRED_EVENT));
    }
    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      throw new Error(errorText((err as { detail?: unknown }).detail, res.status));
    }
    const match = /filename="?([^";]+)"?/.exec(res.headers.get("Content-Disposition") || "");
    const url = URL.createObjectURL(await res.blob());
    const a = document.createElement("a");
    a.href = url;
    a.download = match ? match[1] : "export";
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 10_000);
  },

  login: (username: string, password: string) =>
    apiFetch<{ token: string; user: AuthUser }>("/auth/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ username, password }),
    }),

  listUsers: () => apiFetch<AdminUser[]>("/users"),

  createUser: (u: { username: string; password: string; display_name?: string; role: string; extensions: string[]; department_ids?: number[]; can_listen?: boolean }) =>
    apiFetch<AdminUser>("/users", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(u),
    }),

  updateUser: (id: number, patch: { display_name?: string; role?: string; extensions?: string[]; department_ids?: number[]; can_listen?: boolean; is_active?: boolean; password?: string }) =>
    apiFetch<AdminUser>(`/users/${id}`, {
      method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify(patch),
    }),

  deleteUser: (id: number) => apiFetch<{ deleted: number }>(`/users/${id}`, { method: "DELETE" }),

  getAudit: (params?: { action?: string; username?: string; limit?: number }) => {
    const q = new URLSearchParams();
    if (params?.action) q.set("action", params.action);
    if (params?.username) q.set("username", params.username);
    q.set("limit", String(params?.limit ?? 200));
    return apiFetch<AuditEntry[]>(`/audit?${q.toString()}`);
  },

  me: () => apiFetch<AuthUser>("/auth/me"),

  changePassword: (current_password: string, new_password: string) =>
    apiFetch<{ status: string; token?: string }>("/auth/change-password", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ current_password, new_password }),
    }),

  deleteCall: (id: number) => apiFetch<void>(`/calls/${id}`, { method: "DELETE" }),

  clearAllData: () => apiFetch<{ status: string; message: string; deleted: Record<string, number> }>(
    "/calls/clear-all?confirm=true",
    { method: "DELETE" }
  ),

  getAnalytics: () => apiFetch<Analytics>("/analytics"),

  uploadPcap: (file: File, expectedStatus?: string): Promise<UploadResult> => {
    const fd = new FormData();
    fd.append("file", file);
    if (expectedStatus) fd.append("expected_status", expectedStatus);
    return apiFetch<UploadResult>("/upload-pcap", { method: "POST", body: fd });
  },

  uploadPcapBatch: (files: File[], expectedStatus?: string): Promise<BatchUploadResult> => {
    const fd = new FormData();
    files.forEach((f) => fd.append("files", f));
    if (expectedStatus) fd.append("expected_status", expectedStatus);
    return apiFetch<BatchUploadResult>("/upload-pcap/batch", { method: "POST", body: fd });
  },

  getCaptureFiles: (params?: { limit?: number }) => {
    const q = new URLSearchParams();
    if (params?.limit) q.set("limit", String(params.limit));
    return apiFetch<CaptureFile[]>(`/capture-files?${q.toString()}`);
  },

  getCaptureFile: (id: number) => apiFetch<CaptureFile>(`/capture-files/${id}`),

  patchCaptureFile: (id: number, label: string | null) =>
    apiFetch<CaptureFile>(`/capture-files/${id}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ label }),
    }),

  deleteCaptureFile: (id: number) => apiFetch<void>(`/capture-files/${id}`, { method: "DELETE" }),

  replayTest: (file: File, expectedStatus: string) => {
    const fd = new FormData();
    fd.append("file", file);
    fd.append("expected_status", expectedStatus);
    return apiFetch<any>("/replay-test", { method: "POST", body: fd });
  },

  getTestHistory: () => apiFetch<any[]>("/replay-test/history"),

  health: () => apiFetch<{ status: string; version: string; database: string }>("/health"),
};
