from pydantic import BaseModel, ConfigDict, computed_field
from datetime import datetime
from typing import Optional
from app.models.call import CallStatus
from app.services.business_hours import is_after_hours


class SIPEventSchema(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    timestamp: Optional[datetime] = None
    sip_method: Optional[str] = None
    sip_response_code: Optional[int] = None
    sip_response_text: Optional[str] = None
    source_ip: Optional[str] = None
    destination_ip: Optional[str] = None
    raw_message: Optional[str] = None
    sequence_number: Optional[int] = None


class CallSchema(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    capture_file_id: Optional[int] = None
    call_id: str
    caller: Optional[str] = None
    called: Optional[str] = None
    display_name: Optional[str] = None
    source_ip: Optional[str] = None
    destination_ip: Optional[str] = None
    user_agent: Optional[str] = None
    vendor: Optional[str] = None
    vendor_category: Optional[str] = None
    source: str = "upload"  # "upload" or "live"
    sip_domain: Optional[str] = None
    branch_id: Optional[str] = None
    start_time: Optional[datetime] = None
    ring_time: Optional[datetime] = None
    answer_time: Optional[datetime] = None
    end_time: Optional[datetime] = None
    ring_duration: Optional[float] = None
    talk_duration: Optional[float] = None
    total_duration: Optional[float] = None
    status: CallStatus
    sip_result_code: Optional[int] = None
    rejection_reason: Optional[str] = None
    # Reconstructed audio (v2.2.0). The file path stays server-side; clients only
    # see whether audio exists and fetch it via GET /calls/{id}/audio.
    has_audio: bool = False
    audio_codec: Optional[str] = None
    audio_duration: Optional[float] = None
    # Estimated quality of the weakest direction. Only filled in for calls still in progress
    # (the Live Calls page), where it is worked out from the media seen so far.
    mos: Optional[float] = None
    created_at: Optional[datetime] = None

    @computed_field
    @property
    def after_hours(self) -> bool:
        return is_after_hours(self.start_time)


class CallDetailSchema(CallSchema):
    events: list[SIPEventSchema] = []


class RTPStreamSchema(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    source_ip: Optional[str] = None
    source_port: Optional[int] = None
    destination_ip: Optional[str] = None
    destination_port: Optional[int] = None
    ssrc: Optional[str] = None
    payload_type: Optional[int] = None
    codec: Optional[str] = None
    packet_count: Optional[int] = None
    expected_packets: Optional[int] = None
    packet_loss_count: Optional[int] = None
    packet_loss_pct: Optional[float] = None
    jitter_ms: Optional[float] = None
    jitter_max_ms: Optional[float] = None
    duration_seconds: Optional[float] = None
    is_one_way: bool = False

    @computed_field  # estimated listening quality, 1 (bad) to 4.5 (best); see services/quality.py
    @property
    def mos(self) -> Optional[float]:
        if not self.packet_count:
            return None
        from app.services.quality import estimate_mos
        return estimate_mos(self.packet_loss_pct, self.jitter_ms, self.codec)


class CaptureFileSchema(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    filename: str
    file_size_bytes: Optional[int] = None
    packets_parsed: Optional[int] = None
    calls_found: Optional[int] = None
    answered_count: Optional[int] = None
    missed_count: Optional[int] = None
    rejected_count: Optional[int] = None
    failed_count: Optional[int] = None
    cancelled_count: Optional[int] = None
    processing_time_seconds: Optional[float] = None
    uploaded_at: Optional[datetime] = None
    label: Optional[str] = None


class AnalyticsSchema(BaseModel):
    total_calls: int
    answered: int
    missed: int
    rejected: int
    failed: int
    cancelled: int
    success_rate: float
    avg_ring_duration: Optional[float] = None
    avg_talk_duration: Optional[float] = None
    calls_by_day: list[dict] = []
    status_distribution: list[dict] = []
    # RTP / media quality aggregates
    rtp_streams_total: int = 0
    rtp_avg_jitter_ms: Optional[float] = None
    rtp_avg_loss_pct: Optional[float] = None
    rtp_one_way_count: int = 0


class TestResultSchema(BaseModel):
    call_id: str
    expected: str
    detected: str
    result: str


class UploadResponseSchema(BaseModel):
    status: str
    file: Optional[str] = None
    capture_file_id: Optional[int] = None
    message: Optional[str] = None
    packets_parsed: Optional[int] = None
    calls_processed: Optional[int] = None
    execution_time: Optional[float] = None
    test_results: Optional[list[TestResultSchema]] = None
    summary: Optional[dict] = None


class BatchUploadResponseSchema(BaseModel):
    status: str
    files_processed: int
    files_ok: int
    files_failed: int
    total_packets_parsed: int
    total_calls_processed: int
    execution_time: float
    combined_summary: dict
    files: list[UploadResponseSchema]
