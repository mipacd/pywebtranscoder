"""yt-dlp integration.
Static VODs are downloaded to a local file and then transcoded normally.
Live broadcasts (and VODs used as a live source) are piped:
    yt-dlp -o -  |  ffmpeg -i pipe:0 ...
so the caller only has to wire yt-dlp's stdout to ffmpeg's stdin.
"""
import json
import logging
import os
import re
import shlex
import subprocess
from . import config
from .live_stats import format_bitrate, format_fps
log = logging.getLogger("pywebtranscoder")
_HOST_RE = re.compile(r"^https?://([^/?#]+)", re.I)
_PCT_RE = re.compile(r"\[download\]\s+(\d{1,3}(?:\.\d+)?)%")
_YT_HOSTS = ("youtube.com", "youtu.be", "youtube-nocookie.com")
_avail = None
# --------------------------------------------------------------------- basics
def is_supported_url(url):
    """True for YouTube watch / live / short links."""
    m = _HOST_RE.match((url or "").strip())
    if not m:
        return False
    host = m.group(1).lower().split(":")[0]
    if host.startswith("www."):
        host = host[4:]
    return any(host == h or host.endswith("." + h) for h in _YT_HOSTS)
def available():
    global _avail
    if _avail is None:
        try:
            _avail = subprocess.run([config.YTDLP, "--version"],
                                    capture_output=True, timeout=30).returncode == 0
        except Exception:
            _avail = False
    return _avail
def require():
    if not available():
        raise ValueError("yt-dlp is not installed on the server")
def _base_cmd():
    cmd = [config.YTDLP, "--no-playlist", "--no-warnings", "--no-color",
           "--ignore-config", "--retries", "10", "--socket-timeout", "20"]
    if config.YTDLP_COOKIES:
        cmd += ["--cookies", config.YTDLP_COOKIES]
    if config.YTDLP_COOKIES_FROM_BROWSER:
        cmd += ["--cookies-from-browser", config.YTDLP_COOKIES_FROM_BROWSER]
    if config.YTDLP_EXTRA_ARGS:
        cmd += shlex.split(config.YTDLP_EXTRA_ARGS)
    return cmd
def safe_title(title, fallback="youtube-video"):
    title = re.sub(r"[^\w .\-]+", " ", title or "").strip()
    title = re.sub(r"\s{2,}", " ", title)
    return title[:64] or fallback
def check_alive(proc, delay=1.5):
    """Raise if yt-dlp died right away (bad format, private video, ...)."""
    try:
        rc = proc.wait(timeout=delay)
    except subprocess.TimeoutExpired:
        return
    raise RuntimeError(f"yt-dlp exited immediately with code {rc} "
                       f"\u2014 see the log for details")
# ------------------------------------------------------------------- metadata
def probe(url):
    """-> {id, title, is_live, duration, fps, media} (raises ValueError)."""
    require()
    cmd = _base_cmd() + ["-J", "--skip-download", "--", url]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True,
                             timeout=config.YTDLP_TIMEOUT)
    except subprocess.TimeoutExpired:
        raise ValueError("yt-dlp timed out while reading the URL")
    if out.returncode != 0:
        err = (out.stderr or "").strip().splitlines()
        raise ValueError("yt-dlp could not read this URL: " +
                         (err[-1] if err else "unknown error"))
    try:
        info = json.loads(out.stdout or "{}")
    except ValueError:
        raise ValueError("yt-dlp returned unreadable metadata")
    if info.get("_type") == "playlist":
        entries = [e for e in (info.get("entries") or []) if e]
        if not entries:
            raise ValueError("The URL contains no playable video")
        info = entries[0]
    live = bool(info.get("is_live")) or info.get("live_status") in ("is_live", "post_live")
    duration = info.get("duration")
    return {
        "id": info.get("id"),
        "title": info.get("title") or "",
        "is_live": live,
        "duration": float(duration) if duration else None,
        "fps": _pick(info, "fps"),
        "media": media_info(info),
    }
def _pick(info, key):
    """Value from the info dict or from the selected video format."""
    if info.get(key):
        return info[key]
    for f in (info.get("requested_formats") or []):
        if f.get(key):
            return f[key]
    return None
def media_info(info):
    """Input-side media info in the same shape as ffmpeg_utils.probe_stream_media."""
    w, h = _pick(info, "width"), _pick(info, "height")
    tbr = info.get("tbr") or sum(f.get("tbr") or 0
                                 for f in (info.get("requested_formats") or [])) or None
    vcodec = _pick(info, "vcodec")
    return {
        "codec": (vcodec or "").split(".")[0].upper() or None,
        "resolution": f"{w}x{h}" if w and h else None,
        "framerate": format_fps(_pick(info, "fps")),
        "bitrate": format_bitrate(float(tbr) * 1000) if tbr else None,
    }
def probe_media(url):
    """Convenience wrapper used for the stream media-info panel."""
    try:
        return probe(url)["media"]
    except Exception:
        return {}
# -------------------------------------------------------------------- piping
def spawn_pipe(url, live, stderr=None):
    """Start yt-dlp writing the (merged) stream to stdout -> Popen."""
    require()
    fmt = config.YTDLP_LIVE_FORMAT if live else config.YTDLP_FORMAT
    cmd = _base_cmd() + ["--no-progress", "-f", fmt]
    if live:
        # YouTube live is HLS: fMP4 fragments are not usable on a pipe,
        # MPEG-TS is, and it keeps ffmpeg's demuxer happy.
        cmd += ["--hls-use-mpegts", "--no-live-from-start"]
    cmd += ["-o", "-", "--", url]
    log.info("yt-dlp pipe: %s", " ".join(cmd))
    return subprocess.Popen(cmd, stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE,
                            stderr=stderr or subprocess.DEVNULL,
                            bufsize=0)
# ------------------------------------------------------------------ download
def download(url, out_template, progress_cb=None, stderr=None):
    """Download a VOD to `out_template` (a yt-dlp -o template) -> file path."""
    require()
    cmd = _base_cmd() + ["--newline", "-f", config.YTDLP_FORMAT,
                         "--merge-output-format", "mkv", "--no-part",
                         "-o", out_template, "--print", "after_move:filepath",
                         "--", url]
    log.info("yt-dlp download: %s", " ".join(cmd))
    proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=stderr or subprocess.DEVNULL, text=True, bufsize=1)
    path = None
    try:
        for line in proc.stdout:
            line = line.rstrip()
            m = _PCT_RE.search(line)
            if m:
                if progress_cb:
                    progress_cb(float(m.group(1)))
                continue
            if line and not line.startswith("["):
                path = line.strip()
    finally:
        proc.stdout.close()
        rc = proc.wait()
    if rc != 0:
        raise RuntimeError(f"yt-dlp exited with code {rc}")
    if path and os.path.isfile(path):
        return path
    raise RuntimeError("yt-dlp did not produce an output file")
