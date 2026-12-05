"""Estimate 'video motion' as a percentage using OpenCV.
A short sample of frames is grabbed with ffmpeg, converted to grayscale and
down-scaled. The motion value is the average share of pixels that change
noticeably between consecutive frames (0 = static, 100 = the whole frame
changes every frame).
"""
import logging
import subprocess
from . import config
from .ffmpeg_utils import _input_args
log = logging.getLogger("pywebtranscoder")
try:
    import cv2
    import numpy as np
except Exception:                       # pragma: no cover - optional
    cv2 = np = None
_W, _H = 320, 180
_DIFF_THRESHOLD = 18
def available():
    return cv2 is not None and np is not None
def sample_motion(source, local=False, frames=None, timeout=30):
    if not available() or not source:
        return None
    frames = frames or config.MOTION_SAMPLE_FRAMES
    cmd = [config.FFMPEG, "-nostdin", "-hide_banner", "-loglevel", "error"]
    if not local:
        cmd += _input_args(source, live=True)
    cmd += ["-i", source, "-an", "-frames:v", str(frames),
            "-vf", (f"scale={_W}:{_H}:force_original_aspect_ratio=decrease,"
                    f"pad={_W}:{_H}:(ow-iw)/2:(oh-ih)/2,format=gray"),
            "-f", "rawvideo", "-pix_fmt", "gray", "pipe:1"]
    try:
        out = subprocess.run(cmd, capture_output=True, timeout=timeout)
    except Exception as exc:
        log.debug("motion sample failed: %s", exc)
        return None
    data = out.stdout or b""
    frame_size = _W * _H
    count = len(data) // frame_size
    if count < 2:
        return None
    buf = np.frombuffer(data[:count * frame_size], dtype=np.uint8)
    buf = buf.reshape(count, _H, _W)
    moved = 0.0
    for i in range(1, count):
        diff = cv2.absdiff(buf[i], buf[i - 1])
        _, mask = cv2.threshold(diff, _DIFF_THRESHOLD, 255, cv2.THRESH_BINARY)
        moved += float(np.count_nonzero(mask)) / mask.size
    return round(moved / (count - 1) * 100.0, 2)
