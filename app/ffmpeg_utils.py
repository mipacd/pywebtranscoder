import json
import os
import re
import subprocess
from datetime import datetime
from . import config
from . import ytdlp
from .live_stats import RateWindow, format_bitrate, format_fps
ENCODERS = {
    "h264": {"software": "libx264", "nvenc": "h264_nvenc", "qsv": "h264_qsv",
             "vaapi": "h264_vaapi", "videotoolbox": "h264_videotoolbox"},
    "hevc": {"software": "libx265", "nvenc": "hevc_nvenc", "qsv": "hevc_qsv",
             "vaapi": "hevc_vaapi", "videotoolbox": "hevc_videotoolbox"},
    "av1": {"software": "libsvtav1", "nvenc": "av1_nvenc", "qsv": "av1_qsv",
            "vaapi": "av1_vaapi"},
    "vp8": {"software": "libvpx", "vaapi": "vp8_vaapi"},
    "vp9": {"software": "libvpx-vp9", "qsv": "vp9_qsv", "vaapi": "vp9_vaapi"},
}
ALL_ENCODER_NAMES = {e for table in ENCODERS.values() for e in table.values()}
VPX_ENCODERS = ("libvpx", "libvpx-vp9")
CODECS = [
    {"id": "auto", "name": "Automatic (H.264, or none for audio-only input)"},
    {"id": "h264", "name": "H.264 / AVC"},
    {"id": "hevc", "name": "H.265 / HEVC"},
    {"id": "av1", "name": "AV1"},
    {"id": "vp9", "name": "VP9"},
    {"id": "vp8", "name": "VP8"},
    {"id": "copy", "name": "Copy (passthrough, no re-encode)"},
    {"id": "none", "name": "None (audio only)"},
]
AUDIO_CODECS = [
    {"id": "aac", "name": "AAC"},
    {"id": "opus", "name": "Opus"},
    {"id": "mp3", "name": "MP3"},
    {"id": "copy", "name": "Copy (passthrough)"},
    {"id": "none", "name": "None (no audio)"},
]
AUDIO_CHANNELS = [
    {"id": "mono",    "name": "Mono",       "layout": "mono",      "count": 1},
    {"id": "stereo",  "name": "Stereo",     "layout": "stereo",    "count": 2},
    {"id": "2.1",     "name": "2.1",        "layout": "2.1",       "count": 3},
    {"id": "5.1",     "name": "5.1",        "layout": "5.1",       "count": 6},
    {"id": "5.1side", "name": "5.1 (side)", "layout": "5.1(side)", "count": 6},
    {"id": "7.1",     "name": "7.1",        "layout": "7.1",       "count": 8},
]
AUDIO_CODEC_IDS = tuple(a["id"] for a in AUDIO_CODECS)
_AUDIO_ENCODERS = {"aac": "aac", "opus": "libopus", "mp3": "libmp3lame"}
AUDIO_CHANNEL_MAP = {c["id"]: c for c in AUDIO_CHANNELS}
AUDIO_CHANNEL_IDS = tuple(c["id"] for c in AUDIO_CHANNELS)
_SURROUND_IN = ("stereo", "2.1", "3.0", "3.0(back)", "4.0", "4.1",
                "5.0", "5.0(side)", "5.1", "5.1(side)")
_COUNT_LAYOUT = {2: "stereo", 3: "2.1", 4: "4.0", 5: "5.0", 6: "5.1"}
ACCELERATIONS = [
    {"id": "software", "name": "Software (CPU)"},
    {"id": "nvenc", "name": "NVIDIA NVENC"},
    {"id": "qsv", "name": "Intel Quick Sync (QSV)"},
    {"id": "vaapi", "name": "VAAPI (Intel / AMD)"},
    {"id": "videotoolbox", "name": "Apple VideoToolbox"},
]
RESOLUTIONS = {
    "original": {"label": "Original (no scaling)", "size": None},
    "2160p": {"label": "2160p - 3840x2160 (4K UHD)", "size": (3840, 2160)},
    "1440p": {"label": "1440p - 2560x1440 (QHD)", "size": (2560, 1440)},
    "1080p": {"label": "1080p - 1920x1080 (FHD)", "size": (1920, 1080)},
    "720p": {"label": "720p - 1280x720 (HD)", "size": (1280, 720)},
    "480p": {"label": "480p - 854x480", "size": (854, 480)},
    "360p": {"label": "360p - 640x360", "size": (640, 360)},
}
CONTAINERS = {"mp4": "MP4", "mkv": "Matroska (MKV)", "webm": "WebM", "ts": "MPEG-TS"}
IMAGE_FORMATS = {
    "png":  {"label": "PNG (lossless)", "ext": "png",
             "args": ["-c:v", "png"]},
    "jpg":  {"label": "JPEG", "ext": "jpg",
             "args": ["-c:v", "mjpeg", "-q:v", "2"]},
    "webp": {"label": "WebP", "ext": "webp",
             "args": ["-c:v", "libwebp", "-quality", "90"]},
    "bmp":  {"label": "BMP", "ext": "bmp",
             "args": ["-c:v", "bmp"]},
    "tiff": {"label": "TIFF", "ext": "tiff",
             "args": ["-c:v", "tiff"]},
}
SR_SCALES = (2, 3, 4)
DATETIME_FORMATS = {
    "time_hms":     {"label": "HH:MM:SS",             "strftime": "%H:%M:%S"},
    "time_hm":      {"label": "HH:MM",                "strftime": "%H:%M"},
    "time_12h":     {"label": "hh:MM:SS AM/PM",       "strftime": "%I:%M:%S %p"},
    "date_iso":     {"label": "YYYY-MM-DD",           "strftime": "%Y-%m-%d"},
    "date_dmy":     {"label": "DD/MM/YYYY",           "strftime": "%d/%m/%Y"},
    "date_mdy":     {"label": "MM/DD/YYYY",           "strftime": "%m/%d/%Y"},
    "date_long":    {"label": "Day, Mon DD YYYY",     "strftime": "%a, %b %d %Y"},
    "datetime_iso": {"label": "YYYY-MM-DD HH:MM:SS",  "strftime": "%Y-%m-%d %H:%M:%S"},
}
_filters_cache = None

