import os
BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
DATA_DIR = os.environ.get("DATA_DIR", os.path.join(BASE_DIR, "data"))
UPLOAD_DIR = os.path.join(DATA_DIR, "uploads")
OUTPUT_DIR = os.path.join(DATA_DIR, "outputs")
STREAM_DIR = os.path.join(DATA_DIR, "streams")
OVERLAY_DIR = os.path.join(DATA_DIR, "overlays")
THUMBNAIL_DIR = os.path.join(DATA_DIR, "thumbnails")
LOG_DIR = os.path.join(DATA_DIR, "logs")
MODEL_DIR = os.path.join(DATA_DIR, "models")
DB_FILE = os.path.join(DATA_DIR, "db.json")
FFMPEG = os.environ.get("FFMPEG_BIN", "ffmpeg")
FFPROBE = os.environ.get("FFPROBE_BIN", "ffprobe")
VAAPI_DEVICE = os.environ.get("VAAPI_DEVICE", "/dev/dri/renderD128")
MAX_UPLOAD_MB = int(os.environ.get("MAX_UPLOAD_MB", "20480"))
MAX_CONTENT_LENGTH = MAX_UPLOAD_MB * 1024 * 1024
MAX_CONCURRENT_JOBS = int(os.environ.get("MAX_CONCURRENT_JOBS", "2"))
THUMBNAIL_MAX_AGE = int(os.environ.get("THUMBNAIL_MAX_AGE", "25"))
LIVE_STATS = os.environ.get("LIVE_STATS", "1") == "1"
LIVE_STATS_WINDOW = float(os.environ.get("LIVE_STATS_WINDOW", "10"))
MEDIA_PROBE_MAX_AGE = int(os.environ.get("MEDIA_PROBE_MAX_AGE", "30"))
YTDLP = os.environ.get("YTDLP_BIN", "yt-dlp")
YTDLP_COOKIES = os.environ.get("YTDLP_COOKIES", "")          # optional cookies.txt
YTDLP_COOKIES_FROM_BROWSER = os.environ.get("YTDLP_COOKIES_FROM_BROWSER", "")
YTDLP_EXTRA_ARGS = os.environ.get("YTDLP_EXTRA_ARGS", "")    # free-form extra flags
# format selectors: VOD (merged) and live (single progressive/HLS rendition)
YTDLP_FORMAT = os.environ.get("YTDLP_FORMAT", "bv*+ba/b")
# live: prefer a pre-merged rendition, then fall back to video+audio / video-only
YTDLP_LIVE_FORMAT = os.environ.get(
    "YTDLP_LIVE_FORMAT", "b/bv*+ba/bestvideo+bestaudio/bv*/best")
YTDLP_TIMEOUT = int(os.environ.get("YTDLP_TIMEOUT", "90"))   # metadata probe timeout
METRICS_ENABLED = os.environ.get("METRICS_ENABLED", "1") == "1"
METRICS_INTERVAL = int(os.environ.get("METRICS_INTERVAL", "300"))        # seconds
METRICS_RETENTION_DAYS = int(os.environ.get("METRICS_RETENTION_DAYS", "30"))
MOTION_SAMPLE_FRAMES = int(os.environ.get("MOTION_SAMPLE_FRAMES", "8"))
INFLUXDB_URL = os.environ.get("INFLUXDB_URL", "http://influxdb:8086")
INFLUXDB_TOKEN = os.environ.get("INFLUXDB_TOKEN", "pywebtranscoder-token")
INFLUXDB_ORG = os.environ.get("INFLUXDB_ORG", "pywebtranscoder")
INFLUXDB_BUCKET = os.environ.get("INFLUXDB_BUCKET", "metrics")
SLIDESHOW_OUTPUT_FPS = int(os.environ.get("SLIDESHOW_OUTPUT_FPS", "25"))
MAX_SLIDESHOW_IMAGES = int(os.environ.get("MAX_SLIDESHOW_IMAGES", "500"))
MAX_CONCAT_VIDEOS = int(os.environ.get("MAX_CONCAT_VIDEOS", "50"))
MAX_ARCHIVE_EXTRACT_MB = int(os.environ.get("MAX_ARCHIVE_EXTRACT_MB", "4096"))
MAX_MOSAIC_CELLS = int(os.environ.get("MAX_MOSAIC_CELLS", "16"))
# Super Resolution (ffmpeg "sr" filter)
SR_MODEL = os.environ.get("SR_MODEL", os.path.join(MODEL_DIR, "srcnn.model"))
SR_BACKEND = os.environ.get("SR_BACKEND", "tensorflow")            # native | tensorflow
OVERLAY_FONT = os.environ.get("OVERLAY_FONT", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")
MAX_OVERLAYS = int(os.environ.get("MAX_OVERLAYS", "10"))
SR_EXTRA_OPTIONS = os.environ.get("SR_EXTRA_OPTIONS", "input=conv2d_1_input:output=conv2d_3/BiasAdd")      # e.g. "input=x:output=y"
for _d in (DATA_DIR, UPLOAD_DIR, OUTPUT_DIR, STREAM_DIR, OVERLAY_DIR,
           THUMBNAIL_DIR, LOG_DIR, MODEL_DIR):
    os.makedirs(_d, exist_ok=True)
