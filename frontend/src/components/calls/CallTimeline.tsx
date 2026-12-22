import { formatDuration } from "../../utils/format";
import type { RTPStream } from "../../types";

interface Props {
  ring: number | null;
  talk: number | null;
  total: number | null;
  streams: RTPStream[];
}

/** One bar for the whole call: time spent ringing, then talking, with the worst audio score. */
export default function CallTimeline({ ring, talk, total, streams }: Props) {
  const r = ring && ring > 0 ? ring : 0;
  const t = talk && talk > 0 ? talk : 0;
  const whole = total && total > 0 ? total : r + t;
  if (whole <= 0) return null;
  const other = Math.max(0, whole - r - t);
  const pct = (v: number) => `${Math.max((v / whole) * 100, v > 0 ? 2 : 0)}%`;

  const scores = streams.map((s) => s.mos).filter((m): m is number => typeof m === "number");
  const worst = scores.length ? Math.min(...scores) : null;
  const verdict = worst === null ? null : worst >= 3.6 ? "Good" : worst >= 3.1 ? "Fair" : "Poor";

  return (
    <section className="timeline" aria-label="Call timeline">
      <div className="timeline-bar" role="img"
           aria-label={`Ringing ${formatDuration(r)}, talking ${formatDuration(t)}, total ${formatDuration(whole)}`}>
        {r > 0 && <span className="seg ring" style={{ width: pct(r) }} />}
        {t > 0 && <span className="seg talk" style={{ width: pct(t) }} />}
        {other > 0 && <span className="seg other" style={{ width: pct(other) }} />}
      </div>
      <div className="timeline-legend">
        {r > 0 && <span><i className="ring" />Ringing {formatDuration(r)}</span>}
        {t > 0 && <span><i className="talk" />Talking {formatDuration(t)}</span>}
        {other > 0 && <span><i className="other" />Other {formatDuration(other)}</span>}
        {verdict && worst !== null && (
          <span className={`timeline-quality ${verdict.toLowerCase()}`}>
            Audio quality: {verdict} (score {worst.toFixed(1)})
          </span>
        )}
      </div>
    </section>
  );
}
