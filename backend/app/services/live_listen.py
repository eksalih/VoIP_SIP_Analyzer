"""
Live listening: follow a call's RTP spool file as the capture service writes it and turn it into
stereo PCM (caller on the left, callee on the right) for the browser to play.

Only G.711 (PCMU / PCMA) is supported, like call recordings. The spool is read, never changed.
"""
import array
import os
import sys
from collections import deque
from typing import Optional

from app.capture.rtp_spool import RECORD_HEADER
from app.core.audio_reconstructor import SUPPORTED_PTS, decode_g711

RATE = 8000
BACKLOG_RECORDS = 50          # about half a second of audio the listener hears first
MAX_GAP_SAMPLES = RATE * 2    # a longer hole in the RTP timeline is treated as a new talk spurt
SYNC_SLACK = RATE // 5        # one side may run this far ahead of the other before the shorter one is padded
SYNC_HOLD = RATE // 10


class UnsupportedCodec(Exception):
    pass


class _Side:
    def __init__(self):
        self.pcm = array.array("h")
        self.next_ts: Optional[int] = None

    def add(self, rtp_ts: int, samples: list[int]):
        if self.next_ts is not None:
            gap = (rtp_ts - self.next_ts) % (2 ** 32)
            if 0 < gap <= MAX_GAP_SAMPLES:
                self.pcm.extend(array.array("h", bytes(2 * gap)))          # silence the sender left out
            elif gap > 2 ** 31:
                return                                                       # a late or repeated packet
        self.pcm.extend(samples)
        self.next_ts = (rtp_ts + len(samples)) % (2 ** 32)

    def take(self, n: int) -> array.array:
        out, self.pcm = self.pcm[:n], self.pcm[n:]
        if len(out) < n:
            out.extend(array.array("h", bytes(2 * (n - len(out)))))
        return out


class SpoolListener:
    """Reads new records from a spool file and returns interleaved stereo int16 little-endian bytes."""

    def __init__(self, path: str):
        self.path = path
        self._pos = 0
        self._buf = b""
        self._sides = (_Side(), _Side())
        self.codec: Optional[str] = None
        self._started = False

    # ── positioning ───────────────────────────────────────────────────────
    def start_near_end(self) -> None:
        """Walk the existing records (header by header, no payload reads) and begin a little before the end."""
        starts: deque[int] = deque(maxlen=BACKLOG_RECORDS)
        pos = 0
        size = os.path.getsize(self.path)
        with open(self.path, "rb") as f:
            while pos + RECORD_HEADER.size <= size:
                f.seek(pos)
                head = f.read(RECORD_HEADER.size)
                length = RECORD_HEADER.unpack(head)[6]
                end = pos + RECORD_HEADER.size + length
                if end > size:
                    break                                   # last record is still being written
                starts.append(pos)
                pos = end
        self._pos = starts[0] if starts else pos
        self._started = True

    # ── reading ───────────────────────────────────────────────────────────
    def read(self) -> bytes:
        """Audio for whatever has been written since the last call (may be empty)."""
        if not self._started:
            self.start_near_end()
        try:
            with open(self.path, "rb") as f:
                f.seek(self._pos)
                data = f.read(1 << 20)
        except FileNotFoundError:
            raise
        self._pos += len(data)
        self._buf += data

        view, off = self._buf, 0
        hs = RECORD_HEADER.size
        while len(view) - off >= hs:
            _, direction, pt, _seq, rtp_ts, _ssrc, length = RECORD_HEADER.unpack_from(view, off)
            if len(view) - off < hs + length:
                break
            payload = view[off + hs: off + hs + length]
            off += hs + length
            if pt not in SUPPORTED_PTS:
                raise UnsupportedCodec()
            self.codec = SUPPORTED_PTS[pt]
            self._sides[direction & 1].add(rtp_ts, decode_g711(payload, pt))
        self._buf = view[off:]
        return self._mix()

    def _mix(self) -> bytes:
        left, right = self._sides
        a, b = len(left.pcm), len(right.pcm)
        n = min(a, b)
        if max(a, b) - n > SYNC_SLACK:                     # one side has gone quiet: do not hold the other back
            n = max(a, b) - SYNC_HOLD
        if n <= 0:
            return b""
        l, r = left.take(n), right.take(n)
        out = array.array("h", bytes(4 * n))
        out[0::2], out[1::2] = l, r
        if sys.byteorder == "big":
            out.byteswap()
        return out.tobytes()
