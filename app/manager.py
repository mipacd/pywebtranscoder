import glob
import json
import logging
import os
import re
import shutil
import subprocess
import threading
import time
import uuid
from datetime import datetime, timezone
from werkzeug.utils import secure_filename
from urllib.parse import urlparse
import signal
from . import ytdlp
from . import config
from . import archives
from .ffmpeg_utils import (
    CODEC_CONTAINERS, CODEC_LIVE_FORMATS, CONTAINERS, ENCODERS, LIVE_FORMATS, RESOLUTIONS,
    AUDIO_CODEC_IDS, CONTAINER_AUDIO, DASH_WEBM_CODECS, LIVE_FORMAT_AUDIO,
    AUDIO_CHANNEL_IDS, AUDIO_CHANNEL_MAP, IMAGE_FORMATS, SR_SCALES, 
    DATETIME_FORMATS, 
    default_audio, resolve_input_codec, build_concat_command,
    bitrate_to_bps, build_live_command, build_static_command, build_thumbnail_command,
    effective_size, normalize_bitrate, probe_duration, probe_framerate, probe_stream_media,
    resolve_encoder, stream_playback_url, use_interpolation, validate_input_url,
    build_slideshow_command, probe_media_basic, slideshow_size, build_mosaic_command,
    build_image_command, sr_status, drawtext_status
)
from .live_stats import LiveStats, format_bitrate
log = logging.getLogger("pywebtranscoder")
_NAME_RE = re.compile(r"^[\w .\-]{1,64}$")
_FR_RE = re.compile(r"^\d{1,3}(?:\.\d{1,3})?(?:/\d{1,4})?$")
_OVERLAY_EXT = (".png", ".jpg", ".jpeg", ".webp", ".bmp")
# -vstats_file is handed an inherited pipe as /dev/fd/N (Linux / macOS only)
_VSTATS_SUPPORTED = os.name == "posix" and os.path.isdir("/dev/fd")
_SLIDE_DEFAULT_SECONDS = 5.0
def _now():
    return datetime.now(timezone.utc).isoformat()
def _truthy(value):
    return str(value).strip().lower() in ("1", "true", "on", "yes")
def _safe_remove(path):
    try:
        if path and os.path.isfile(path):
            os.remove(path)
    except OSError:
        pass

def _check_live_audio(options, fmt):
    if options["audio"] not in LIVE_FORMAT_AUDIO.get(fmt, AUDIO_CODEC_IDS):
        raise ValueError(f"{options['audio'].upper()} audio is not supported for this streaming format")
    if (fmt == "dash" and options["codec"] in DASH_WEBM_CODECS
            and options["audio"] not in ("opus", "copy", "none")):
        raise ValueError("DASH with VP8/VP9 uses WebM segments, which require Opus audio")
def _check_audio_channels(options):
    target = AUDIO_CHANNEL_MAP.get(options.get("audio_channels"))
    if options.get("audio") == "mp3" and target and target["count"] > 2:
        raise ValueError("MP3 audio supports only mono or stereo")
def _check_container(options, container):
    allowed = CODEC_CONTAINERS.get(options["codec"], tuple(CONTAINERS))
    if container not in allowed:
        raise ValueError(f"{options['codec'].upper()} cannot be stored in "
                         f"{CONTAINERS[container]}. Use: "
                         + ", ".join(CONTAINERS[c] for c in allowed))
    if options["audio"] not in CONTAINER_AUDIO.get(container, AUDIO_CODEC_IDS):
        raise ValueError(f"{options['audio'].upper()} audio cannot be stored in {CONTAINERS[container]}")
def _check_audio_only(options, has_video):
    if has_video is False and options.get("super_resolution"):
        raise ValueError("Super Resolution cannot be applied to an audio-only source")
    if has_video is False and options["codec"] == "copy":
        raise ValueError("This source has no video to copy. Pick a video codec "
                         "to render a spectrum, or set it to None.")
def _validate_resolved(options):
    if options.get("super_resolution") and options["codec"] == "none":
        raise ValueError("Super Resolution cannot be applied to an audio-only source")
    if options["codec"] == "none" and options.get("audio", "aac") == "none":
        raise ValueError("This source has no video track; choose an audio codec.")
def _spawn_reader(fh, handler):
    """Continuously drain a pipe from ffmpeg. Must never stop reading while
    ffmpeg is alive, otherwise ffmpeg would block on a full pipe."""
    def run():
        try:
            for raw in fh:
                try:
                    handler(raw.decode("utf-8", "replace"))
                except Exception:
                    pass
        except Exception:
            pass
        finally:
            try:
                fh.close()
            except Exception:
                pass
    threading.Thread(target=run, daemon=True).start()
def _parse_out_time(value):
    try:
        h, m, s = value.split(":")
        return int(h) * 3600 + int(m) * 60 + float(s)
    except Exception:
        return None
def _clean_framerate(value):
    value = str(value).strip()
    if not _FR_RE.match(value):
        raise ValueError("Invalid frame rate (e.g. 30, 60, 29.97 or 30000/1001)")
    if "/" in value:
        num, den = value.split("/")
        fps = float(num) / float(den) if float(den) else 0
    else:
        fps = float(value)
    if not (0 < fps <= 240):
        raise ValueError("Frame rate must be between 0 and 240")
    return value
def _clean_dimension(value, label, maximum):
    try:
        n = int(float(value))
    except (TypeError, ValueError):
        raise ValueError(f"Custom {label} must be a number")
    if n < 64 or n > maximum:
        raise ValueError(f"Custom {label} must be between 64 and {maximum}")
    return n - (n % 2)
def _clean_sr_scale(value):
    text = str(value or "2").strip().lower().rstrip("x")
    try:
        n = int(text)
    except ValueError:
        raise ValueError("Invalid scale factor (use 2x, 3x or 4x)")
    if n not in SR_SCALES:
        raise ValueError("Invalid scale factor (use 2x, 3x or 4x)")
    return n
def _apply_resolution(raw, opts):
    """Fill resolution / custom size, or the Super Resolution scale factor."""
    if _truthy(raw.get("super_resolution", "")):
        opts["super_resolution"] = True
        opts["sr_scale"] = _clean_sr_scale(raw.get("resolution"))
        opts["resolution"] = "original"
        return
    resolution = raw.get("resolution", "original")
    if resolution == "custom":
        opts["resolution"] = "custom"
        opts["custom_width"] = _clean_dimension(raw.get("custom_width"), "width", 7680)
        opts["custom_height"] = _clean_dimension(raw.get("custom_height"), "height", 4320)
    elif resolution in RESOLUTIONS:
        opts["resolution"] = resolution
    else:
        raise ValueError("Invalid resolution")
def _require_super_res(options):
    if options.get("super_resolution"):
        ok, reason = sr_status()
        if not ok:
            raise ValueError("Super Resolution is not available: " + reason)
def _clean_image_options(raw):
    fmt = (raw.get("image_format") or "png").lower()
    if fmt not in IMAGE_FORMATS:
        raise ValueError("Invalid image format")
    opts = {"image_format": fmt}
    _apply_resolution(raw, opts)
    return opts
def _is_image_url(url):
    try:
        return archives.is_image(urlparse(url).path)
    except ValueError:
        return False
