"""Rolling live measurements for running ffmpeg live streams.
The live ffmpeg process feeds two side channels into this module:
  * input  -> an extra "-c:v copy -f framecrc pipe:1" output: one line per
              *input* video packet (stream, dts, pts, duration, size, crc)
              plus a header with time base, codec and dimensions.
  * output -> "-vstats_file": one line per *encoded* video frame
              (f_size = encoded bytes, time = media time in seconds).
Bitrates are computed over a sliding window of media time, so they follow the
real stream and update continuously.
"""
import re
import threading
import time
from collections import deque
NOPTS = -(1 << 63)
STALE_AFTER = 15.0
STANDARD_FPS = (23.976, 24.0, 25.0, 29.97, 30.0, 48.0, 50.0, 59.94, 60.0,
                100.0, 119.88, 120.0)
_HEADER_RE = re.compile(r"^#(\w+)\s+(\d+):\s*(.*?)\s*$")
_VSTATS_RE = re.compile(r"\bf_size=\s*(\d+)\b.*?\btime=\s*(-?\d+(?:\.\d+)?)")
def format_bitrate(bps):
    if bps is None or bps <= 0:
        return None
    if bps >= 1_000_000:
        return f"{bps / 1_000_000:.2f} Mbps"
    if bps >= 1000:
        return f"{bps / 1000:.0f} kbps"
    return f"{bps:.0f} bps"
def format_fps(fps):
    if not fps or fps <= 0:
        return None
    nearest = min(STANDARD_FPS, key=lambda s: abs(s - fps))
    if abs(nearest - fps) / nearest < 0.005:
        fps = nearest
    return f"{fps:.3f}".rstrip("0").rstrip(".") + " fps"
class RateWindow:
    """Sliding window over (media_time_seconds, size_bytes) samples."""
    def __init__(self, window):
        self.window = float(window)
        self.samples = deque()
        self.total = 0
        self.t_max = None
        self.last_wall = None
    def reset(self):
        self.samples.clear()
        self.total = 0
        self.t_max = None
    def add(self, t, size):
        # large jumps = timestamp discontinuity (reconnect, wrap) -> start over
        if self.t_max is not None and not (self.t_max - 2.0 <= t <= self.t_max + 10.0):
            self.reset()
        self.samples.append((t, size))
        self.total += size
        if self.t_max is None or t > self.t_max:
            self.t_max = t
        cutoff = self.t_max - self.window
        while self.samples and self.samples[0][0] < cutoff:
            self.total -= self.samples.popleft()[1]
        self.last_wall = time.monotonic()
    def rate(self):
        """-> (bits_per_second, frames_per_second) or (None, None)."""
        n = len(self.samples)
        if n < 2:
            return None, None
        t_min = min(t for t, _ in self.samples)
        span = self.t_max - t_min
        if span < 0.5:
            return None, None
        covered = span * n / (n - 1)          # n packets cover n frame durations
        return self.total * 8.0 / covered, (n - 1) / span
    def idle(self, now):
        return None if self.last_wall is None else now - self.last_wall
class LiveStats:
    def __init__(self, window=10.0, output_measured=True):
        self.lock = threading.Lock()
        self.input = RateWindow(window)          # input video
        self.input_audio = RateWindow(window)    # input audio
        self.output = RateWindow(window)         # encoded output video
        self.output_measured = output_measured
        self._tb = {}
        self._kind = {}
        self._codec = {}
        self._size = {}
    def feed_input(self, line):
        line = line.strip()
        if not line:
            return
        if line.startswith("#"):
            m = _HEADER_RE.match(line)
            if not m:
                return
            key, idx, val = m.group(1), int(m.group(2)), m.group(3)
            with self.lock:
                if key == "tb":
                    try:
                        num, den = val.split("/")
                        if int(den):
                            self._tb[idx] = int(num) / int(den)
                    except ValueError:
                        pass
                elif key == "media_type":
                    self._kind[idx] = val.strip().lower()
                elif key == "codec_id":
                    self._codec[idx] = val.upper()
                elif key == "dimensions":
                    try:
                        w, h = (int(x) for x in val.lower().split("x"))
                        if w > 0 and h > 0:
                            self._size[idx] = (w, h)
                    except ValueError:
                        pass
            return
        parts = line.split(",")
        if len(parts) < 5:
            return
        try:
            idx = int(parts[0])
            dts, pts, size = int(parts[1]), int(parts[2]), int(parts[4])
        except ValueError:
            return
        ts = dts if dts != NOPTS else pts
        with self.lock:
            tb = self._tb.get(idx)
            if ts == NOPTS or not tb:
                return
            window = self.input_audio if self._kind.get(idx) == "audio" else self.input
            window.add(ts * tb, size)
    def feed_vstats(self, line):
        m = _VSTATS_RE.search(line)
        if not m:
            return
        with self.lock:
            self.output.add(float(m.group(2)), int(m.group(1)))
    def snapshot(self):
        now = time.monotonic()
        with self.lock:
            in_bps, in_fps = self.input.rate()
            ina_bps, _ = self.input_audio.rate()
            out_bps, out_fps = self.output.rate()
            in_idle, out_idle = self.input.idle(now), self.output.idle(now)
            video_idx = next((i for i, k in self._kind.items() if k == "video"), None)
            audio_idx = next((i for i, k in self._kind.items() if k == "audio"), None)
            codec = self._codec.get(video_idx) if video_idx is not None else None
            audio_codec = self._codec.get(audio_idx) if audio_idx is not None else None
            size = self._size.get(video_idx) if video_idx is not None else None
        in_stalled = in_idle is not None and in_idle > STALE_AFTER
        out_stalled = out_idle is not None and out_idle > STALE_AFTER
        def stalled_text(idle):
            return f"stalled (no data for {idle:.0f} s)"
        return {
            "input": {
                "codec": codec,
                "audio_codec": audio_codec,
                "resolution": f"{size[0]}x{size[1]}" if size else None,
                "bitrate": stalled_text(in_idle) if in_stalled else format_bitrate(in_bps),
                "bitrate_bps": None if in_stalled else in_bps,
                "audio_bitrate": format_bitrate(ina_bps),
                "audio_bitrate_bps": ina_bps,
                "framerate": format_fps(in_fps),
                "fps": in_fps,
            },
            "output": {
                "measured": self.output_measured,
                "bitrate": (stalled_text(out_idle) if out_stalled else format_bitrate(out_bps))
                if self.output_measured else None,
                "bitrate_bps": (None if out_stalled else out_bps) if self.output_measured else None,
                "framerate": format_fps(out_fps),
                "fps": out_fps,
                "stalled": out_stalled,
            },
        }