LIVE_FORMATS = {
    "hls": {"label": "HLS (served by this app)", "needs_url": False},
    "dash": {"label": "MPEG-DASH (served by this app)", "needs_url": False},
    "rtmp": {"label": "RTMP push", "needs_url": True, "hint": "rtmp://host/app/streamkey"},
    "rtsp": {"label": "RTSP push", "needs_url": True, "hint": "rtsp://host:8554/path"},
    "mpegts_udp": {"label": "MPEG-TS over UDP", "needs_url": True, "hint": "udp://host:1234"},
}
CONTAINER_AUDIO = {
    "mp4": ("aac", "mp3", "copy", "none"),
    "mkv": ("aac", "opus", "mp3", "copy", "none"),
    "webm": ("opus", "copy", "none"),
    "ts": ("aac", "mp3", "copy", "none"),
}
LIVE_FORMAT_AUDIO = {
    "hls": ("aac", "copy", "none"),
    "dash": ("aac", "opus", "copy", "none"),
    "rtmp": ("aac", "mp3", "copy", "none"),
    "rtsp": ("aac", "opus", "copy", "none"),
    "mpegts_udp": ("aac", "mp3", "copy", "none"),
}
# Which containers / live formats can carry which video codec.
# (first entry = preferred default in the UI)
CODEC_CONTAINERS = {
    "h264": ("mp4", "mkv", "ts"),
    "hevc": ("mp4", "mkv", "ts"),
    "av1": ("mp4", "mkv", "webm", "ts"),
    "vp9": ("webm", "mp4", "mkv"),
    "vp8": ("webm", "mkv"),
    "copy": tuple(CONTAINERS),
    "none": tuple(CONTAINERS),
    "auto": ("mp4", "mkv", "ts"),
}
CODEC_LIVE_FORMATS = {
    "h264": tuple(LIVE_FORMATS),
    "hevc": tuple(LIVE_FORMATS),
    "av1": tuple(LIVE_FORMATS),
    "vp9": ("hls", "dash", "rtsp"),
    "vp8": ("dash", "rtsp"),
    "copy": tuple(LIVE_FORMATS),
    "none": tuple(LIVE_FORMATS),
    "auto": tuple(LIVE_FORMATS),
}
HLS_FMP4_CODECS = ("vp9", "av1")         # cannot be carried in MPEG-TS segments
DASH_WEBM_CODECS = ("vp8", "vp9")
PRESETS = ["ultrafast", "superfast", "veryfast", "faster", "fast", "medium", "slow"]
# preset -> (libvpx cpu-used for static "good" deadline, for live "realtime" deadline)
_VPX_CPU_USED = {
    "ultrafast": (5, 8), "superfast": (5, 8), "veryfast": (4, 7), "faster": (4, 7),
    "fast": (3, 6), "medium": (2, 6), "slow": (1, 5),
}
FRAMERATE_PRESETS = ["24", "25", "30", "50", "60", "23.976", "29.97", "59.94"]
LIVE_SCHEMES = ("rtmp://", "rtmps://", "rtsp://", "rtp://", "udp://", "srt://",
                "http://", "https://", "mms://", "mmsh://", "tcp://")
STATIC_SCHEMES = ("http://", "https://")
_BLOCKED = ("file:", "concat:", "subfile:", "pipe:", "unix:", "fd:")
_BITRATE_RE = re.compile(r"(\d+(?:\.\d+)?)([kKmM]?)")
_enc_cache = None
_accel_cache = None
_enc_probe_cache = {}
# --------------------------------------------------------------------- encoders

def _has_filter(name):
    global _filters_cache
    if not _filters_cache:
        try:
            _filters_cache = subprocess.run(
                [config.FFMPEG, "-hide_banner", "-filters"],
                capture_output=True, text=True, timeout=20).stdout or ""
        except Exception:
            _filters_cache = ""
    return bool(re.search(rf"^\s*\S+\s+{re.escape(name)}\s", _filters_cache, re.M))

def sr_status():
    """-> (available, reason)."""
    if not _has_filter("sr"):
        return False, "this ffmpeg build has no 'sr' filter"
    if not os.path.isfile(config.SR_MODEL):
        return False, f"model file not found at {config.SR_MODEL}"
    return True, None

def drawtext_status():
    """-> (available, reason) for text / date-time overlays."""
    if not _has_filter("drawtext"):
        return False, "this ffmpeg build has no 'drawtext' filter (needs --enable-libfreetype)"
    if not os.path.isfile(config.OVERLAY_FONT):
        return False, f"font file not found at {config.OVERLAY_FONT}"
    return True, None


def resolve_encoder(codec, accel):
    table = ENCODERS.get(codec)
    if table is None:
        raise ValueError(f"Unknown codec: {codec}")
    encoder = table.get(accel)
    if not encoder:
        raise ValueError(f"{codec.upper()} is not supported with the selected encoder ({accel})")
    return encoder
def available_encoders():
    global _enc_cache
    if _enc_cache is not None:
        return _enc_cache
    found = set()
    try:
        out = subprocess.run([config.FFMPEG, "-hide_banner", "-encoders"],
                             capture_output=True, text=True, timeout=20).stdout
        for name in ALL_ENCODER_NAMES:
            # (?=\s|$) instead of \b so "libvpx" does not match "libvpx-vp9"
            if re.search(rf"^\s*\S{{6}}\s+{re.escape(name)}(?=\s|$)", out, re.M):
                found.add(name)
    except Exception:
        pass
    _enc_cache = found
    return found
def _probe_encoder(encoder):
    cmd = [config.FFMPEG, "-hide_banner", "-loglevel", "error", "-nostdin"]
    vf = None
    if encoder.endswith("_vaapi"):
        cmd += ["-vaapi_device", config.VAAPI_DEVICE]
        vf = "format=nv12,hwupload"
    elif encoder.endswith("_qsv"):
        cmd += ["-init_hw_device", "qsv=hw", "-filter_hw_device", "hw"]
    cmd += ["-f", "lavfi", "-i", "color=c=black:s=320x240:r=10:d=0.5", "-an", "-frames:v", "3"]
    if vf:
        cmd += ["-vf", vf]
    cmd += ["-c:v", encoder, "-f", "null", "-"]
    try:
        return subprocess.run(cmd, capture_output=True, timeout=30).returncode == 0
    except Exception:
        return False
