"""Metric collection and storage for the monitoring dashboard.
A background thread wakes up every ``METRICS_INTERVAL`` seconds, gathers system
and per-stream metrics and writes them to InfluxDB. The dashboard reads the
stored series back through the ``/api/metrics`` endpoints.
Optional dependencies (influxdb-client, psutil, opencv, pynvml) degrade
gracefully -- a missing library only removes the metrics that rely on it.
"""
import logging
import threading
import time
from datetime import datetime, timezone
from . import config
from . import gpu
from . import motion
from .ffmpeg_utils import probe_audio_bitrate
log = logging.getLogger("pywebtranscoder")
try:
    import psutil
except Exception:                       # pragma: no cover - optional
    psutil = None
try:
    from influxdb_client import InfluxDBClient, Point
    from influxdb_client.client.write_api import SYNCHRONOUS
except Exception:                       # pragma: no cover - optional
    InfluxDBClient = Point = SYNCHRONOUS = None
STREAM_MEASUREMENT = "stream"
SYSTEM_MEASUREMENT = "system"
# metric id -> (influx field, label, unit)
VIDEO_METRICS = {
    "input_video_bitrate":  ("input_video_bitrate",  "Input video bitrate",  "bps"),
    "output_video_bitrate": ("output_video_bitrate", "Output video bitrate", "bps"),
    "input_audio_bitrate":  ("input_audio_bitrate",  "Input audio bitrate",  "bps"),
    "output_audio_bitrate": ("output_audio_bitrate", "Output audio bitrate", "bps"),
    "input_framerate":      ("input_framerate",      "Input framerate",      "fps"),
    "output_framerate":     ("output_framerate",     "Output framerate",     "fps"),
    "cpu":                  ("cpu",                  "CPU utilization",      "%"),
    "memory":               ("memory",               "Memory utilization",   "%"),
    "gpu":                  ("gpu",                  "GPU utilization",      "%"),
    "motion":               ("motion",               "Video motion",         "%"),
}
SYSTEM_METRICS = {
    "cpu":     ("cpu",     "CPU utilization",    "%"),
    "memory":  ("memory",  "Memory utilization", "%"),
    "gpu":     ("gpu",     "GPU utilization",    "%"),
    "net_in":  ("net_in",  "Network in",         "bps"),
    "net_out": ("net_out", "Network out",        "bps"),
}
class MetricsUnavailable(RuntimeError):
    """Raised when InfluxDB cannot be reached for a query."""
def _put(fields, key, value):
    if value is None:
        return
    try:
        fields[key] = float(value)
    except (TypeError, ValueError):
        pass
def _escape(value):
    return str(value).replace("\\", "\\\\").replace('"', '\\"')
