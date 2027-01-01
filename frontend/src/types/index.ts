export type CallStatus = "ANSWERED" | "MISSED" | "REJECTED" | "FAILED" | "CANCELLED" | "UNKNOWN" | "IN_PROGRESS";

export interface SIPEvent {
  id: number;
  timestamp: string | null;
  sip_method: string | null;
  sip_response_code: number | null;
  sip_response_text: string | null;
  source_ip: string | null;
  destination_ip: string | null;
  raw_message: string | null;
  sequence_number: number | null;
}

export interface RTPStream {
  id: number;
  source_ip: string | null;
  source_port: number | null;
  destination_ip: string | null;
  destination_port: number | null;
  ssrc: string | null;
  payload_type: number | null;
  codec: string | null;
  packet_count: number | null;
  expected_packets: number | null;
  packet_loss_count: number | null;
  packet_loss_pct: number | null;
  jitter_ms: number | null;
  jitter_max_ms: number | null;
  duration_seconds: number | null;
  is_one_way: boolean;
  mos: number | null;
}

export interface Call {
  id: number;
  after_hours?: boolean;
  capture_file_id: number | null;
  call_id: string;
  caller: string | null;
  called: string | null;
  display_name: string | null;
  source_ip: string | null;
  destination_ip: string | null;
  user_agent: string | null;
  vendor: string | null;
  vendor_category: string | null;
  source: "upload" | "live";
  has_audio: boolean;
  audio_codec: string | null;
  audio_duration: number | null;
  mos: number | null;
  sip_domain: string | null;
  branch_id: string | null;
  start_time: string | null;
  ring_time: string | null;
  answer_time: string | null;
  end_time: string | null;
  ring_duration: number | null;
  talk_duration: number | null;
  total_duration: number | null;
  status: CallStatus;
  sip_result_code: number | null;
  rejection_reason: string | null;
  created_at: string | null;
  events?: SIPEvent[];
}

export interface CaptureFile {
  id: number;
  filename: string;
  file_size_bytes: number | null;
  packets_parsed: number | null;
  calls_found: number | null;
  answered_count: number | null;
  missed_count: number | null;
  rejected_count: number | null;
  failed_count: number | null;
  cancelled_count: number | null;
  processing_time_seconds: number | null;
  uploaded_at: string | null;
  label: string | null;
}

export interface Analytics {
  total_calls: number;
  answered: number;
  missed: number;
  rejected: number;
  failed: number;
  cancelled: number;
  success_rate: number;
  avg_ring_duration: number | null;
  avg_talk_duration: number | null;
  calls_by_day: { date: string; count: number }[];
  status_distribution: { status: string; count: number; color: string }[];
  rtp_streams_total: number;
  rtp_avg_jitter_ms: number | null;
  rtp_avg_loss_pct: number | null;
  rtp_one_way_count: number;
}

export interface UploadResult {
  status: string;
  file?: string;
  capture_file_id?: number;
  message?: string;
  packets_parsed?: number;
  calls_processed?: number;
  execution_time?: number;
  test_results?: { call_id: string; expected: string; detected: string; result: string }[];
  summary?: Record<string, number>;
}

export interface BatchUploadResult {
  status: string;
  files_processed: number;
  files_ok: number;
  files_failed: number;
  total_packets_parsed: number;
  total_calls_processed: number;
  execution_time: number;
  combined_summary: Record<string, number>;
  files: UploadResult[];
}

export interface AuthUser {
  id: number;
  username: string;
  display_name: string | null;
  role: "admin" | "supervisor" | "user";
  extensions: string[];
  permissions: string[];
}

export interface AdminUser extends AuthUser {
  is_active: boolean;
  department_ids: number[];
  can_listen: boolean;
  last_login: string | null;
}

export interface AuditEntry {
  id: number;
  timestamp: string | null;
  username: string | null;
  action: string;
  call_id: number | null;
  ip: string | null;
  detail: string | null;
}

export interface CaptureStatus {
  state: "running" | "stopped" | "stale" | "not_configured";
  interface?: string;
  error?: string;
  filter?: string;
  recording_enabled?: boolean;
  packets?: number;
  dropped?: number;
  open_calls?: number;
  calls_finalized?: number;
  errors?: number;
  age_seconds?: number;
}

export interface OverviewHour { hour: string; total: number; answered: number; missed: number; other: number; }
export interface Overview {
  window_hours: number;
  generated_at: string;
  total: number;
  answered: number;
  missed: number;
  rejected: number;
  failed: number;
  cancelled: number;
  unknown: number;
  in_progress: number;
  answer_rate: number | null;
  avg_talk_seconds: number | null;
  hourly: OverviewHour[];
  busiest_extensions: { extension: string; calls: number }[];
  most_missed_extensions: { extension: string; missed: number }[];
  recordings: { count: number; bytes?: number; missing?: number };
  after_hours: number | null;
  previous?: { total: number; answered: number; missed: number; answer_rate: number | null };
}

export interface AlertItem {
  id: number;
  created_at: string;
  kind: "poor_quality" | "one_way_audio" | "capture_down" | "capacity" | "volume" | "quality_trend";
  severity: "warning" | "critical";
  title: string;
  detail: string | null;
  call_id: number | null;
  mos: number | null;
  acknowledged_at: string | null;
  acknowledged_by: string | null;
  resolved_at: string | null;
  notified_at: string | null;
  notify_error: string | null;
}

export interface SettingEntry { source: "app" | "environment" | "default"; value?: string; set?: boolean; }
export interface SettingsResponse { settings: Record<string, SettingEntry>; report_sections: string[]; }
export interface NotificationChannel {
  id: number; name: string; type: "email" | "slack" | "teams" | "webhook"; type_label: string;
  enabled: boolean; for_alerts: boolean; for_summary: boolean; min_severity: "warning" | "critical";
  config: Record<string, string | number>; secrets_set: Record<string, boolean>;
}
export interface ChannelList { channels: NotificationChannel[]; types: { id: string; label: string }[]; }
export interface ChannelInput {
  name: string; type?: string; enabled: boolean; for_alerts: boolean; for_summary: boolean; min_severity: string;
  config: Record<string, string | number>;
}
export interface ReportPreview { subject: string; body: string; }
export interface NotificationTestResult { configured: boolean; channels: Record<string, "ok" | "failed">; errors: Record<string, string>; }

export interface FollowupCaller {
  caller: string;
  caller_name: string | null;
  count: number;
  last_missed: string;
  latest_call_id: number;
  call_ids: number[];
  extensions: { extension: string; name: string | null }[];
}

export interface BackupInfo {
  name: string; bytes: number; created_at: string; kind: "auto" | "manual"; counts: Record<string, number>;
}
export interface BackupList {
  backups: BackupInfo[]; supported: boolean; folder: string;
  automatic: { enabled: boolean; hour: number; keep: number };
}

export interface ApiKeyInfo {
  id: number; name: string; prefix: string; department_ids: number[]; allow_recordings: boolean;
  expires_at: string | null; created_by: string | null; created_at: string | null; last_used_at: string | null;
}

export interface Department {
  id: number;
  name: string;
  extensions: string[];
  mos_warn: number | null;
  mos_crit: number | null;
  one_way_min_seconds: number | null;
}

export interface DepartmentInput {
  name: string;
  extensions: string;
  mos_warn: number | null;
  mos_crit: number | null;
  one_way_min_seconds: number | null;
}
