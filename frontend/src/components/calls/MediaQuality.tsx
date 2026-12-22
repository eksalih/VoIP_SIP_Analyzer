import type { RTPStream } from "../../types";

interface Props {
  streams: RTPStream[];
}

// Same lines the alerts use (3.6 warning, 3.1 critical), so the badge and the alerts agree.
function qualityLabel(mos: number | null): { label: string; color: string } {
  if (mos === null) return { label: "Unknown", color: "var(--text-muted)" };
  if (mos < 3.1) return { label: "Poor", color: "var(--red)" };
  if (mos < 3.6) return { label: "Fair", color: "var(--orange)" };
  return { label: "Good", color: "var(--green)" };
}

function fmt(v: number | null, decimals = 2, unit = ""): string {
  if (v === null || v === undefined) return "—";
  return `${v.toFixed(decimals)}${unit}`;
}

export default function MediaQuality({ streams }: Props) {
  if (streams.length === 0) {
    return (
      <div className="media-empty">
        <span className="media-empty-icon">📵</span>
        <p className="media-empty-title">No RTP media data available</p>
        <p className="media-empty-sub">
          Media quality metrics are only captured for ANSWERED calls
          where the PCAP file includes RTP traffic alongside SIP signaling.
        </p>
      </div>
    );
  }

  const hasOneWay = streams.some((s) => s.is_one_way);

  return (
    <div className="media-quality">
      {hasOneWay && (
        <div className="media-alert">
          <span className="media-alert-icon">⚠️</span>
          <div>
            <strong>One-way audio detected</strong>
            <p>RTP packets are flowing in only one direction — the remote party may not be able to hear the caller.</p>
          </div>
        </div>
      )}

      <div className="stream-grid">
        {streams.map((stream, i) => {
          const q = qualityLabel(stream.mos);
          const direction = stream.source_ip
            ? `${stream.source_ip}:${stream.source_port} → ${stream.destination_ip}:${stream.destination_port}`
            : `Stream ${i + 1}`;

          return (
            <div key={stream.id} className={`stream-card ${stream.is_one_way ? "stream-one-way" : ""}`}>
              {/* Header */}
              <div className="stream-card-header">
                <div className="stream-direction-wrap">
                  <span className="stream-label">Direction</span>
                  <span className="stream-direction">{direction}</span>
                </div>
                <div style={{ display: "flex", alignItems: "center", gap: 8, flexShrink: 0 }}>
                  {stream.is_one_way && (
                    <span className="one-way-badge">ONE-WAY</span>
                  )}
                  <span
                    className="quality-badge"
                    style={{
                      color: q.color,
                      borderColor: `${q.color}55`,
                      background: `${q.color}18`,
                    }}
                  >
                    ● {q.label}
                  </span>
                </div>
              </div>

              {/* Metrics grid */}
              <div className="stream-metrics">
                <div className="metric-item">
                  <span className="metric-label" title="Estimated from packet loss and jitter, 1 to 4.5">Quality score (MOS)</span>
                  <span className="metric-value">{stream.mos !== null ? stream.mos.toFixed(1) : "—"}</span>
                </div>
                <div className="metric-item">
                  <span className="metric-label">Codec</span>
                  <span className="metric-value mono">{stream.codec ?? `PT${stream.payload_type}`}</span>
                </div>
                <div className="metric-item">
                  <span className="metric-label">Packets</span>
                  <span className="metric-value">{stream.packet_count ?? "—"}</span>
                </div>
                <div className="metric-item">
                  <span className="metric-label">Packet Loss</span>
                  <span
                    className="metric-value"
                    style={{ color: (stream.packet_loss_pct ?? 0) > 1 ? "var(--red)" : "inherit" }}
                  >
                    {fmt(stream.packet_loss_pct, 1, "%")}
                    {!!stream.packet_loss_count && (
                      <span className="metric-sub"> ({stream.packet_loss_count} lost)</span>
                    )}
                  </span>
                </div>
                <div className="metric-item">
                  <span className="metric-label">Jitter (avg)</span>
                  <span
                    className="metric-value"
                    style={{ color: (stream.jitter_ms ?? 0) > 20 ? "var(--orange)" : "inherit" }}
                  >
                    {fmt(stream.jitter_ms, 2, " ms")}
                  </span>
                </div>
                <div className="metric-item">
                  <span className="metric-label">Jitter (max)</span>
                  <span className="metric-value">{fmt(stream.jitter_max_ms, 2, " ms")}</span>
                </div>
                <div className="metric-item">
                  <span className="metric-label">Duration</span>
                  <span className="metric-value">{fmt(stream.duration_seconds, 1, " s")}</span>
                </div>
                <div className="metric-item">
                  <span className="metric-label">SSRC</span>
                  <span className="metric-value mono">{stream.ssrc ?? "—"}</span>
                </div>
              </div>
            </div>
          );
        })}
      </div>

      {/* Quality legend */}
      <div className="quality-legend">
        <span className="legend-item" style={{ color: "var(--green)" }}>● Good — score 3.6 or higher</span>
        <span className="legend-item" style={{ color: "var(--orange)" }}>● Fair — score 3.1 to 3.6</span>
        <span className="legend-item" style={{ color: "var(--red)" }}>● Poor — score below 3.1</span>
      </div>
    </div>
  );
}