def functional_encoder(encoder):
    """Probe (once) whether a specific hardware encoder really works."""
    if encoder not in _enc_probe_cache:
        _enc_probe_cache[encoder] = _probe_encoder(encoder)
    return _enc_probe_cache[encoder]
def functional_accels():
    global _accel_cache
    if _accel_cache is not None:
        return _accel_cache
    result = {"software": True, "videotoolbox": None}
    if os.environ.get("SKIP_ENCODER_PROBE", "0") == "1":
        _accel_cache = result
        return _accel_cache
    compiled = available_encoders()
    for accel, probe in (("nvenc", "h264_nvenc"), ("qsv", "h264_qsv"),
                         ("vaapi", "h264_vaapi"), ("videotoolbox", "h264_videotoolbox")):
        result[accel] = functional_encoder(probe) if probe in compiled else False
    _accel_cache = result
    return result
# --------------------------------------------------------------------- helpers
def validate_input_url(url, live=True):
    if not url:
        raise ValueError("A URL is required")
    low = url.lower()
    if any(b in low for b in _BLOCKED):
        raise ValueError("Unsafe URL")
    if not low.startswith(LIVE_SCHEMES if live else STATIC_SCHEMES):
        raise ValueError("Unsupported or unsafe URL scheme")
    return url.strip()
def _surround_chl_in(channels, layout):
    if layout and layout in _SURROUND_IN:
        return layout
    return _COUNT_LAYOUT.get(channels)
def normalize_bitrate(value):
    value = str(value).strip()
    m = _BITRATE_RE.fullmatch(value)
    if not m:
        raise ValueError("Invalid bitrate. Use e.g. 6M, 4500k or 800000")
    return f"{m.group(1)}{m.group(2)}"
def bitrate_to_bps(value):
    if not value:
        return None
    m = _BITRATE_RE.fullmatch(str(value).strip())
    if not m:
        return None
    mult = {"": 1, "k": 1e3, "K": 1e3, "m": 1e6, "M": 1e6}[m.group(2)]
    return float(m.group(1)) * mult
def _scale_bitrate(bitrate, factor):
    m = _BITRATE_RE.fullmatch(bitrate)
    val = float(m.group(1)) * factor
    if val.is_integer():
        val = int(val)
    return f"{val}{m.group(2)}"
def effective_size(options):
    res = options.get("resolution", "original")
    if res == "custom":
        w, h = options.get("custom_width"), options.get("custom_height")
        return (w, h) if w and h else None
    return RESOLUTIONS.get(res, {}).get("size")
def probe_duration(input_ref):
    cmd = [config.FFPROBE, "-v", "error", "-show_entries", "format=duration",
           "-of", "default=nk=1:nw=1", input_ref]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=120).stdout
        d = float(out.strip())
        return d if d > 0 else None
    except Exception:
        return None
def probe_framerate(url):
    """Frame rate (float) of the first video stream of a source, or None."""
    low = str(url).lower()
    pre = ["-probesize", "3M", "-analyzeduration", "4000000"]
    if low.startswith("rtsp://"):
        pre += ["-rtsp_transport", "tcp"]
    if low.startswith(("http://", "https://")):
        pre += ["-protocol_whitelist", "file,http,https,tcp,tls,crypto,hls"]
    cmd = [config.FFPROBE, "-v", "error", "-select_streams", "v:0",
           "-show_entries", "stream=avg_frame_rate,r_frame_rate",
           "-of", "json"] + pre + [url]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=30).stdout
        streams = (json.loads(out or "{}").get("streams") or [])
        if not streams:
            return None
        s = streams[0]
    except Exception:
        return None
    fps = _fps_from_fraction(s.get("avg_frame_rate")) or _fps_from_fraction(s.get("r_frame_rate"))
    return fps if fps and fps > 0 else None
def use_interpolation(options, src_fps):
    """Motion interpolation is only used when the user asked for it, a fixed
    output frame rate was given, the source frame rate is known and the target
    is actually higher than the source."""
    if not options.get("interpolate") or options.get("codec") == "copy":
        return False
    target = _fps_from_fraction(options.get("framerate"))
    if not target or not src_fps:
        return False
    return target > src_fps + 0.01
# ------------------------------------------------------------ super resolution
def _filter_escape(value):
    return re.sub(r"([\\':,;\[\]])", r"\\\1", str(value))

def sr_filter_tokens(options, pix_fmt="yuv420p", even=True):
    """Filter chain tokens that upscale by options['sr_scale'] with the sr filter."""
    scale = int(options.get("sr_scale") or 2)
    sr = (f"sr=dnn_backend={config.SR_BACKEND}:model={_filter_escape(config.SR_MODEL)}"
          f":scale_factor={scale}")
    if config.SR_EXTRA_OPTIONS:
        sr += ":" + config.SR_EXTRA_OPTIONS
    tokens = [f"format={pix_fmt}", sr]
    if even:
        tokens.append("scale=trunc(iw/2)*2:trunc(ih/2)*2")
    return tokens
def _input_args(url, live):
    low = str(url).lower()
    args = []
    if low.startswith("rtsp://"):
        args += ["-rtsp_transport", "tcp"]
    if live and low.startswith(("rtp://", "udp://", "rtsp://", "srt://")):
        args += ["-fflags", "+genpts+nobuffer", "-flags", "low_delay"]
    if low.startswith(("http://", "https://")):
        args += ["-protocol_whitelist", "file,http,https,tcp,tls,crypto,hls",
                 "-reconnect", "1", "-reconnect_streamed", "1", "-reconnect_delay_max", "5"]
    return args
def _even(value, lo=0, hi=None):
    n = int(round(value))
    if hi is not None:
        n = min(n, hi)
    n = max(n, lo)
    return n - (n % 2)