def _clean_options(raw):
    codec = raw.get("codec") or "auto"
    if codec not in (*ENCODERS, "copy", "none", "auto"):
        raise ValueError("Invalid codec")
    audio = raw.get("audio") or "aac"
    if audio not in AUDIO_CODEC_IDS:
        raise ValueError("Invalid audio codec")
    if codec == "none" and audio == "none":
        raise ValueError("Choose a video codec, an audio codec, or both")
    channels = raw.get("audio_channels") or "stereo"
    if channels not in AUDIO_CHANNEL_IDS:
        raise ValueError("Invalid audio channel layout")
    if _truthy(raw.get("super_resolution", "")) and codec in ("copy", "none"):
        raise ValueError("Super Resolution needs a re-encoding video codec")
    opts = {"codec": codec, "audio": audio, "audio_channels": channels}
    if codec in ("copy", "none"):
        return opts
    accel = raw.get("accel", "software")
    if accel not in ("software", "nvenc", "qsv", "vaapi", "videotoolbox"):
        raise ValueError("Invalid acceleration")
    if codec != "auto":
        resolve_encoder(codec, accel)
    opts["accel"] = accel
    _apply_resolution(raw, opts)
    framerate = raw.get("framerate")
    if framerate and str(framerate).strip():
        opts["framerate"] = _clean_framerate(framerate)
    opts["interpolate"] = _truthy(raw.get("interpolate", "")) and bool(opts.get("framerate"))
    bitrate = raw.get("bitrate")
    opts["bitrate"] = normalize_bitrate(bitrate) if bitrate and bitrate.strip() else None
    preset = raw.get("preset")
    if preset:
        opts["preset"] = re.sub(r"[^a-zA-Z0-9]", "", preset)[:16] or "veryfast"
    return opts
def _probe_input(ref, yt=None, local=False):
    if yt:
        media = yt.get("media") or {}
        return {"has_video": bool(media.get("resolution")), "has_audio": True,
                "audio_channels": None, "audio_layout": None}
    p = probe_media_basic(ref, local=local)
    return {"has_video": bool(p.get("has_video")),
            "has_audio": bool(p.get("has_audio")),
            "audio_channels": p.get("audio_channels"),
            "audio_layout": p.get("audio_layout")}
def _output_audio_label(audio, src_codec=None):
    if audio in (None, "aac", "opus", "mp3"):
        return (audio or "aac").upper()
    if audio == "none":
        return "none"
    if audio == "copy":
        return f"{src_codec} (copy)" if src_codec else "copy"
    return str(audio).upper()
def _clean_slide_seconds(value):
    if value is None or not str(value).strip():
        return _SLIDE_DEFAULT_SECONDS
    try:
        secs = float(value)
    except (TypeError, ValueError):
        raise ValueError("Seconds per slide must be a number")
    if not (0.05 <= secs <= 600):
        raise ValueError("Seconds per slide must be between 0.05 and 600")
    return round(secs, 3)

def _collect_slides(slide_files, dest_dir):
    direct, archive_files = [], []
    for fs in slide_files:
        fname = fs.filename or ""
        if archives.is_archive(fname):
            archive_files.append(fs)
        elif archives.is_image(fname):
            direct.append(fs)
        else:
            raise ValueError(f"{fname}: not an image or a supported archive")
    names, idx = [], 1
    for fs in sorted(direct, key=lambda f: (f.filename or "").lower()):
        ext = os.path.splitext(secure_filename(fs.filename) or "")[1].lower() or ".img"
        out_name = f"slide_{idx:05d}{ext}"
        fs.save(os.path.join(dest_dir, out_name))
        names.append(out_name)
        idx += 1
    for i, fs in enumerate(archive_files):
        tmp = os.path.join(dest_dir, f"_archive_{i}.bin")
        fs.save(tmp)
        try:
            extracted = archives.extract_images(tmp, dest_dir, start_index=idx)
        finally:
            _safe_remove(tmp)
        names.extend(extracted)
        idx += len(extracted)
    if len(names) > config.MAX_SLIDESHOW_IMAGES:
        raise ValueError(f"Too many images (limit is {config.MAX_SLIDESHOW_IMAGES})")
    return names
def _clean_coord(value, lo, hi, label):
    value = value.strip() if isinstance(value, str) else value
    if value in (None, ""):
        return None
    try:
        v = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{label} must be a number")
    if not (lo <= v <= hi):
        raise ValueError(f"{label} must be between {lo} and {hi}")
    return round(v, 6)

def _validated_stream_config(payload):
    name = (payload.get("name") or "").strip()
    input_url = validate_input_url((payload.get("input_url") or "").strip(), live=True)
    is_yt = ytdlp.is_supported_url(input_url)
    if not name and not is_yt:
        raise ValueError("Stream name is required")
    if name and not _NAME_RE.match(name):
        raise ValueError("Stream name contains invalid characters")
    fmt = payload.get("output_format", "hls")
    if fmt not in LIVE_FORMATS:
        raise ValueError("Invalid output streaming format")
    output_url = (payload.get("output_url") or "").strip()
    if LIVE_FORMATS[fmt]["needs_url"]:
        output_url = validate_input_url(output_url, live=True)
    options = _clean_options(payload)
    allowed = CODEC_LIVE_FORMATS.get(options["codec"], tuple(LIVE_FORMATS))
    if fmt not in allowed:
        names = ", ".join(LIVE_FORMATS[f]["label"].split(" (")[0] for f in allowed)
        raise ValueError(f"{options['codec'].upper()} cannot be streamed as "
                         f"{LIVE_FORMATS[fmt]['label']}. Supported formats: {names}")
    _check_live_audio(options, fmt)
    _check_audio_channels(options)
    latitude = _clean_coord(payload.get("latitude"), -90.0, 90.0, "Latitude")
    longitude = _clean_coord(payload.get("longitude"), -180.0, 180.0, "Longitude")
    if (latitude is None) != (longitude is None):
        raise ValueError("Provide both a latitude and a longitude, or neither")
    return {
        "name": name,
        "input_url": input_url,
        "output_format": fmt,
        "output_url": output_url or None,
        "options": options,
        "latitude": latitude,
        "longitude": longitude,
    }
def _require_overlay_capable(options, has_video=True):
    if options["codec"] == "none":
        raise ValueError("This source has no video track, so an overlay cannot be applied")
    if options["codec"] == "copy":
        raise ValueError("Choose a re-encoding video codec to use an overlay")
    if has_video is False:
        raise ValueError("An overlay cannot be applied to an audio-only source")
    if effective_size(options) is None:
        raise ValueError("Remove the overlay or choose a fixed output resolution")
def _validated_mosaic_config(payload, input_list):
    name = (payload.get("name") or "").strip()
    if not name:
        raise ValueError("Mosaic name is required")
    if not _NAME_RE.match(name):
        raise ValueError("Mosaic name contains invalid characters")
    urls = []
    for raw in input_list:
        url = (raw or "").strip()
        if not url:
            continue
        url = validate_input_url(url, live=True)
        if ytdlp.is_supported_url(url):
            raise ValueError("YouTube URLs are not supported in mosaics")
        urls.append(url)
    if len(urls) < 2:
        raise ValueError("A mosaic needs at least two inputs")
    try:
        cols = int(payload.get("grid_cols", 2))
        rows = int(payload.get("grid_rows", 2))
    except (TypeError, ValueError):
        raise ValueError("Grid columns and rows must be numbers")
    if not (1 <= cols <= 6 and 1 <= rows <= 6):
        raise ValueError("Grid columns and rows must be between 1 and 6")
    if cols * rows > config.MAX_MOSAIC_CELLS:
        raise ValueError(f"The grid is too large (limit is {config.MAX_MOSAIC_CELLS} cells)")
    if len(urls) > cols * rows:
        raise ValueError(f"You have {len(urls)} inputs but the {cols}x{rows} grid "
                         f"only has {cols * rows} cells")
    fmt = payload.get("output_format", "hls")
    if fmt not in LIVE_FORMATS:
        raise ValueError("Invalid output streaming format")
    output_url = (payload.get("output_url") or "").strip()
    if LIVE_FORMATS[fmt]["needs_url"]:
        output_url = validate_input_url(output_url, live=True)
    options = _clean_options(payload)
    options["audio"] = "none"
    if options["codec"] == "auto":
        options["codec"] = "h264"
    if options["codec"] in ("copy", "none"):
        raise ValueError("A mosaic needs a re-encoding video codec")
    allowed = CODEC_LIVE_FORMATS.get(options["codec"], tuple(LIVE_FORMATS))
    if fmt not in allowed:
        raise ValueError(f"{options['codec'].upper()} cannot be streamed as "
                         f"{LIVE_FORMATS[fmt]['label']}")
    return {
        "name": name, "kind": "mosaic", "inputs": urls, "input_url": urls[0],
        "grid_cols": cols, "grid_rows": rows, "output_format": fmt,
        "output_url": output_url or None, "options": options,
    }

