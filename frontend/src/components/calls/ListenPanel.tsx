import { useEffect, useRef, useState } from "react";
import { getToken } from "../../utils/auth";
import { Ext } from "../../utils/extensions";
import { wsUrl } from "../../utils/api";
import { formatDuration } from "../../utils/format";
import type { Call } from "../../types";

type Phase = "connecting" | "listening" | "ended" | "error";

/** Plays one live call: caller in the left ear, callee in the right. Closing it ends the session on the server. */
export default function ListenPanel({ call, onClose }: { call: Call; onClose: () => void }) {
  const [phase, setPhase] = useState<Phase>("connecting");
  const [message, setMessage] = useState("");
  const [seconds, setSeconds] = useState(0);
  const [volume, setVolume] = useState(1);
  const gain = useRef<GainNode | null>(null);

  useEffect(() => {
    // Opened by a click, so the browser lets this context play sound
    const ctx = new AudioContext();
    const g = ctx.createGain();
    g.connect(ctx.destination);
    gain.current = g;
    let next = 0;
    let rate = 8000;
    const ws = new WebSocket(wsUrl(`/listen/${call.id}`));
    ws.binaryType = "arraybuffer";
    let finished = false;
    const finish = (p: Phase, m: string) => { if (!finished) { finished = true; setPhase(p); setMessage(m); } };

    ws.onopen = () => ws.send(JSON.stringify({ token: getToken() }));
    ws.onmessage = (ev) => {
      if (typeof ev.data === "string") {
        const m = JSON.parse(ev.data);
        if (m.type === "ready") { rate = m.rate; setPhase("listening"); ctx.resume(); }
        else if (m.type === "ended") finish("ended", m.message || "The call has ended.");
        else if (m.type === "error") finish("error", m.message || "Listening failed.");
        return;
      }
      const pcm = new Int16Array(ev.data as ArrayBuffer);
      const frames = pcm.length / 2;
      if (!frames) return;
      const buf = ctx.createBuffer(2, frames, rate);
      const l = buf.getChannelData(0), r = buf.getChannelData(1);
      for (let i = 0; i < frames; i++) { l[i] = pcm[2 * i] / 32768; r[i] = pcm[2 * i + 1] / 32768; }
      const src = ctx.createBufferSource();
      src.buffer = buf;
      src.connect(g);
      const now = ctx.currentTime;
      if (next < now + 0.05 || next > now + 1.5) next = now + 0.3;      // start, underrun, or too far behind: re-centre
      src.start(next);
      next += buf.duration;
    };
    ws.onerror = () => finish("error", "The connection to the server failed. Try again.");
    ws.onclose = () => finish("ended", "Listening stopped.");

    const clock = setInterval(() => setSeconds((s) => s + 1), 1000);
    return () => { clearInterval(clock); finished = true; ws.close(); ctx.close(); };
  }, [call.id]);

  useEffect(() => { if (gain.current) gain.current.gain.value = volume; }, [volume]);

  const live = phase === "listening" || phase === "connecting";
  return (
    <section className="ov-panel listen-panel" aria-label="Listening to a live call">
      <div className="listen-main">
        <div>
          <div className="alert-title">
            {live ? "Listening" : "Stopped"}: <Ext value={call.caller} /> → <Ext value={call.called} />
          </div>
          <div className="alert-meta" role="status">
            {phase === "connecting" ? "Connecting…" : phase === "listening" ? `Caller on the left, callee on the right · ${formatDuration(seconds)}` : message}
          </div>
          <div className="alert-meta">This session is recorded in the audit log.</div>
        </div>
        <div className="listen-controls">
          <label className="listen-volume">
            <span>Volume</span>
            <input type="range" min={0} max={2} step={0.1} value={volume} onChange={(e) => setVolume(Number(e.target.value))} />
          </label>
          <button className="action-btn" onClick={onClose}>{live ? "Stop listening" : "Close"}</button>
        </div>
      </div>
    </section>
  );
}
