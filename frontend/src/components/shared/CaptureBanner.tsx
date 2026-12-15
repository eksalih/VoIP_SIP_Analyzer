import type { CaptureStatus } from "../../types";

export default function CaptureBanner({ s }: { s: CaptureStatus }) {
  if (s.state === "running") {
    return (
      <div className="live-banner ok">
        ● Capturing on <strong>{s.interface}</strong> · {s.packets?.toLocaleString()} packets
        {s.dropped ? <span className="live-warn"> · {s.dropped.toLocaleString()} dropped</span> : null}
        {s.errors ? <span className="live-warn"> · {s.errors} errors</span> : null}
        {s.recording_enabled === false && " · recording off"}
      </div>
    );
  }
  if (s.error) return <div className="live-banner bad">⚠ Capture cannot start: {s.error}</div>;
  const text: Record<string, string> = {
    stale: "The capture service has stopped reporting. Check that the capture container is running.",
    stopped: "The capture service is stopped.",
    not_configured: "Live capture is not set up. Start it with: docker compose --profile capture up -d",
  };
  return <div className="live-banner bad">⚠ {text[s.state] ?? "Capture status unknown."}</div>;
}