_OVERLAY_ID_RE = re.compile(r"^[A-Za-z0-9]{1,16}$")
_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
def _overlay_geometry(item):
    def frac(key, default):
        try:
            v = float(item.get(key, default))
        except (TypeError, ValueError):
            v = default
        return min(1.0, max(0.0, v))
    x, y = frac("x", 0.03), frac("y", 0.03)
    w = min(max(frac("w", 0.22), 0.02), 1.0)
    h = min(max(frac("h", 0.14), 0.02), 1.0)
    x, y = min(x, 1.0 - w), min(y, 1.0 - h)
    return {"x": round(x, 4), "y": round(y, 4), "w": round(w, 4), "h": round(h, 4)}
def _parse_overlays(raw):
    """Validate the JSON list of overlay items sent by the form."""
    if not raw or not str(raw).strip():
        return []
    try:
        items = json.loads(raw)
    except ValueError:
        raise ValueError("Invalid overlay data")
    if not isinstance(items, list):
        raise ValueError("Invalid overlay data")
    if len(items) > config.MAX_OVERLAYS:
        raise ValueError(f"Too many overlays (limit is {config.MAX_OVERLAYS})")
    out, seen = [], set()
    for it in items:
        if not isinstance(it, dict):
            raise ValueError("Invalid overlay data")
        oid = str(it.get("id") or "")
        if not _OVERLAY_ID_RE.match(oid) or oid in seen:
            raise ValueError("Invalid overlay id")
        seen.add(oid)
        typ = it.get("type")
        if typ not in ("image", "text", "datetime"):
            raise ValueError("Invalid overlay type")
        entry = {"id": oid, "type": typ, **_overlay_geometry(it)}
        if typ in ("text", "datetime"):
            color = str(it.get("color") or "#ffffff")
            entry["color"] = color if _COLOR_RE.match(color) else "#ffffff"
        if typ == "text":
            text = re.sub(r"[\x00-\x09\x0b-\x1f]", "", str(it.get("text") or "").replace("\r", ""))
            text = text.strip("\n")
            if not text.strip():
                raise ValueError("A text overlay needs some text")
            if len(text) > 200 or text.count("\n") > 4:
                raise ValueError("Overlay text is too long (max 200 characters, 5 lines)")
            entry["text"] = text
        elif typ == "datetime":
            if it.get("format") not in DATETIME_FORMATS:
                raise ValueError("Invalid date/time format")
            entry["format"] = it["format"]
        out.append(entry)
    return out
def _require_text_overlays(overlays):
    if any(o["type"] in ("text", "datetime") for o in overlays):
        ok, reason = drawtext_status()
        if not ok:
            raise ValueError("Text / date-time overlays are not available: " + reason)
        
def _output_media(options, src, live_out, running, has_video=True):
    codec = options["codec"]
    if codec == "none":
        return {"resolution": None, "bitrate": None,
                "framerate": None, "codec": "none (audio only)"}
    if codec == "copy":
        c = src.get("codec")
        return {
            "resolution": src.get("resolution"),
            "bitrate": src.get("bitrate"),
            "framerate": src.get("framerate"),
            "codec": f"{c} (copy, no re-encode)" if c else "copy (no re-encode)",
        }
    size = effective_size(options)
    try:
        enc = resolve_encoder(codec, options.get("accel", "software"))
    except ValueError:
        enc = "?"
    target = format_bitrate(bitrate_to_bps(options.get("bitrate")))
    if not running:
        bitrate = f"{target} target (stream not running)" if target else "stream not running"
    elif live_out is None:
        bitrate = f"{target} target (live stats disabled)" if target else "live stats disabled"
    elif not live_out.get("measured"):
        bitrate = (f"{target} target (not measurable on this platform)" if target
                   else "not measurable on this platform")
    elif live_out.get("bitrate") and target and not live_out.get("stalled"):
        bitrate = f"{live_out['bitrate']} (target {target})"
    else:
        bitrate = live_out.get("bitrate")
    if options.get("framerate"):
        framerate = f"{options['framerate']} fps"
    elif has_video:
        framerate = (live_out or {}).get("framerate") or src.get("framerate")
    else:
        framerate = "30 fps"               # _spectrum_graph default
    if size:
        resolution = f"{size[0]}x{size[1]}"
    elif has_video:
        resolution = src.get("resolution")
    else:
        resolution = "1280x720"            # _spectrum_graph default
    return {"resolution": resolution, "bitrate": bitrate,
            "framerate": framerate, "codec": f"{codec.upper()} ({enc})"}
def _yt_config(url, name):
    """-> (name, meta) for a YouTube URL; meta is None for plain URLs."""
    if not ytdlp.is_supported_url(url):
        return name, None
    info = ytdlp.probe(url)                      # raises ValueError on failure
    meta = {"source": "youtube", "id": info["id"], "title": info["title"],
            "is_live": info["is_live"], "duration": info["duration"],
            "fps": info["fps"], "media": info["media"]}
    if not name:
        name = ytdlp.safe_title(info["title"], f"youtube-{info['id']}")
    return name, meta