# --------------------------------------------------------------------- filters
def _base_chain_tokens(size, framerate, interpolate=False):
    tokens = []
    if size:
        w, h = size
        tokens.append(f"scale={w}:{h}:force_original_aspect_ratio=decrease:flags=bicubic")
        tokens.append(f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2")
        tokens.append("setsar=1")
    if framerate:
        if interpolate:
            tokens.append(f"minterpolate=fps={framerate}:mi_mode=mci:mc_mode=aobmc"
                          f":me_mode=bidir:vsbmc=1")
        else:
            tokens.append(f"fps={framerate}")
    return tokens
def video_filter_args(options, src_fps=None):
    """Filter args for the non-overlay path -> (pre_input_args, vf_args)."""
    if options["codec"] == "copy":
        return [], []
    accel = options.get("accel", "software")
    tokens = _base_chain_tokens(effective_size(options), options.get("framerate"),
                                use_interpolation(options, src_fps))
    if options.get("super_resolution"):
        tokens += sr_filter_tokens(options)
    if accel == "vaapi":
        tokens += ["format=nv12", "hwupload"]
        return ["-vaapi_device", config.VAAPI_DEVICE], ["-vf", ",".join(tokens)]
    return ([], ["-vf", ",".join(tokens)]) if tokens else ([], [])

def default_audio(codec, target):
    """Default audio codec for a video codec + container ('mp4'…) or live
    format ('hls'…)."""
    if codec == "copy":
        return "copy"
    if target == "webm" or (target == "dash" and codec in DASH_WEBM_CODECS):
        return "opus"
    return "aac"
def resolve_input_codec(options, has_video):
    if options.get("codec") != "auto":
        return options
    options = dict(options)
    options["codec"] = "none" if has_video is False else "h264"
    return options
def audio_codec_args(audio):
    if audio in (None, "none"):
        return ["-an"]
    if audio == "copy":
        return ["-c:a", "copy"]
    return ["-c:a", _AUDIO_ENCODERS.get(audio, "aac"), "-b:a", "128k"]

def video_codec_args(options, live=False):
    codec = options["codec"]
    if codec == "copy":
        return ["-c:v", "copy"]
    if codec == "none":
        return ["-vn"]
    encoder = resolve_encoder(codec, options.get("accel", "software"))
    bitrate = options.get("bitrate")
    enc = ["-c:v", encoder]
    if bitrate:
        enc += ["-b:v", bitrate, "-maxrate", bitrate, "-bufsize", _scale_bitrate(bitrate, 2)]
    elif encoder == "libx264":
        enc += ["-crf", "23"]
    elif encoder == "libx265":
        enc += ["-x265-params", "crf=23"]
    elif encoder == "libsvtav1":
        enc += ["-crf", "32"]
    elif encoder == "libvpx":
        enc += ["-crf", "10", "-b:v", "0"]
    elif encoder == "libvpx-vp9":
        enc += ["-crf", "31", "-b:v", "0"]
    elif encoder.endswith("nvenc"):
        enc += ["-cq", "26"]
    elif encoder.endswith("qsv"):
        enc += ["-global_quality", "26"]
    elif encoder.endswith("vaapi") and codec not in ("vp8", "vp9"):
        enc += ["-qp", "26"]
    if encoder in ("libx264", "libx265"):
        enc += ["-preset", options.get("preset", "veryfast")]
    elif encoder == "libsvtav1":
        enc += ["-preset", "8"]
    elif encoder.endswith("nvenc"):
        enc += ["-preset", "p5"]
    elif encoder in VPX_ENCODERS:
        static_speed, live_speed = _VPX_CPU_USED.get(options.get("preset") or "veryfast", (4, 7))
        enc += ["-deadline", "realtime" if live else "good",
                "-cpu-used", str(live_speed if live else static_speed),
                "-pix_fmt", "yuv420p"]
        if encoder == "libvpx-vp9":
            enc += ["-row-mt", "1"]
        if live:
            enc += ["-lag-in-frames", "0"]
    if encoder == "libx265":
        enc += ["-tag:v", "hvc1"]
    return enc
def _spectrum_graph(options, audio, channel_filter=""):
    size = effective_size(options) or (1280, 720)
    w, h = max(2, _even(size[0])), max(2, _even(size[1]))
    fps = options.get("framerate") or "25"
    tail_fmt = ("format=nv12,hwupload" if options.get("accel") == "vaapi"
                else "format=yuv420p")
    spec = (f"showspectrum=size={w}x{h}:mode=combined:color=intensity:slide=scroll:fps={fps},"
            f"settb=AVTB,scale={w}:{h}:flags=bicubic,setsar=1,fps={fps},{tail_fmt}")
    if audio == "none":
        return f"[0:a]{spec}[vout]", []
    if audio == "copy":
        return f"[0:a]{spec}[vout]", ["-map", "0:a:0?"]
    if channel_filter:
        return (f"[0:a]asplit=2[asrc][aspec];[asrc]{channel_filter}[aout];"
                f"[aspec]{spec}[vout]"), ["-map", "[aout]"]
    return f"[0:a]asplit=2[aout][aspec];[aspec]{spec}[vout]", ["-map", "[aout]"]

def build_mosaic_command(stream, vstats_path=None):
    options = stream["options"]
    inputs = list(stream.get("inputs") or [])
    cols = max(1, int(stream.get("grid_cols") or 1))
    rows = max(1, int(stream.get("grid_rows") or 1))
    cells = cols * rows
    size = effective_size(options) or (1280, 720)
    cw = max(2, _even(size[0] // cols))
    ch = max(2, _even(size[1] // rows))
    fps = options.get("framerate") or "25"
    vaapi = options.get("accel") == "vaapi"
    cmd = [config.FFMPEG, "-hide_banner", "-loglevel", "warning"]
    if vstats_path and options["codec"] not in ("copy", "none"):
        cmd += ["-vstats_file", vstats_path]
    for url in inputs:
        cmd += _input_args(url, live=True)
        cmd += ["-i", url]
    n = len(inputs)
    for _ in range(cells - n):
        cmd += ["-f", "lavfi", "-i", f"color=c=black:s={cw}x{ch}:r={fps}"]
    if vaapi:
        cmd += ["-vaapi_device", config.VAAPI_DEVICE]
    chains, labels, layout = [], [], []
    for i in range(cells):
        col, row = i % cols, i // cols
        if i < n:
            chains.append(
                f"[{i}:v]scale={cw}:{ch}:force_original_aspect_ratio=decrease,"
                f"pad={cw}:{ch}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps={fps},format=yuv420p[m{i}]")
        else:
            chains.append(f"[{i}:v]setsar=1,fps={fps},format=yuv420p[m{i}]")
        labels.append(f"[m{i}]")
        layout.append(f"{col * cw}_{row * ch}")
    tail = "format=nv12,hwupload" if vaapi else "format=yuv420p"
    graph = (";".join(chains) + ";" + "".join(labels)
             + f"xstack=inputs={cells}:layout={'|'.join(layout)}[grid];"
             + f"[grid]{tail}[vout]")
    cmd += ["-filter_complex", graph, "-map", "[vout]"]
    cmd += video_codec_args(options, live=True)
    cmd += _live_output_args(stream)
    return cmd

def build_static_command(input_ref, output_path, options, src_fps=None, has_video=True,
                         source_channels=None, source_layout=None):
    codec = options["codec"]
    ext = output_path.lower().rsplit(".", 1)[-1]
    audio = options.get("audio") or default_audio(codec, ext)
    chan = (audio_channel_filter(options.get("audio_channels"), source_channels, source_layout)
            if audio not in ("none", "copy") else "")
    cmd = [config.FFMPEG, "-y", "-hide_banner", "-loglevel", "warning"]
    cmd += _input_args(input_ref, live=False)
    if codec == "none":
        cmd += ["-i", input_ref, "-vn"]
        cmd += _audio_out_args(audio, chan)
    elif codec != "copy" and has_video is False:
        if options.get("accel") == "vaapi":
            cmd += ["-vaapi_device", config.VAAPI_DEVICE]
        cmd += ["-i", input_ref]
        graph, amap = _spectrum_graph(options, audio, chan)
        cmd += ["-filter_complex", graph, "-map", "[vout]"]
        cmd += amap
        cmd += video_codec_args(options)
        if audio != "none":
            cmd += audio_codec_args(audio)
    else:
        pre, vf = video_filter_args(options, src_fps)
        cmd += pre
        cmd += ["-i", input_ref]
        cmd += vf
        cmd += video_codec_args(options)
        cmd += _audio_out_args(audio, chan)
    if ext == "mp4":
        cmd += ["-movflags", "+faststart"]
    cmd += ["-progress", "pipe:1", "-nostats", output_path]
    return cmd

def build_image_command(input_ref, output_path, options):
    fmt = IMAGE_FORMATS[options.get("image_format", "png")]
    tokens = []
    size = effective_size(options)
    if size:
        w, h = size
        tokens.append(f"scale={w}:{h}:force_original_aspect_ratio=decrease:flags=lanczos")
    if options.get("super_resolution"):
        tokens += sr_filter_tokens(options, pix_fmt="yuv444p", even=False)
    cmd = [config.FFMPEG, "-y", "-hide_banner", "-loglevel", "warning"]
    cmd += _input_args(input_ref, live=False)
    cmd += ["-i", input_ref]
    if tokens:
        cmd += ["-vf", ",".join(tokens)]
    cmd += ["-frames:v", "1", "-an", "-update", "1"] + fmt["args"]
    cmd += ["-progress", "pipe:1", "-nostats", output_path]
    return cmd

def _overlay_geom_px(ov, w, h):
    ox = _even(ov["x"] * w, 0, w - 2)
    oy = _even(ov["y"] * h, 0, h - 2)
    ow = _even(ov["w"] * w, 2, w - ox)
    oh = _even(ov["h"] * h, 2, h - oy)
    return ox, oy, ow, oh
def _text_fontsize(text, ow, oh):
    """Same formula as the browser preview: fit the text into the box."""
    lines = (text or " ").split("\n")
    longest = max(1, max(len(l) for l in lines))
    return max(8, int(min(oh / (len(lines) * 1.25), ow / (0.6 * longest))))
def _hex_color(value):
    value = str(value or "")
    return "0x" + value[1:] if re.fullmatch(r"#[0-9a-fA-F]{6}", value) else "0xffffff"
def _overlay_text_filter(stream_id, ov, px):
    ox, oy, ow, oh = px
    if ov["type"] == "text":
        content, sample, expansion = ov["text"], ov["text"], "none"
    else:
        fmt = DATETIME_FORMATS[ov["format"]]["strftime"]
        # colons inside the strftime format must be escaped for drawtext's expander
        content = "%{localtime:" + fmt.replace(":", "\\:") + "}"
        sample, expansion = datetime.now().strftime(fmt), "normal"
    # text goes through a file so no filtergraph-level escaping of user text is needed
    path = os.path.join(config.OVERLAY_DIR, f"{stream_id}_{ov['id']}.txt")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(content)
    fs = _text_fontsize(sample, ow, oh)
    return (f"drawtext=fontfile={_filter_escape(config.OVERLAY_FONT)}"
            f":textfile={_filter_escape(path)}:expansion={expansion}"
            f":fontsize={fs}:fontcolor={_hex_color(ov.get('color'))}"
            f":borderw={max(1, fs // 16)}:bordercolor=black@0.7"
            f":x={ox}+({ow}-text_w)/2:y={oy}+({oh}-text_h)/2")
def _overlay_filtergraph(options, overlays, stream_id, src_fps=None):
    size = effective_size(options)
    if not size:
        raise ValueError("An overlay requires a fixed output resolution")
    w, h = size
    tail = "format=nv12,hwupload" if options.get("accel") == "vaapi" else "null"
    base = ",".join(_base_chain_tokens(size, options.get("framerate"),
                                       use_interpolation(options, src_fps)) or ["null"])
    parts = [f"[0:v]{base}[base]"]
    cur, img_idx = "[base]", 1
    for i, ov in enumerate(overlays):
        nxt = f"[s{i}]"
        px = _overlay_geom_px(ov, w, h)
        if ov["type"] == "image":
            ox, oy, ow, oh = px
            parts.append(f"[{img_idx}:v]scale={ow}:{oh}:flags=bicubic,format=rgba[ovl{i}]")
            parts.append(f"{cur}[ovl{i}]overlay={ox}:{oy}:format=auto{nxt}")
            img_idx += 1
        else:
            parts.append(f"{cur}{_overlay_text_filter(stream_id, ov, px)}{nxt}")
        cur = nxt
    parts.append(f"{cur}{tail}[vout]")
    return ";".join(parts)

def _input_stats_args():
    return ["-map", "0:v:0?", "-map", "0:a:0?",
            "-c", "copy", "-f", "framecrc", "-flush_packets", "1", "pipe:1"]
def build_live_command(stream, input_stats=False, vstats_path=None, src_fps=None,
                       input_url=None):
    options = stream["options"]
    codec = options["codec"]
    fmt = stream["output_format"]
    has_video = stream.get("input_has_video", True)
    audio = options.get("audio") or default_audio(codec, fmt)
    chan = (audio_channel_filter(options.get("audio_channels"),
                                 stream.get("input_audio_channels"),
                                 stream.get("input_audio_layout"))
            if audio not in ("none", "copy") else "")
    overlays = stream.get("overlays") or []
    use_overlay = bool(overlays)
    src = input_url or stream["input_url"]
    if use_overlay and has_video is False:
        raise ValueError("This stream has an overlay but its input has no video track")
    cmd = [config.FFMPEG, "-hide_banner", "-loglevel", "warning"]
    if vstats_path and codec not in ("copy", "none"):
        cmd += ["-vstats_file", vstats_path]
    cmd += _input_args(src, live=True)
    spectrum = codec not in ("copy", "none") and has_video is False
    if codec == "none":
        cmd += ["-i", src, "-vn"]
        cmd += _audio_out_args(audio, chan)
    elif spectrum:
        if options.get("accel") == "vaapi":
            cmd += ["-vaapi_device", config.VAAPI_DEVICE]
        cmd += ["-i", src]
        graph, amap = _spectrum_graph(options, audio, chan)
        cmd += ["-filter_complex", graph, "-map", "[vout]"]
        cmd += amap
        cmd += video_codec_args(options, live=True)
        if audio != "none":
            cmd += audio_codec_args(audio)
    elif use_overlay:
        if codec == "copy":
            raise ValueError("An overlay cannot be combined with Copy (passthrough)")
        if any(o["type"] != "image" for o in overlays):
            ok, reason = drawtext_status()
            if not ok:
                raise ValueError("Text / date-time overlays are not available: " + reason)
        image_paths = []
        for ov in overlays:
            if ov["type"] == "image":
                p = os.path.join(config.OVERLAY_DIR, ov.get("file") or "")
                if not os.path.isfile(p):
                    raise ValueError("An overlay image file is missing")
                image_paths.append(p)
        cmd += ["-i", src]
        for p in image_paths:
            cmd += ["-loop", "1", "-i", p]
        cmd += ["-vaapi_device", config.VAAPI_DEVICE] if options.get("accel") == "vaapi" else []
        cmd += ["-filter_complex", _overlay_filtergraph(options, overlays, stream["id"], src_fps),
                "-map", "[vout]"]
        if audio != "none":
            cmd += ["-map", "0:a?"]
            cmd += _audio_out_args(audio, chan)
    else:
        pre, vf = video_filter_args(options, src_fps)
        cmd += pre
        cmd += ["-i", src]
        cmd += vf
        cmd += video_codec_args(options, live=True)
        cmd += _audio_out_args(audio, chan)
    cmd += _live_output_args(stream)
    if input_stats:
        cmd += _input_stats_args()
    return cmd
def _live_output_args(stream):
    fmt, sid = stream["output_format"], stream["id"]
    codec = stream["options"]["codec"]
    if fmt in ("hls", "dash"):
        directory = os.path.join(config.STREAM_DIR, sid)
        os.makedirs(directory, exist_ok=True)
        if fmt == "hls":
            args = ["-f", "hls", "-hls_time", "4", "-hls_list_size", "8",
                    "-hls_flags", "delete_segments+append_list+independent_segments+program_date_time"]
            if codec in HLS_FMP4_CODECS:
                args += ["-hls_segment_type", "fmp4",
                         "-hls_fmp4_init_filename", "init.mp4",
                         "-hls_segment_filename", os.path.join(directory, "seg_%06d.m4s")]
            else:
                args += ["-hls_segment_type", "mpegts",
                         "-hls_segment_filename", os.path.join(directory, "seg_%06d.ts")]
            return args + [os.path.join(directory, "index.m3u8")]
        args = ["-f", "dash", "-seg_duration", "4", "-window_size", "8",
                "-extra_window_size", "4", "-streaming", "1", "-remove_at_exit", "0"]
        if codec in DASH_WEBM_CODECS:
            args += ["-dash_segment_type", "webm"]
        return args + [os.path.join(directory, "index.mpd")]
    if fmt == "rtmp":
        return ["-f", "flv", stream["output_url"]]
    if fmt == "rtsp":
        args = ["-f", "rtsp", "-rtsp_transport", "tcp"]
        if codec == "vp9":
            args += ["-strict", "experimental"]   # VP9 RTP packetizer is flagged experimental
        return args + [stream["output_url"]]
    if fmt == "mpegts_udp":
        return ["-f", "mpegts", stream["output_url"]]
    raise ValueError("Unsupported output format")
def stream_playback_url(stream, base_url):
    fmt = stream["output_format"]
    base = base_url.rstrip("/")
    if fmt == "hls":
        return f"{base}/streams/{stream['id']}/index.m3u8"
    if fmt == "dash":
        return f"{base}/streams/{stream['id']}/index.mpd"
    return stream.get("output_url")
def options_payload():
    compiled = available_encoders()
    func = functional_accels()
    matrix = {}
    for codec, table in ENCODERS.items():
        matrix[codec] = {}
        for accel, enc in table.items():
            is_compiled = enc in compiled
            state = func.get(accel)
            if accel == "software" or state is None:
                available = is_compiled
            else:
                available = is_compiled and bool(state) and functional_encoder(enc)
            matrix[codec][accel] = {"encoder": enc, "available": available}
    matrix["auto"] = dict(matrix.get("h264", {}))
    sr_ok, sr_reason = sr_status()
    dt_ok, dt_reason = drawtext_status()
    return {
        "codecs": CODECS,
        "accelerations": ACCELERATIONS,
        "encoder_matrix": matrix,
        "resolutions": [{"id": k, "name": v["label"]} for k, v in RESOLUTIONS.items()]
        + [{"id": "custom", "name": "Custom\u2026"}],
        "framerate_presets": FRAMERATE_PRESETS,
        "containers": [{"id": k, "name": v} for k, v in CONTAINERS.items()],
        "live_formats": [
            {"id": k, "name": v["label"], "needs_url": v["needs_url"], "hint": v.get("hint", "")}
            for k, v in LIVE_FORMATS.items()
        ],
        "codec_containers": {k: list(v) for k, v in CODEC_CONTAINERS.items()},
        "codec_live_formats": {k: list(v) for k, v in CODEC_LIVE_FORMATS.items()},
        "audio_codecs": AUDIO_CODECS,
        "audio_channels": AUDIO_CHANNELS,
        "container_audio": {k: list(v) for k, v in CONTAINER_AUDIO.items()},
        "live_format_audio": {k: list(v) for k, v in LIVE_FORMAT_AUDIO.items()},
        "dash_webm_codecs": list(DASH_WEBM_CODECS),
        "image_formats": [{"id": k, "name": v["label"]} for k, v in IMAGE_FORMATS.items()],
        "datetime_formats": [{"id": k, "label": v["label"], "strftime": v["strftime"]}
                             for k, v in DATETIME_FORMATS.items()],
        "text_overlay": {"available": dt_ok, "reason": dt_reason},
        "super_resolution": {"available": sr_ok, "reason": sr_reason,
                             "scales": list(SR_SCALES)},
        "presets": PRESETS,
        "ytdlp": ytdlp.available(),
    }

def build_thumbnail_command(source, out_path, local=False):
    cmd = [config.FFMPEG, "-nostdin", "-y", "-hide_banner", "-loglevel", "error"]
    if not local:
        cmd += _input_args(source, live=True)
    cmd += ["-i", source, "-frames:v", "1", "-an",
            "-vf", "scale=640:-2", "-q:v", "5", out_path]
    return cmd
def _fps_from_fraction(frac):
    if not frac or frac in ("0/0", "N/A", "nan"):
        return None
    try:
        if "/" in str(frac):
            n, d = str(frac).split("/")
            d = float(d)
            return float(n) / d if d else None
        return float(frac)
    except ValueError:
        return None
def _num(value, cast=float):
    try:
        return cast(value)
    except (TypeError, ValueError):
        return None
def probe_stream_media(url, sample_seconds=4):
    """Measure the first video and audio stream's bitrates from a short sample."""
    low = str(url).lower()
    pre = ["-probesize", "3M", "-analyzeduration", "4000000"]
    if low.startswith("rtsp://"):
        pre += ["-rtsp_transport", "tcp"]
    if low.startswith(("http://", "https://")):
        pre += ["-protocol_whitelist", "file,http,https,tcp,tls,crypto,hls"]
    cmd = [config.FFPROBE, "-v", "error", "-show_entries",
           "stream=index,codec_type,codec_name,width,height,avg_frame_rate,"
           "r_frame_rate,bit_rate:format=bit_rate:packet=stream_index,dts_time,pts_time,size",
           "-read_intervals", f"%+{sample_seconds}", "-of", "json"] + pre + [url]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=sample_seconds + 20)
        data = json.loads(out.stdout or "{}")
    except Exception:
        return {}
    streams = data.get("streams") or []
    if not streams:
        return {}
    fmt = data.get("format") or {}
    packets = data.get("packets") or []
    def measured(index):
        window = RateWindow(window=1e9)
        for p in packets:
            if str(p.get("stream_index")) != str(index):
                continue
            t = _num(p.get("dts_time"))
            if t is None:
                t = _num(p.get("pts_time"))
            size = _num(p.get("size"), int)
            if t is not None and size:
                window.add(t, size)
        return window.rate()
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    result = {}
    if video is not None:
        v_bps, v_fps = measured(video.get("index"))
        fps = (_fps_from_fraction(video.get("avg_frame_rate")) or v_fps
               or _fps_from_fraction(video.get("r_frame_rate")))
        w, h = video.get("width"), video.get("height")
        result.update({
            "codec": (video.get("codec_name") or "").upper() or None,
            "resolution": f"{w}x{h}" if w and h else None,
            "framerate": format_fps(fps),
            "bitrate": format_bitrate(v_bps or _num(video.get("bit_rate"))
                                      or _num(fmt.get("bit_rate"))),
        })
    if audio is not None:
        a_bps, _ = measured(audio.get("index"))
        fallback = _num(fmt.get("bit_rate")) if video is None else None
        result["audio_codec"] = (audio.get("codec_name") or "").upper() or None
        result["audio_bitrate"] = format_bitrate(a_bps or _num(audio.get("bit_rate"))
                                                 or fallback)
    return result

def probe_media_basic(path, local=True):
    cmd = [config.FFPROBE, "-v", "error", "-show_entries",
           "format=duration:stream=codec_type,codec_name,width,height,"
           "avg_frame_rate,r_frame_rate,duration,channels,channel_layout,disposition",
           "-of", "json"]
    if not local:
        cmd += _input_args(path, live=False)
    cmd += [path]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        data = json.loads(out.stdout or "{}")
    except Exception:
        return {}
    streams = data.get("streams") or []
    video = next((s for s in streams
                  if s.get("codec_type") == "video"
                  and not (s.get("disposition") or {}).get("attached_pic")), None)
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    fps = None
    if video is not None:
        fps = (_fps_from_fraction(video.get("avg_frame_rate"))
               or _fps_from_fraction(video.get("r_frame_rate")))
    duration = _num((data.get("format") or {}).get("duration"))
    if duration is None and video is not None:
        duration = _num(video.get("duration"))
    return {
        "has_video": video is not None,
        "has_audio": audio is not None,
        "width": (video or {}).get("width"),
        "height": (video or {}).get("height"),
        "fps": fps,
        "duration": duration,
        "video_codec": ((video or {}).get("codec_name") or "").upper() or None,
        "audio_codec": ((audio or {}).get("codec_name") or "").upper() or None,
        "audio_channels": (audio or {}).get("channels"),
        "audio_layout": (audio or {}).get("channel_layout"),
    }

def slideshow_size(options, first_image_path=None):
    size = effective_size(options)
    if size:
        return size
    if first_image_path:
        p = probe_media_basic(first_image_path, local=True)
        if p.get("width") and p.get("height"):
            return (_even(p["width"]), _even(p["height"]))
    return (1920, 1080)


def _concat_fps(framerate, probes):
    if framerate:
        return str(framerate)
    for p in probes:
        fps = p.get("fps")
        if fps and fps > 0:
            return f"{float(fps):.4f}".rstrip("0").rstrip(".")
    return "30"
def build_concat_command(input_paths, probes, output_path, options):
    n = len(input_paths)
    size = effective_size(options)
    if not size:
        size = (_even(probes[0].get("width") or 1920),
                _even(probes[0].get("height") or 1080))
    w, h = size
    fps = _concat_fps(options.get("framerate"), probes)
    audio = options.get("audio") or "aac"
    want_audio = audio != "none"
    target_layout = AUDIO_CHANNEL_MAP.get(options.get("audio_channels") or "stereo",
                                          AUDIO_CHANNEL_MAP["stereo"])["layout"]
    sr = bool(options.get("super_resolution"))
    cmd = [config.FFMPEG, "-y", "-hide_banner", "-loglevel", "warning"]
    for path in input_paths:
        cmd += ["-i", path]
    chains, labels = [], []
    for i in range(n):
        chains.append(
            f"[{i}:v]scale={w}:{h}:force_original_aspect_ratio=decrease,"
            f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps={fps},format=yuv420p[v{i}]")
        labels.append(f"[v{i}]")
        if want_audio:
            chains.append(
                f"[{i}:a]aresample=async=1:first_pts=0,"
                f"aformat=sample_rates=48000:channel_layouts={target_layout}[a{i}]")
            labels.append(f"[a{i}]")
    vlabel = "[vcat]" if sr else "[vout]"
    concat = ("".join(labels) + f"concat=n={n}:v=1:a={1 if want_audio else 0}"
              + (vlabel + "[aout]" if want_audio else vlabel))
    graph = chains + [concat]
    if sr:
        graph.append("[vcat]" + ",".join(sr_filter_tokens(options)) + "[vout]")
    cmd += ["-filter_complex", ";".join(graph), "-map", "[vout]"]
    if want_audio:
        cmd += ["-map", "[aout]"]
    cmd += video_codec_args(options)
    cmd += audio_codec_args(audio if want_audio else "none")
    if output_path.lower().endswith(".mp4"):
        cmd += ["-movflags", "+faststart"]
    cmd += ["-progress", "pipe:1", "-nostats", output_path]
    return cmd
def build_slideshow_command(slide_paths, output_path, options, size, slide_seconds):
    n = len(slide_paths)
    w, h = size
    in_fps = max(2, round(2.0 / slide_seconds))
    cmd = [config.FFMPEG, "-y", "-hide_banner", "-loglevel", "warning"]
    for path in slide_paths:
        cmd += ["-loop", "1", "-framerate", str(in_fps),
                "-t", f"{slide_seconds:.3f}", "-i", path]
    vaapi = options.get("accel") == "vaapi"
    if vaapi:
        cmd += ["-vaapi_device", config.VAAPI_DEVICE]
    per_input = (f"settb=AVTB,scale={w}:{h}:force_original_aspect_ratio=decrease,"
                 f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,setsar=1,format=yuv420p")
    if options.get("super_resolution"):
        per_input += "," + ",".join(sr_filter_tokens(options))
    tail = f"fps={config.SLIDESHOW_OUTPUT_FPS}"
    if vaapi:
        tail += ",format=nv12,hwupload"
    if n == 1:
        graph = f"[0:v]{per_input},{tail}[vout]"
    else:
        chains = [f"[{i}:v]{per_input}[v{i}]" for i in range(n)]
        labels = "".join(f"[v{i}]" for i in range(n))
        graph = (";".join(chains) + ";" + labels
                 + f"concat=n={n}:v=1:a=0[cc];[cc]{tail}[vout]")
    cmd += ["-filter_complex", graph, "-map", "[vout]"]
    cmd += video_codec_args(options)
    cmd += ["-an"]
    if output_path.lower().endswith(".mp4"):
        cmd += ["-movflags", "+faststart"]
    cmd += ["-progress", "pipe:1", "-nostats", output_path]
    return cmd

def probe_audio_bitrate(url, local=False, sample_seconds=4):
    """Measure the first audio stream's bitrate (bits/second) by sampling a few
    seconds of packets. Falls back to the stream/format metadata bitrate."""
    low = str(url).lower()
    pre = []
    if not local:
        if low.startswith("rtsp://"):
            pre += ["-rtsp_transport", "tcp"]
        if low.startswith(("http://", "https://")):
            pre += ["-protocol_whitelist", "file,http,https,tcp,tls,crypto,hls"]
        pre += ["-probesize", "3M", "-analyzeduration", "4000000"]
    cmd = [config.FFPROBE, "-v", "error", "-select_streams", "a:0",
           "-show_entries",
           "stream=bit_rate:format=bit_rate:packet=dts_time,pts_time,size",
           "-read_intervals", f"%+{sample_seconds}", "-of", "json"] + pre + [url]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True,
                             timeout=sample_seconds + 20)
        data = json.loads(out.stdout or "{}")
    except Exception:
        return None
    streams = data.get("streams") or []
    if not streams:
        return None
    window = RateWindow(window=1e9)
    for p in data.get("packets") or []:
        t = _num(p.get("dts_time"))
        if t is None:
            t = _num(p.get("pts_time"))
        size = _num(p.get("size"), int)
        if t is not None and size:
            window.add(t, size)
    measured_bps, _ = window.rate()
    meta_bps = (_num(streams[0].get("bit_rate"))
                or _num((data.get("format") or {}).get("bit_rate")))
    return measured_bps or meta_bps

def audio_channel_filter(target_id, source_channels, source_layout=None):
    """Audio filter (possibly '') to reach the target channel layout.
    Same count -> nothing; fewer -> downmix; more -> upmix with the surround
    filter when the source has a usable stereo+ layout, otherwise a plain remix.
    """
    target = AUDIO_CHANNEL_MAP.get(target_id)
    if not target:
        return ""
    tc = target["count"]
    if source_channels and tc == source_channels:
        return ""
    if source_channels and source_channels >= 2 and tc > source_channels:
        chl_in = _surround_chl_in(source_channels, source_layout)
        if chl_in:
            return f"surround=chl_in={chl_in}:chl_out={target['layout']}"
    return f"aformat=channel_layouts={target['layout']}"
def _audio_out_args(audio, channel_filter=""):
    args = []
    if channel_filter and audio not in (None, "none", "copy"):
        args += ["-af", channel_filter]
    args += audio_codec_args(audio)
    return args