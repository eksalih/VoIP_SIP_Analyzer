"""
Estimated call quality (MOS) from RTP loss and jitter.

This is a passive estimate, not a measured score: a mirror port sees packets, not what
the listener heard. It uses the ITU-T G.107 E-model with simplified inputs:
  - delay is approximated from jitter (we cannot see one-way network delay),
  - packet loss uses the codec's equipment impairment (Ie) and loss robustness (Bpl).
Treat it as a consistent yardstick for comparing calls and spotting bad ones, not a lab figure.
"""
import math
from typing import Iterable, Optional

# codec -> (Ie, Bpl): equipment impairment and packet-loss robustness (G.113)
_CODECS = {
    "PCMU": (0.0, 4.3), "PCMA": (0.0, 4.3),
    "G729": (11.0, 19.0), "G722": (13.0, 4.3),
}
_DEFAULT = (0.0, 4.3)


def _codec_params(codec: Optional[str]) -> tuple[float, float]:
    name = (codec or "").split("/")[0].upper().replace(".", "")
    return _CODECS.get(name, _DEFAULT)


def estimate_mos(loss_pct: Optional[float], jitter_ms: Optional[float], codec: Optional[str] = None) -> float:
    loss = max(0.0, loss_pct or 0.0)
    jitter = max(0.0, jitter_ms or 0.0)
    ie, bpl = _codec_params(codec)

    d = 2 * jitter + 10                                   # effective one-way delay in ms
    delay_impairment = 0.024 * d + (0.11 * (d - 177.3) if d > 177.3 else 0.0)
    loss_impairment = ie + (95 - ie) * loss / (loss + bpl)
    r = max(0.0, min(100.0, 93.2 - delay_impairment - loss_impairment))

    if r <= 0:
        return 1.0
    mos = 1 + 0.035 * r + r * (r - 60) * (100 - r) * 7e-6
    return round(max(1.0, min(4.5, mos)), 2)


def call_mos(streams: Iterable) -> Optional[float]:
    """Worst MOS across a call's RTP directions (the weakest direction is what people notice)."""
    scores = [
        estimate_mos(s.packet_loss_pct, s.jitter_ms, s.codec)
        for s in streams if (s.packet_count or 0) > 0
    ]
    return min(scores) if scores else None