class TranscodeManager:
    def __init__(self):
        self.lock = threading.RLock()
        self.processes = {}
        self._live_stats = {}
        self._media_cache = {}
        self.processes = {}
        self._helpers = {}
        self._probe_lock = threading.Lock()
        self._probe_jobs = set()
        self._job_slots = threading.Semaphore(config.MAX_CONCURRENT_JOBS)
        self._thumb_lock = threading.Lock()
        self._thumb_jobs = set()
        self.data = self._load()
        self._recover()
    # ----------------------------------------------------------------- store
    def _load(self):
        if os.path.isfile(config.DB_FILE):
            try:
                with open(config.DB_FILE) as fh:
                    data = json.load(fh)
                data.setdefault("streams", {})
                data.setdefault("jobs", {})
                return data
            except Exception:
                log.warning("Could not read %s, starting fresh", config.DB_FILE)
        return {"streams": {}, "jobs": {}}
    def _fail_job(self, jid, message):
        with self.lock:
            job = self.data["jobs"].get(jid)
            if job and job["status"] != "canceled":
                job["status"] = "failed"
                job["error"] = message
                job["phase"] = None
                job["finished_at"] = _now()
                self._persist()

    def create_mosaic(self, payload, input_list):
        cfg = _validated_mosaic_config(payload, input_list)
        sid = uuid.uuid4().hex[:12]
        stream = {
            "id": sid, **cfg, "overlays": [],
            "status": "stopped", "created_at": _now(), "updated_at": None,
            "last_started": None, "last_exit": None, "interpolated": False,
            "source_kind": "mosaic", "yt": None, "_yt": None, 
            "input_has_video": True, "input_has_audio": False,
            "input_audio_channels": None, "input_audio_layout": None,
            "latitude": None, "longitude": None,
        }
        with self.lock:
            self.data["streams"][sid] = stream
            self._persist()
        if _truthy(payload.get("autostart", "")):
            try:
                self.start_stream(sid)
            except Exception as exc:                 # noqa: BLE001
                stream["_start_error"] = str(exc)
        return stream

    def _persist(self):
        tmp = config.DB_FILE + ".tmp"
        with open(tmp, "w") as fh:
            json.dump(self.data, fh, indent=2, default=str)
        os.replace(tmp, config.DB_FILE)
    def _recover(self):
        for stream in self.data["streams"].values():
            stream["status"] = "stopped"
            stream.setdefault("input_has_video", True)
            stream.setdefault("input_has_audio", True)
            stream.setdefault("latitude", None)
            stream.setdefault("longitude", None)
            stream.setdefault("input_audio_channels", None)
            stream.setdefault("input_audio_layout", None)
            opt = stream.get("options") or {}
            opt.setdefault("audio_channels", "stereo")
            opt.setdefault("audio", default_audio(opt.get("codec", "h264"),
                                                  stream.get("output_format", "hls")))
            legacy = stream.pop("overlay", None)
            legacy_path = stream.pop("_overlay_path", None)
            if legacy and legacy_path and not stream.get("overlays"):
                stream["overlays"] = [{
                    "id": "img1", "type": "image",
                    "x": legacy.get("x", 0.03), "y": legacy.get("y", 0.03),
                    "w": legacy.get("w", 0.22), "h": legacy.get("h", 0.14),
                    "file": os.path.basename(legacy_path),
                    "filename": legacy.get("filename"),
                }]
            stream.setdefault("overlays", [])
        for job in self.data["jobs"].values():
            job.setdefault("input_has_video", True)
            job.setdefault("media_type", "video")
            opt = job.get("options") or {}
            if job["media_type"] != "image":
                opt.setdefault("audio", default_audio(opt.get("codec", "h264"),
                                                      job.get("container", "mp4")))
                opt.setdefault("audio_channels", "stereo")
            if job.get("status") in ("queued", "running"):
                job["status"] = "failed"
                job["error"] = "Interrupted by application restart"
                job["finished_at"] = _now()
        self._persist()
    # --------------------------------------------------------- serialization
    def public_stream(self, stream, base_url):
        data = {k: v for k, v in stream.items() if not k.startswith("_")}
        proc = self.processes.get(stream["id"])
        if proc is not None and proc.poll() is None:
            data["status"] = "running"
        elif data["status"] == "running":
            data["status"] = "stopped"
        data["playback_url"] = stream_playback_url(stream, base_url)
        base = base_url.rstrip("/")
        data["overlays"] = [
            dict(o, url=f"{base}/api/streams/{stream['id']}/overlay/{o['id']}")
            if o.get("type") == "image" else dict(o)
            for o in (stream.get("overlays") or [])
        ]
        opt = stream["options"]
        try:
            c = opt["codec"]
            data["encoder"] = c if c in ("copy", "none") else \
                resolve_encoder(c, opt.get("accel", "software"))
        except ValueError:
            data["encoder"] = "?"
        return data
    def public_job(self, job):
        return {k: v for k, v in job.items() if not k.startswith("_")}
    def list_streams(self, base_url):
        with self.lock:
            items = list(self.data["streams"].values())
        items.sort(key=lambda s: s["created_at"], reverse=True)
        return [self.public_stream(s, base_url) for s in items]
    def list_jobs(self):
        with self.lock:
            items = [self.public_job(j) for j in self.data["jobs"].values()]
        items.sort(key=lambda j: j["created_at"], reverse=True)
        return items
    
    # ------------------------------------------------------------- processes
    def _terminate(self, key, timeout=10, sig=None):
        proc = self.processes.get(key)
        if proc and proc.poll() is None:
            try:
                proc.send_signal(sig) if sig else proc.terminate()
            except Exception:
                pass
            try:
                proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                proc.kill()
        self._kill_helper(key)
    def _kill_helper(self, key):
        helper = self._helpers.pop(key, None)
        if not helper:
            return
        try:
            if helper.poll() is None:
                helper.terminate()
                try:
                    helper.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    helper.kill()
            if helper.stdout:
                helper.stdout.close()
        except Exception:
            pass
    def get_log(self, kind, ident):
        path = os.path.join(config.LOG_DIR, f"{kind}_{ident}.log")
        if not os.path.isfile(path):
            return "(no log available yet)"
        with open(path, "r", errors="replace") as fh:
            return "".join(fh.readlines()[-400:])
    # --------------------------------------------------------------- overlays
    def _store_overlays(self, sid, parsed, files, existing):
        """Save uploaded images / reuse stored ones -> final overlay list."""
        old = {o["id"]: o for o in (existing or []) if o.get("type") == "image"}
        stored, written = [], []
        try:
            for ov in parsed:
                if ov["type"] == "image":
                    fs = files.get("overlay_file_" + ov["id"]) if files is not None else None
                    if fs is not None and fs.filename:
                        safe = secure_filename(fs.filename)
                        ext = os.path.splitext(safe)[1].lower()
                        if ext not in _OVERLAY_EXT:
                            raise ValueError("Overlay must be a PNG, JPEG, WebP or BMP image")
                        for f in glob.glob(os.path.join(config.OVERLAY_DIR, f"{sid}_{ov['id']}.*")):
                            _safe_remove(f)
                        name = f"{sid}_{ov['id']}{ext}"
                        fs.save(os.path.join(config.OVERLAY_DIR, name))
                        written.append(name)
                        ov["file"], ov["filename"] = name, safe
                    else:
                        prev = old.get(ov["id"])
                        if not prev or not os.path.isfile(
                                os.path.join(config.OVERLAY_DIR, prev.get("file") or "")):
                            raise ValueError("An image overlay has no image file")
                        ov["file"], ov["filename"] = prev["file"], prev.get("filename")
                stored.append(ov)
        except Exception:
            for name in written:
                _safe_remove(os.path.join(config.OVERLAY_DIR, name))
            raise
        return stored

    def _prune_overlay_files(self, sid, overlays):
        keep = {o["file"] for o in overlays if o.get("type") == "image" and o.get("file")}
        for pattern in (f"{sid}_*", f"{sid}.*"):
            for f in glob.glob(os.path.join(config.OVERLAY_DIR, pattern)):
                if os.path.basename(f) not in keep:
                    _safe_remove(f)
    def get_overlay_path(self, sid, oid=None):
        with self.lock:
            stream = self.data["streams"].get(sid)
            if not stream:
                raise KeyError("Stream not found")
            images = [o for o in (stream.get("overlays") or []) if o.get("type") == "image"]
        if oid is not None:
            images = [o for o in images if o["id"] == oid]
        if not images or not images[0].get("file"):
            raise ValueError("No overlay image")
        path = os.path.join(config.OVERLAY_DIR, images[0]["file"])
        if not os.path.isfile(path):
            raise ValueError("No overlay image")
        return path
    
    # --------------------------------------------------------------- thumbnails
    def _thumbnail_source(self, stream):
        fmt = stream["output_format"]
        directory = os.path.join(config.STREAM_DIR, stream["id"])
        if fmt == "hls":
            path = os.path.join(directory, "index.m3u8")
            return (path, True) if os.path.isfile(path) else (None, False)
        if fmt == "dash":
            path = os.path.join(directory, "index.mpd")
            return (path, True) if os.path.isfile(path) else (None, False)
        if stream.get("source_kind") == "youtube":
            return (None, False)        # the page URL is not readable by ffmpeg
        return (stream["input_url"], False)
    def _generate_thumbnail(self, sid):
        try:
            with self.lock:
                stream = self.data["streams"].get(sid)
            if not stream:
                return
            source, local = self._thumbnail_source(stream)
            if not source:
                return
            out_path = os.path.join(config.THUMBNAIL_DIR, f"{sid}.jpg")
            tmp = out_path + ".tmp.jpg"
            cmd = build_thumbnail_command(source, tmp, local=local)
            try:
                rc = subprocess.run(cmd, capture_output=True, timeout=20).returncode
            except Exception:
                rc = -1
            if rc == 0 and os.path.isfile(tmp) and os.path.getsize(tmp) > 0:
                os.replace(tmp, out_path)
            else:
                _safe_remove(tmp)
        finally:
            with self._thumb_lock:
                self._thumb_jobs.discard(sid)
    def get_thumbnail(self, sid):
        with self.lock:
            stream = self.data["streams"].get(sid)
            if not stream:
                raise KeyError("Stream not found")
        out_path = os.path.join(config.THUMBNAIL_DIR, f"{sid}.jpg")
        proc = self.processes.get(sid)
        running = proc is not None and proc.poll() is None
        exists = os.path.isfile(out_path)
        fresh = exists and (time.time() - os.path.getmtime(out_path) < config.THUMBNAIL_MAX_AGE)
        if running and not fresh:
            claim = False
            with self._thumb_lock:
                if sid not in self._thumb_jobs:
                    self._thumb_jobs.add(sid)
                    claim = True
            if claim:
                if exists:
                    threading.Thread(target=self._generate_thumbnail,
                                     args=(sid,), daemon=True).start()
                else:
                    self._generate_thumbnail(sid)
        if os.path.isfile(out_path):
            return out_path
        raise ValueError("No thumbnail available")
    # ----------------------------------------------------------- live streams
    def create_stream(self, payload, files=None):
        cfg = _validated_stream_config(payload)
        cfg["name"], yt = _yt_config(cfg["input_url"], cfg["name"])
        probe = _probe_input(cfg["input_url"], yt)
        has_video = probe["has_video"]
        cfg["options"] = resolve_input_codec(cfg["options"], has_video)
        _validate_resolved(cfg["options"])
        options = cfg["options"]
        sid = uuid.uuid4().hex[:12]
        parsed = _parse_overlays(payload.get("overlays"))
        overlays = []
        if parsed:
            _require_overlay_capable(options, has_video)
            _require_text_overlays(parsed)
            overlays = self._store_overlays(sid, parsed, files, [])
        stream = {
            "id": sid, **cfg, "overlays": overlays,
            "status": "stopped", "created_at": _now(), "updated_at": None,
            "last_started": None, "last_exit": None, "interpolated": False,
            "source_kind": "youtube" if yt else "url",
            "yt": {"title": yt["title"], "is_live": yt["is_live"]} if yt else None,
            "_yt": yt,
            "input_has_video": has_video,
            "input_has_audio": probe["has_audio"],
            "input_audio_channels": probe.get("audio_channels"),
            "input_audio_layout": probe.get("audio_layout"),
        }
        with self.lock:
            self.data["streams"][sid] = stream
            self._persist()
        if _truthy(payload.get("autostart", "")):
            try:
                self.start_stream(sid)
            except Exception as exc:                 # noqa: BLE001
                stream["_start_error"] = str(exc)
        return stream
    def get_stream(self, sid, base_url):
        with self.lock:
            stream = self.data["streams"].get(sid)
            if not stream:
                raise KeyError("Stream not found")
        return self.public_stream(stream, base_url)
    def update_stream(self, sid, payload, files=None):
        with self.lock:
            existing = self.data["streams"].get(sid)
            if not existing:
                raise KeyError("Stream not found")
            old_overlays = list(existing.get("overlays") or [])
        cfg = _validated_stream_config(payload)
        cfg["name"], yt = _yt_config(cfg["input_url"], cfg["name"])
        probe = _probe_input(cfg["input_url"], yt)
        has_video = probe["has_video"]
        cfg["options"] = resolve_input_codec(cfg["options"], has_video)
        _validate_resolved(cfg["options"])
        options = cfg["options"]
        if "overlays" in payload:                    # the edit form always sends the full list
            parsed = _parse_overlays(payload.get("overlays"))
            if parsed:
                _require_overlay_capable(options, has_video)
                _require_text_overlays(parsed)
            new_overlays = self._store_overlays(sid, parsed, files, old_overlays)
        else:                                        # API clients that omit it keep what exists
            new_overlays = old_overlays
            if new_overlays:
                _require_overlay_capable(options, has_video)
        was_running = sid in self.processes and self.processes[sid].poll() is None
        if was_running:
            self._terminate(sid)
            self.processes.pop(sid, None)
        shutil.rmtree(os.path.join(config.STREAM_DIR, sid), ignore_errors=True)
        with self.lock:
            stream = self.data["streams"].get(sid)
            if not stream:
                raise KeyError("Stream not found")
            stream.update(cfg)
            stream["source_kind"] = "youtube" if yt else "url"
            stream["yt"] = {"title": yt["title"], "is_live": yt["is_live"]} if yt else None
            stream["_yt"] = yt
            stream["overlays"] = new_overlays
            stream.pop("overlay", None)
            stream.pop("_overlay_path", None)
            stream["input_has_video"] = has_video
            stream["status"] = "stopped"
            stream["updated_at"] = _now()
            stream["interpolated"] = False
            stream["last_exit"] = None
            stream["input_has_audio"] = probe["has_audio"]
            stream.pop("_start_error", None)
            self._persist()
        self._prune_overlay_files(sid, new_overlays)
        if was_running or _truthy(payload.get("autostart", "")):
            try:
                self.start_stream(sid)
            except Exception as exc:                 # noqa: BLE001
                stream["_start_error"] = str(exc)
        return stream
    def start_stream(self, sid):
        with self.lock:
            stream = self.data["streams"].get(sid)
            if not stream:
                raise KeyError("Stream not found")
            existing = self.processes.get(sid)
            if existing is not None and existing.poll() is None:
                return stream
            options = dict(stream["options"])
            input_url = stream["input_url"]
        # motion interpolation needs to know the real source frame rate
        yt = stream.get("_yt")
        input_url = stream["input_url"]
        if yt:                                  # refresh (URLs/live status expire)
            try:
                yt = _yt_config(input_url, stream["name"])[1] or yt
            except ValueError as exc:
                raise RuntimeError(str(exc))
            with self.lock:
                stream["_yt"] = yt
                stream["yt"] = {"title": yt["title"], "is_live": yt["is_live"]}
        src_fps = None
        if options.get("interpolate"):
            src_fps = (yt or {}).get("fps") or probe_framerate(input_url)
        interpolated = use_interpolation(options, src_fps)
        with self.lock:
            stream = self.data["streams"].get(sid)
            if not stream:
                raise KeyError("Stream not found")
            existing = self.processes.get(sid)
            if existing is not None and existing.poll() is None:
                return stream
            stats = None
            if config.LIVE_STATS:
                encoding = stream["options"]["codec"] not in ("copy", "none")
                stats = LiveStats(config.LIVE_STATS_WINDOW,
                                  output_measured=encoding and _VSTATS_SUPPORTED)
            vr = vw = None
            if stats is not None and stats.output_measured:
                vr, vw = os.pipe()
            lf = None
            helper = None
            try:
                log_path = os.path.join(config.LOG_DIR, f"stream_{sid}.log")
                lf = open(log_path, "wb")
                ff_input = input_url
                stdin = subprocess.DEVNULL
                if yt:
                    helper = ytdlp.spawn_pipe(input_url, yt["is_live"], stderr=lf)
                    ytdlp.check_alive(helper)
                    ff_input, stdin = "pipe:0", helper.stdout
                if stream.get("kind") == "mosaic":
                    cmd = build_mosaic_command(
                        stream, vstats_path=f"/dev/fd/{vw}" if vw is not None else None)
                else:
                    cmd = build_live_command(
                        stream, input_stats=stats is not None,
                        vstats_path=f"/dev/fd/{vw}" if vw is not None else None,
                        src_fps=src_fps, input_url=ff_input)
                lf.write((" ".join(cmd) + "\n\n").encode())
                lf.flush()
                proc = subprocess.Popen(
                    cmd, stdin=stdin,
                    stdout=subprocess.PIPE if stats is not None else subprocess.DEVNULL,
                    stderr=lf, pass_fds=(vw,) if vw is not None else ())
            except Exception:
                if helper:
                    helper.kill()
                if lf:
                    lf.close()
                if vr is not None:
                    os.close(vr)
                raise
            finally:
                if vw is not None:
                    os.close(vw)
            if helper:
                self._helpers[sid] = helper
                helper.stdout.close()          # ffmpeg owns the read end now
            self.processes[sid] = proc
            if stats is not None:
                self._live_stats[sid] = stats
            else:
                self._live_stats.pop(sid, None)
            stream["status"] = "running"
            stream["interpolated"] = interpolated
            stream["last_started"] = _now()
            stream["last_exit"] = None
            self._persist()
        if stats is not None:
            _spawn_reader(proc.stdout, stats.feed_input)
            if vr is not None:
                _spawn_reader(os.fdopen(vr, "rb"), stats.feed_vstats)
        threading.Thread(target=self._monitor_stream,
                         args=(sid, proc, lf, stats), daemon=True).start()
        try:
            from .metrics import metrics_service
            metrics_service.sample_stream_soon(sid)
        except Exception:
            log.debug("could not schedule early metric sample", exc_info=True)
        return stream
    def _monitor_stream(self, sid, proc, lf, stats):
        proc.wait()
        self._kill_helper(sid)
        try:
            lf.close()
        except Exception:
            pass
        with self.lock:
            # only touch state if this process is still the stream's current one
            # (an edit/restart may already have started a new process)
            current = self.processes.get(sid) is proc
            if current:
                self.processes.pop(sid, None)
            if self._live_stats.get(sid) is stats:
                self._live_stats.pop(sid, None)
            stream = self.data["streams"].get(sid)
            if current and stream and stream["status"] == "running":
                clean = proc.returncode in (0, 255, -2, -9, -15)
                stream["status"] = "stopped" if clean else "error"
                stream["last_exit"] = proc.returncode
                self._persist()
    def stop_stream(self, sid):
        with self.lock:
            stream = self.data["streams"].get(sid)
            if not stream:
                raise KeyError("Stream not found")
        self._terminate(sid)
        with self.lock:
            stream = self.data["streams"].get(sid)
            if stream:
                stream["status"] = "stopped"
                self._persist()
        return stream
    def stop_job(self, jid):
        """Gracefully finish a live recording and keep the partial file."""
        with self.lock:
            job = self.data["jobs"].get(jid)
            if not job:
                raise KeyError("Job not found")
            if not job.get("live_capture") or job["status"] != "running":
                raise ValueError("This job is not a running live recording")
            job["_stopping"] = True
            job["phase"] = "finalizing"
            self._persist()
        self._kill_helper(jid)                  # stop the feed -> ffmpeg sees EOF
        proc = self.processes.get(jid)
        if proc and proc.poll() is None:
            try:
                proc.send_signal(signal.SIGINT)  # lets ffmpeg write the trailer
            except Exception:
                pass
        return job
    def delete_stream(self, sid):
        with self.lock:
            stream = self.data["streams"].pop(sid, None)
        if not stream:
            raise KeyError("Stream not found")
        self._terminate(sid)
        self.processes.pop(sid, None)
        self._kill_helper(sid)
        self._live_stats.pop(sid, None)
        self._media_cache.pop(sid, None)
        shutil.rmtree(os.path.join(config.STREAM_DIR, sid), ignore_errors=True)
        _safe_remove(os.path.join(config.LOG_DIR, f"stream_{sid}.log"))
        self._prune_overlay_files(sid, [])
        _safe_remove(os.path.join(config.THUMBNAIL_DIR, f"{sid}.jpg"))
        _safe_remove(os.path.join(config.THUMBNAIL_DIR, f"{sid}.jpg.tmp.jpg"))
        with self.lock:
            self._persist()
    # ------------------------------------------------------------- static jobs
    def create_job(self, payload, files=None, slide_files=None):
        files = [f for f in (files or []) if f and f.filename]
        slide_files = [f for f in (slide_files or []) if f and f.filename]
        source_type = payload.get("source_type", "upload")
        image_job = False
        if source_type == "upload" and any(archives.is_image(f.filename) for f in files):
            if len(files) > 1:
                raise ValueError("An image cannot be combined with other files. Use "
                                 "\u201cImage slideshow\u201d to make a video from several images.")
            image_job = True
        elif source_type == "url" and _is_image_url((payload.get("input_url") or "").strip()):
            image_job = True
        if image_job:
            image_fmt = (payload.get("image_format") or "png").lower()
            if image_fmt not in IMAGE_FORMATS:
                raise ValueError("Invalid image format")
            container = IMAGE_FORMATS[image_fmt]["ext"]
        else:
            container = payload.get("container", "mp4")
            if container not in CONTAINERS:
                raise ValueError("Invalid container")
        jid = uuid.uuid4().hex[:12]
        if source_type == "upload" and len(files) > 1:
            source_type = "concat"
        name = (payload.get("name") or "").strip()
        yt, input_ref, slides_dir, slide_seconds = None, None, None, None
        inputs, slide_names = [], []
        has_video = True
        cleanup = []
        try:
            if image_job:
                options = _clean_image_options(payload)
                if source_type == "url":
                    url = validate_input_url((payload.get("input_url") or "").strip(),
                                             live=False)
                    input_ref = url
                    source = {"type": "url", "name": url}
                else:
                    fs = files[0]
                    safe = secure_filename(fs.filename) or "input.img"
                    input_ref = os.path.join(config.UPLOAD_DIR, f"{jid}_{safe}")
                    cleanup.append(input_ref)
                    fs.save(input_ref)
                    source = {"type": "upload", "name": safe}
            elif source_type == "slideshow":
                if not slide_files:
                    raise ValueError("No images were provided")
                options = _clean_options({k: v for k, v in payload.items() if k != "framerate"})
                if options["codec"] in ("copy", "none"):
                    raise ValueError("A slideshow needs a re-encoding video codec")
                if options["codec"] == "auto":
                    options["codec"] = "h264"
                options["audio"] = "none"
                slide_seconds = _clean_slide_seconds(payload.get("framerate"))
                slides_dir = os.path.join(config.UPLOAD_DIR, f"{jid}_slides")
                cleanup.append(slides_dir)
                os.makedirs(slides_dir, exist_ok=True)
                slide_names = _collect_slides(slide_files, slides_dir)
                if not slide_names:
                    raise ValueError("No images were found in the upload")
                
                source = {"type": "slideshow", "name": f"{len(slide_names)} images"}
            elif source_type == "concat":
                if len(files) > config.MAX_CONCAT_VIDEOS:
                    raise ValueError(f"Too many files (limit is {config.MAX_CONCAT_VIDEOS})")
                options = _clean_options(payload)
                if options["codec"] == "copy":
                    raise ValueError("Copy (passthrough) cannot be used when joining videos")
                if options["codec"] == "none":
                    raise ValueError("Joining videos needs a video codec")
                if options["codec"] == "auto":
                    options["codec"] = "h264"
                if options["audio"] == "copy":
                    raise ValueError("Copy audio cannot be used when joining videos; "
                                     "choose an audio codec or None")
                for fs in files:
                    safe = secure_filename(fs.filename) or "input.bin"
                    path = os.path.join(config.UPLOAD_DIR, f"{jid}_{len(inputs):02d}_{safe}")
                    cleanup.append(path)
                    fs.save(path)
                    inputs.append(path)
                source = {"type": "concat", "name": f"{len(inputs)} videos"}
            elif source_type == "url":
                options = _clean_options(payload)
                url = validate_input_url((payload.get("input_url") or "").strip(), live=False)
                name, yt = _yt_config(url, name)
                input_ref = url
                source = {"type": "youtube" if yt else "url",
                          "name": (yt["title"] if yt else url)}
                has_video = _probe_input(url, yt)["has_video"]
                options = resolve_input_codec(options, has_video)
                _check_audio_only(options, has_video)
            else:
                options = _clean_options(payload)
                if not files:
                    raise ValueError("No file was uploaded")
                fs = files[0]
                safe = secure_filename(fs.filename) or "input.bin"
                input_ref = os.path.join(config.UPLOAD_DIR, f"{jid}_{safe}")
                cleanup.append(input_ref)
                fs.save(input_ref)
                source = {"type": "upload", "name": safe}
                has_video = _probe_input(input_ref, local=True)["has_video"]
                options = resolve_input_codec(options, has_video)
                _check_audio_only(options, has_video)
            if not image_job:
                _validate_resolved(options)
                _check_audio_channels(options)
                _check_container(options, container)
            _require_super_res(options)
        except (ValueError, KeyError):
            for path in cleanup:
                if path and os.path.isdir(path):
                    shutil.rmtree(path, ignore_errors=True)
                else:
                    _safe_remove(path)
            raise
        if not name:
            if source_type == "concat":
                first = os.path.splitext(secure_filename(files[0].filename))[0] or "videos"
                name = f"{first} + {len(files) - 1} more"[:64]
            elif source_type == "slideshow":
                name = f"Slideshow ({len(slide_names)} slides)"
            elif source_type == "url":
                name = source["name"][:64] or f"job-{jid}"
            else:
                name = os.path.splitext(source["name"])[0][:64] or f"job-{jid}"
        output_path = os.path.join(config.OUTPUT_DIR, f"{jid}.{container}")
        live_capture = bool(yt and yt["is_live"])
        if image_job:
            encoder = IMAGE_FORMATS[options["image_format"]]["args"][1]
        elif options["codec"] in ("copy", "none"):
            encoder = options["codec"]
        else:
            encoder = resolve_encoder(options["codec"], options.get("accel", "software"))
        job = {
            "id": jid, "name": name, "source": source, "options": options,
            "container": container, "status": "queued", "progress": 0.0,
            "phase": "download" if yt and not live_capture else
                     ("record" if live_capture else "transcode"),
            "live_capture": live_capture, "interpolated": False,
            "input_has_video": has_video, "slide_seconds": slide_seconds,
            "speed": None, "duration": None, "output_size": None, "error": None,
            "encoder": encoder,
            "media_type": "image" if image_job else "video",
            "created_at": _now(), "started_at": None, "finished_at": None,
            "_input": input_ref, "_inputs": inputs or None,
            "_slides_dir": slides_dir, "_output": output_path, "_yt": yt,
            "_tmp_input": False,
        }
        with self.lock:
            self.data["jobs"][jid] = job
            self._persist()
        threading.Thread(target=self._run_job, args=(jid,), daemon=True).start()
        return job
    def _run_job(self, jid):
        with self._job_slots:
            with self.lock:
                job = self.data["jobs"].get(jid)
                if not job or job["status"] == "canceled":
                    return
                input_ref, output_path = job["_input"], job["_output"]
                options, yt = job["options"], job.get("_yt")
                live_capture = job.get("live_capture")
            log_path = os.path.join(config.LOG_DIR, f"job_{jid}.log")
            # ---------------------------------------------- yt-dlp VOD download
            if yt and not live_capture:
                with self.lock:
                    j = self.data["jobs"].get(jid)
                    if not j or j["status"] == "canceled":
                        return
                    j["status"] = "running"
                    j["phase"] = "download"
                    j["started_at"] = _now()
                    self._persist()
                def on_pct(pct):
                    with self.lock:
                        j = self.data["jobs"].get(jid)
                        if j:
                            j["progress"] = round(min(99.9, pct), 1)
                try:
                    with open(log_path, "a") as lf:
                        path = ytdlp.download(
                            input_ref,
                            os.path.join(config.UPLOAD_DIR, f"{jid}_yt.%(ext)s"),
                            progress_cb=on_pct, stderr=lf)
                except Exception as exc:
                    self._fail_job(jid, f"Download failed: {exc}")
                    return
                with self.lock:
                    j = self.data["jobs"].get(jid)
                    if not j or j["status"] == "canceled":
                        _safe_remove(path)
                        return
                    j["_input"] = input_ref = path
                    j["_tmp_input"] = True
                    j["progress"] = 0.0
                    j["phase"] = "transcode"
                    self._persist()
            # ------------------------------------------------------- transcode
            with self.lock:
                job = self.data["jobs"].get(jid)
                if not job or job["status"] == "canceled":
                    return
                stype = job["source"]["type"]
                job_inputs = list(job.get("_inputs") or [])
                slides_dir = job.get("_slides_dir")
                stype = job["source"]["type"]
                is_image = job.get("media_type") == "image"
                slide_seconds = job.get("slide_seconds") or _SLIDE_DEFAULT_SECONDS
                input_has_video = job.get("input_has_video", True)
            interpolated = False
            duration = None
            try:
                if is_image:
                    cmd = build_image_command(input_ref, output_path, options)
                elif stype == "concat":
                    probes = [probe_media_basic(p, local=True) for p in job_inputs]
                    missing = [os.path.basename(p) for p, pr in zip(job_inputs, probes)
                               if not pr.get("has_video")]
                    if missing:
                        self._fail_job(jid, "No video track in: " + ", ".join(missing))
                        return
                    duration = sum(pr.get("duration") or 0.0 for pr in probes) or None
                    cmd = build_concat_command(job_inputs, probes, output_path, options)
                elif stype == "slideshow":
                    names = sorted(f for f in os.listdir(slides_dir)
                                   if f.startswith("slide_")) \
                        if slides_dir and os.path.isdir(slides_dir) else []
                    if not names:
                        self._fail_job(jid, "Slideshow images are missing")
                        return
                    paths = [os.path.join(slides_dir, n) for n in names]
                    size = slideshow_size(options, paths[0])
                    duration = len(paths) * slide_seconds
                    cmd = build_slideshow_command(paths, output_path, options,
                                                  size, slide_seconds)
                else:
                    duration = None if live_capture else probe_duration(input_ref)
                    src_ch = src_layout = None
                    if not live_capture:
                        binfo = probe_media_basic(input_ref, local=True)
                        src_ch = binfo.get("audio_channels")
                        src_layout = binfo.get("audio_layout")
                    src_fps = None
                    if options.get("interpolate"):
                        src_fps = ((yt or {}).get("fps") if live_capture else None) \
                                  or probe_framerate(input_ref)
                    interpolated = use_interpolation(options, src_fps)
                    ff_input = "pipe:0" if live_capture else input_ref
                    cmd = build_static_command(ff_input, output_path, options,
                                               src_fps=src_fps, has_video=input_has_video,
                                               source_channels=src_ch,
                                               source_layout=src_layout)
            except ValueError as exc:
                self._fail_job(jid, str(exc))
                return
            with self.lock:
                job = self.data["jobs"].get(jid)
                if not job or job["status"] == "canceled":
                    return
                job["duration"] = duration
                job["interpolated"] = interpolated
                job["status"] = "running"
                job["phase"] = "record" if live_capture else "transcode"
                job["started_at"] = job["started_at"] or _now()
                self._persist()
            ret = -1
            helper = None
            try:
                with open(log_path, "a") as lf:
                    lf.write(" ".join(cmd) + "\n\n")
                    lf.flush()
                    stdin = subprocess.DEVNULL
                    if live_capture:
                        helper = ytdlp.spawn_pipe(input_ref, True, stderr=lf)
                        ytdlp.check_alive(helper)
                        self._helpers[jid] = helper
                        stdin = helper.stdout
                    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=lf,
                                            stdin=stdin, text=True, bufsize=1)
                    if helper:
                        helper.stdout.close()
                    self.processes[jid] = proc
                    for line in proc.stdout:
                        line = line.strip()
                        if "=" not in line:
                            continue
                        key, value = line.split("=", 1)
                        if key == "out_time" and duration:
                            secs = _parse_out_time(value)
                            if secs is not None:
                                with self.lock:
                                    j = self.data["jobs"].get(jid)
                                    if j:
                                        j["progress"] = round(
                                            max(0.0, min(99.9, secs / duration * 100)), 1)
                        elif key == "speed":
                            with self.lock:
                                j = self.data["jobs"].get(jid)
                                if j:
                                    j["speed"] = value
                        elif key == "progress" and value == "end":
                            break
                    ret = proc.wait()
            except Exception:
                log.exception("Transcode job %s crashed", jid)
            finally:
                self.processes.pop(jid, None)
                self._kill_helper(jid)
            with self.lock:
                job = self.data["jobs"].get(jid)
                if not job:
                    return
                stopping = job.pop("_stopping", False)
                if job["status"] == "canceled":
                    pass
                elif (ret == 0 or (stopping and ret in (255, -2))) and os.path.isfile(output_path):
                    job["status"] = "completed"
                    job["progress"] = 100.0
                    job["output_size"] = os.path.getsize(output_path)
                else:
                    job["status"] = "failed"
                    job["error"] = f"ffmpeg exited with code {ret}"
                job["phase"] = None
                job["finished_at"] = _now()
                self._persist()
    def cancel_job(self, jid):
        with self.lock:
            job = self.data["jobs"].get(jid)
            if not job:
                raise KeyError("Job not found")
            if job["status"] not in ("queued", "running"):
                raise ValueError("Job is not running")
            job["status"] = "canceled"
            job["finished_at"] = _now()
            output_path = job.get("_output")
            self._persist()
        self._terminate(jid)
        self._kill_helper(jid)
        _safe_remove(output_path)
        return job
    def delete_job(self, jid):
        with self.lock:
            job = self.data["jobs"].get(jid)
            if not job:
                raise KeyError("Job not found")
            if job["status"] in ("queued", "running"):
                job["status"] = "canceled"
            self.data["jobs"].pop(jid, None)
            input_ref = job.get("_input")
            inputs = list(job.get("_inputs") or [])
            slides_dir = job.get("_slides_dir")
            output_path = job.get("_output")
            stype = job.get("source", {}).get("type")
            is_upload = stype in ("upload", "concat") or job.get("_tmp_input")
            self._persist()
        self._terminate(jid)
        self.processes.pop(jid, None)
        self._kill_helper(jid)
        if is_upload and input_ref:
            _safe_remove(input_ref)
        for path in inputs:
            _safe_remove(path)
        if slides_dir:
            shutil.rmtree(slides_dir, ignore_errors=True)
        _safe_remove(output_path)
        _safe_remove(os.path.join(config.LOG_DIR, f"job_{jid}.log"))
    def get_output(self, jid):
        with self.lock:
            job = self.data["jobs"].get(jid)
            if not job:
                raise KeyError("Job not found")
            if job["status"] != "completed":
                raise ValueError("Output is not ready")
            output_path = job.get("_output")
            name = job.get("name") or jid
            container = job.get("container", "mp4")
        if not output_path or not os.path.isfile(output_path):
            raise ValueError("Output file is missing")
        return output_path, re.sub(r"[^\w.\-]+", "_", name) + f".{container}"
    # ------------------------------------------------------------- media info
    def _probe_async(self, sid, url):
        with self._probe_lock:
            if sid in self._probe_jobs:
                return
            self._probe_jobs.add(sid)
        def run():
            try:
                result = (ytdlp.probe_media(url) if ytdlp.is_supported_url(url)
                          else probe_stream_media(url))
                with self.lock:
                    if sid in self.data["streams"]:
                        self._media_cache[sid] = (time.time(), url, result)
            finally:
                with self._probe_lock:
                    self._probe_jobs.discard(sid)
        threading.Thread(target=run, daemon=True).start()
    def _probed_input(self, sid, url):
        cached = self._media_cache.get(sid)
        valid = bool(cached) and cached[1] == url
        if not valid or time.time() - cached[0] >= config.MEDIA_PROBE_MAX_AGE:
            self._probe_async(sid, url)
        with self._probe_lock:
            probing = sid in self._probe_jobs
        return (dict(cached[2]) if valid else {}), probing
    def stream_mediainfo(self, sid):
        with self.lock:
            stream = self.data["streams"].get(sid)
            if not stream:
                raise KeyError("Stream not found")
            url = stream["input_url"]
            options = dict(stream["options"])
            overlay = bool(stream.get("overlays"))
            fmt = stream["output_format"]
            has_video = stream.get("input_has_video", True)
            has_audio = stream.get("input_has_audio", True)
            is_mosaic = stream.get("kind") == "mosaic"
            mosaic_inputs = len(stream.get("inputs") or [])
            grid = (stream.get("grid_cols"), stream.get("grid_rows"))
            proc = self.processes.get(sid)
            running = proc is not None and proc.poll() is None
            stats = self._live_stats.get(sid) if running else None
        if is_mosaic:
            live_out = stats.snapshot()["output"] if stats is not None else None
            placeholder = "measuring\u2026" if stats is not None else "\u2014"
            out = _output_media(options, {}, live_out, running, has_video=True)
            def mpair(k):
                return {"input": f"{mosaic_inputs} sources",
                        "output": out.get(k) or placeholder}
            return {
                "resolution": mpair("resolution"),
                "bitrate": {"input": "\u2014", "output": out.get("bitrate") or placeholder},
                "framerate": mpair("framerate"),
                "codec": {"input": "\u2014", "output": out.get("codec") or placeholder},
                "audio_codec": {"input": "\u2014", "output": "none"},
                "overlay": False, "container": fmt,
                "running": running, "live": stats is not None, "audio_only": False,
                "note": f"Mosaic of {mosaic_inputs} sources in a "
                        f"{grid[0]}\u00d7{grid[1]} grid.",
            }
        if stats is not None:
            snap = stats.snapshot()
            src = dict(snap["input"])
            live_out = snap["output"]
            cached = self._media_cache.get(sid)
            if cached and cached[1] == url:
                for k, v in cached[2].items():
                    if k not in ("bitrate", "audio_bitrate") and not src.get(k):
                        src[k] = v
            placeholder = "measuring\u2026"
            note = (f"Live values measured from the running ffmpeg process over the "
                    f"last {config.LIVE_STATS_WINDOW:g} s of media.")
        else:
            src, probing = self._probed_input(sid, url)
            live_out = None
            placeholder = "probing source\u2026" if probing else "unknown"
            note = ("Live statistics are disabled (LIVE_STATS=0); input values are "
                    "probed directly from the source." if running else
                    "Stream is stopped \u2014 input values are probed directly from the source.")
        out = _output_media(options, src, live_out, running, has_video)
        na = "N/A"
        def pair(k):
            return {"input": src.get(k) or placeholder, "output": out.get(k) or placeholder}
        resolution, bitrate = pair("resolution"), pair("bitrate")
        framerate, codec = pair("framerate"), pair("codec")
        if not has_video:
            resolution["input"] = framerate["input"] = codec["input"] = na
            bitrate["input"] = src.get("audio_bitrate") or placeholder
        audio_codec = {
            "input": na if not has_audio else (src.get("audio_codec") or placeholder),
            "output": _output_audio_label(options.get("audio"), src.get("audio_codec")),
        }
        return {
            "resolution": resolution,
            "bitrate": bitrate,
            "framerate": framerate,
            "codec": codec,
            "audio_codec": audio_codec,
            "overlay": overlay,
            "container": fmt,
            "running": running,
            "live": stats is not None,
            "audio_only": not has_video,
            "note": note,
        }
    def metrics_snapshot(self):
        """Lightweight snapshot of every *running* stream for the metrics
        collector. Returns plain dicts that are safe to use without the lock."""
        out = []
        with self.lock:
            for sid, stream in self.data["streams"].items():
                proc = self.processes.get(sid)
                if proc is None or proc.poll() is not None:
                    continue
                helper = self._helpers.get(sid)
                helper_pid = (helper.pid
                              if helper and helper.poll() is None else None)
                stats = self._live_stats.get(sid)
                options = dict(stream["options"])
                hardware = (options.get("codec") != "copy"
                            and options.get("accel", "software") != "software")
                try:
                    thumb_source = self._thumbnail_source(stream)
                except Exception:
                    thumb_source = (None, False)
                out.append({
                    "id": sid,
                    "name": stream.get("name") or sid,
                    "options": options,
                    "output_format": stream["output_format"],
                    "input_url": stream["input_url"],
                    "source_kind": stream.get("source_kind"),
                    "pid": proc.pid,
                    "helper_pid": helper_pid,
                    "hardware": hardware,
                    "stats": stats.snapshot() if stats is not None else None,
                    "thumb_source": thumb_source,
                })
        return out
manager = TranscodeManager()