class MetricsService:
    def __init__(self):
        self._thread = None
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._client = None
        self._write_api = None
        self._query_api = None
        self._net_prev = None
        self._cpu_prev = None
        self._manager = None
    def _system_cpu_percent(self):
        if psutil is None:
            return None
        try:
            times = psutil.cpu_times()
        except Exception:
            return None
        prev, self._cpu_prev = self._cpu_prev, times
        if prev is None:
            return None
        def total(t):
            s = sum(t)
            s -= getattr(t, "guest", 0.0) or 0.0
            s -= getattr(t, "guest_nice", 0.0) or 0.0
            return s
        def busy(t):
            return total(t) - t.idle - (getattr(t, "iowait", 0.0) or 0.0)
        dt = total(times) - total(prev)
        if dt <= 0:
            return None
        return max(0.0, min(100.0, (busy(times) - busy(prev)) / dt * 100.0))
    # ------------------------------------------------------------ lifecycle
    def start(self, manager):
        self._manager = manager
        if not config.METRICS_ENABLED:
            log.info("Metrics collection disabled (METRICS_ENABLED=0)")
            return
        if InfluxDBClient is None:
            log.warning("influxdb-client not installed -- metrics disabled")
            return
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._loop, name="metrics",
                                        daemon=True)
        self._thread.start()
        log.info("Metrics collector started (every %s s)", config.METRICS_INTERVAL)
    def stop(self):
        self._stop.set()
    # ------------------------------------------------------------- influxdb
    def _ensure_client(self):
        if InfluxDBClient is None:
            return None
        with self._lock:
            if self._client is not None:
                return self._client
            try:
                client = InfluxDBClient(url=config.INFLUXDB_URL,
                                        token=config.INFLUXDB_TOKEN,
                                        org=config.INFLUXDB_ORG,
                                        timeout=15_000)
                self._write_api = client.write_api(write_options=SYNCHRONOUS)
                self._query_api = client.query_api()
                self._client = client
                self._ensure_bucket(client)
            except Exception as exc:
                log.warning("InfluxDB unavailable at %s: %s",
                            config.INFLUXDB_URL, exc)
                self._client = None
            return self._client
    def _ensure_bucket(self, client):
        try:
            api = client.buckets_api()
            if api.find_bucket_by_name(config.INFLUXDB_BUCKET):
                return
            secs = int(config.METRICS_RETENTION_DAYS) * 86400
            api.create_bucket(bucket_name=config.INFLUXDB_BUCKET,
                              org=config.INFLUXDB_ORG,
                              retention_rules=[{"type": "expire",
                                                "everySeconds": secs}])
            log.info("Created InfluxDB bucket '%s' (%s day retention)",
                     config.INFLUXDB_BUCKET, config.METRICS_RETENTION_DAYS)
        except Exception as exc:
            log.warning("Could not verify/create InfluxDB bucket: %s", exc)
    def _reset_client(self):
        with self._lock:
            self._client = None
    # ---------------------------------------------------------------- loop
    def _loop(self):
        self._stop.wait(5)
        while not self._stop.is_set():
            start = time.monotonic()
            try:
                self.collect_once()
            except Exception:
                log.exception("Metric collection failed")
            elapsed = time.monotonic() - start
            self._stop.wait(max(5.0, config.METRICS_INTERVAL - elapsed))
    # ----------------------------------------------------------- collection
    def collect_once(self):
        if self._ensure_client() is None:
            return
        ts = datetime.now(timezone.utc)
        points = self._system_points(ts) + self._stream_points(ts)
        if not points:
            return
        try:
            self._write_api.write(bucket=config.INFLUXDB_BUCKET,
                                  org=config.INFLUXDB_ORG, record=points)
        except Exception as exc:
            log.warning("InfluxDB write failed: %s", exc)
            self._reset_client()
    def _system_points(self, ts):
        fields = {}
        cpu = self._system_cpu_percent()
        if cpu is not None:
            fields["cpu"] = cpu
        if psutil is not None:
            try:
                fields["memory"] = float(psutil.virtual_memory().percent)
            except Exception:
                pass
            try:
                net = psutil.net_io_counters()
                now = time.monotonic()
                if self._net_prev:
                    dt = now - self._net_prev[0]
                    if dt > 0:
                        fields["net_in"] = max(
                            0.0, (net.bytes_recv - self._net_prev[2]) * 8.0 / dt)
                        fields["net_out"] = max(
                            0.0, (net.bytes_sent - self._net_prev[1]) * 8.0 / dt)
                self._net_prev = (now, net.bytes_sent, net.bytes_recv)
            except Exception:
                pass
        g = gpu.system_gpu()
        if g.get("utilization") is not None:
            fields["gpu"] = float(g["utilization"])
        if not fields:
            return []
        return [self._point(SYSTEM_MEASUREMENT, {}, fields, ts)]
    def _stream_points(self, ts):
        if self._manager is None:
            return []
        try:
            targets = self._manager.metrics_snapshot()
        except Exception:
            log.exception("metrics_snapshot failed")
            return []
        points = []
        for target in targets:
            try:
                fields = self._stream_fields(target)
            except Exception:
                log.exception("collecting stream %s failed", target.get("id"))
                continue
            if not fields:
                continue
            tags = {"stream_id": target["id"],
                    "stream_name": target.get("name") or target["id"]}
            points.append(self._point(STREAM_MEASUREMENT, tags, fields, ts))
        return points
    def _stream_fields(self, target):
        fields = {}
        snap = target.get("stats") or {}
        si, so = snap.get("input") or {}, snap.get("output") or {}
        _put(fields, "input_video_bitrate", si.get("bitrate_bps"))
        _put(fields, "output_video_bitrate", so.get("bitrate_bps"))
        _put(fields, "input_audio_bitrate", si.get("audio_bitrate_bps"))
        _put(fields, "input_framerate", si.get("fps"))
        _put(fields, "output_framerate", so.get("fps"))
        out_src, out_local = target.get("thumb_source") or (None, False)
        if out_src and out_local:           # local HLS/DASH playlist only
            _put(fields, "output_audio_bitrate", probe_audio_bitrate(out_src, local=True))
            _put(fields, "motion", motion.sample_motion(out_src, local=True))
        cpu, mem, pids = self._process_usage(target)
        _put(fields, "cpu", cpu)
        _put(fields, "memory", mem)
        if target.get("hardware"):
            g = gpu.process_gpu(pids)
            if g is None:
                g = gpu.encoder_utilization()
            _put(fields, "gpu", g)
        return fields
    def _process_usage(self, target):
        if psutil is None:
            return None, None, []
        procs = []
        for pid in (target.get("pid"), target.get("helper_pid")):
            if not pid:
                continue
            try:
                p = psutil.Process(pid)
            except Exception:
                continue
            procs.append(p)
            try:
                procs.extend(p.children(recursive=True))
            except Exception:
                pass
        if not procs:
            return None, None, []
        for p in procs:
            try:
                p.cpu_percent(None)          # prime the measurement
            except Exception:
                pass
        time.sleep(1.0)
        ncpu = psutil.cpu_count() or 1
        cpu_total, rss_total, pids = 0.0, 0, []
        for p in procs:
            try:
                cpu_total += p.cpu_percent(None) / ncpu
                rss_total += p.memory_info().rss
                pids.append(p.pid)
            except Exception:
                pass
        try:
            total_mem = psutil.virtual_memory().total
        except Exception:
            total_mem = 0
        mem_pct = (rss_total / total_mem * 100.0) if total_mem else None
        return cpu_total, mem_pct, pids
    @staticmethod
    def _point(measurement, tags, fields, ts):
        point = Point(measurement)
        for key, value in tags.items():
            point = point.tag(key, str(value))
        for key, value in fields.items():
            point = point.field(key, float(value))
        return point.time(ts)
    # -------------------------------------------------------------- queries
    def query(self, measurement, field, tags, start="-6h"):
        if self._ensure_client() is None:
            raise MetricsUnavailable("InfluxDB is not reachable")
        predicates = [f'r._measurement == "{_escape(measurement)}"',
                      f'r._field == "{_escape(field)}"']
        for key, value in tags.items():
            predicates.append(f'r.{key} == "{_escape(value)}"')
        flux = (
            f'from(bucket: "{_escape(config.INFLUXDB_BUCKET)}")\n'
            f'  |> range(start: {start})\n'
            f'  |> filter(fn: (r) => {" and ".join(predicates)})\n'
            f'  |> keep(columns: ["_time", "_value"])\n'
            f'  |> sort(columns: ["_time"])'
        )
        try:
            tables = self._query_api.query(flux, org=config.INFLUXDB_ORG)
        except Exception as exc:
            self._reset_client()
            raise MetricsUnavailable(str(exc))
        series = []
        for table in tables:
            for record in table.records:
                value = record.get_value()
                if value is None:
                    continue
                series.append({"t": record.get_time().isoformat(), "v": value})
        return series
    def sample_stream_soon(self, sid, delay=20):
        if not config.METRICS_ENABLED or InfluxDBClient is None:
            return
        def run():
            if self._stop.wait(delay):
                return
            try:
                self._collect_stream(sid)
            except Exception:
                log.exception("early stream sample failed for %s", sid)
        threading.Thread(target=run, name="metric-init", daemon=True).start()
    def _collect_stream(self, sid):
        if self._manager is None or self._ensure_client() is None:
            return
        target = next((t for t in self._manager.metrics_snapshot()
                       if t["id"] == sid), None)
        if not target:
            return
        fields = self._stream_fields(target)
        if not fields:
            return
        tags = {"stream_id": target["id"],
                "stream_name": target.get("name") or target["id"]}
        point = self._point(STREAM_MEASUREMENT, tags, fields,
                            datetime.now(timezone.utc))
        try:
            self._write_api.write(bucket=config.INFLUXDB_BUCKET,
                                  org=config.INFLUXDB_ORG, record=[point])
        except Exception as exc:
            log.warning("InfluxDB write failed: %s", exc)
            self._reset_client()
metrics_service = MetricsService()
