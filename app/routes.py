import os
import re
from flask import (Blueprint, Response, abort, jsonify, render_template,
                   request, send_file)
from werkzeug.utils import secure_filename
import threading
from . import config
from .ffmpeg_utils import options_payload
from .manager import manager
from .metrics import (metrics_service, MetricsUnavailable, VIDEO_METRICS,
                      SYSTEM_METRICS, STREAM_MEASUREMENT, SYSTEM_MEASUREMENT)
bp = Blueprint("main", __name__)
_SAFE_ID = re.compile(r"^[A-Za-z0-9]+$")
_MIME = {
    ".m3u8": "application/vnd.apple.mpegurl",
    ".mpd": "application/dash+xml",
    ".ts": "video/mp2t",
    ".m4s": "video/iso.segment",
    ".mp4": "video/mp4",
    ".webm": "video/webm",
    ".mkv": "video/x-matroska",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".bmp": "image/bmp",
    ".tiff": "image/tiff",
}
_METRIC_RANGES = {"1h": "-1h", "6h": "-6h", "24h": "-24h",
                  "7d": "-7d", "30d": "-30d"}

def _payload():
    if request.is_json:
        return request.get_json(silent=True) or {}
    return request.form.to_dict()
@bp.get("/healthz")
def healthz():
    return {"status": "ok"}
@bp.get("/")
def index():
    return render_template("index.html")
@bp.get("/streams/new")
def new_stream_page():
    return render_template("add_stream.html")
@bp.get("/videos/new")
def new_video_page():
    return render_template("add_video.html")
@bp.get("/api/options")
def api_options():
    return jsonify(options_payload())
# --------------------------------------------------------------- live streams
@bp.get("/api/streams")
def api_streams():
    return jsonify(manager.list_streams(request.host_url))
@bp.post("/api/streams")
def api_create_stream():
    try:
        stream = manager.create_stream(request.form.to_dict(), request.files)
    except (ValueError, KeyError) as exc:
        return jsonify({"error": str(exc)}), 400
    body = manager.public_stream(stream, request.host_url)
    if stream.get("_start_error"):
        body["warning"] = "Stream created, but it failed to start: " + stream["_start_error"]
    return jsonify(body), 201
@bp.post("/api/streams/<sid>/start")
def api_start_stream(sid):
    try:
        stream = manager.start_stream(sid)
    except KeyError as exc:
        return jsonify({"error": str(exc)}), 404
    except (ValueError, RuntimeError, OSError) as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify(manager.public_stream(stream, request.host_url))
@bp.post("/api/streams/<sid>/stop")
def api_stop_stream(sid):
    try:
        stream = manager.stop_stream(sid)
    except KeyError as exc:
        return jsonify({"error": str(exc)}), 404
    return jsonify(manager.public_stream(stream, request.host_url))
@bp.delete("/api/streams/<sid>")
def api_delete_stream(sid):
    try:
        manager.delete_stream(sid)
    except KeyError as exc:
        return jsonify({"error": str(exc)}), 404
    return jsonify({"status": "deleted"})
@bp.get("/api/streams/<sid>/log")
def api_stream_log(sid):
    return Response(manager.get_log("stream", sid), mimetype="text/plain")
@bp.get("/streams/<sid>/edit")
def edit_stream_page(sid):
    return render_template("edit_stream.html", sid=sid)
@bp.get("/api/streams/<sid>")
def api_get_stream(sid):
    try:
        return jsonify(manager.get_stream(sid, request.host_url))
    except KeyError as exc:
        return jsonify({"error": str(exc)}), 404
@bp.route("/api/streams/<sid>", methods=["PUT", "PATCH"])
def api_update_stream(sid):
    try:
        stream = manager.update_stream(sid, request.form.to_dict(), request.files)

    except KeyError as exc:
        return jsonify({"error": str(exc)}), 404
    except (ValueError, RuntimeError, OSError) as exc:
        return jsonify({"error": str(exc)}), 400
    body = manager.public_stream(stream, request.host_url)
    if stream.get("_start_error"):
        body["warning"] = "Saved, but the stream failed to start: " + stream["_start_error"]
    return jsonify(body)
# ---------------------------------------------------------------- static jobs
@bp.get("/api/jobs")
def api_jobs():
    return jsonify(manager.list_jobs())
@bp.post("/api/jobs")
def api_create_job():
    try:
        job = manager.create_job(
            request.form.to_dict(),
            files=request.files.getlist("file"),
            slide_files=request.files.getlist("slides"),
        )
    except (ValueError, KeyError) as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify(manager.public_job(job)), 201
@bp.post("/api/jobs/<jid>/cancel")
def api_cancel_job(jid):
    try:
        job = manager.cancel_job(jid)
    except KeyError as exc:
        return jsonify({"error": str(exc)}), 404
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify(manager.public_job(job))
@bp.delete("/api/jobs/<jid>")
def api_delete_job(jid):
    try:
        manager.delete_job(jid)
    except KeyError as exc:
        return jsonify({"error": str(exc)}), 404
    return jsonify({"status": "deleted"})
@bp.get("/api/jobs/<jid>/download")
def api_download_job(jid):
    try:
        path, name = manager.get_output(jid)
    except KeyError:
        abort(404)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return send_file(path, as_attachment=True, download_name=name)
@bp.get("/api/jobs/<jid>/log")
def api_job_log(jid):
    return Response(manager.get_log("job", jid), mimetype="text/plain")
# ------------------------------------------------------------ HLS / DASH files
@bp.get("/streams/<sid>/<path:filename>")
def serve_stream_file(sid, filename):
    if not _SAFE_ID.match(sid):
        abort(404)
    safe = secure_filename(filename)
    if not safe:
        abort(404)
    full = os.path.join(config.STREAM_DIR, sid, safe)
    if not os.path.isfile(full):
        abort(404)
    ext = os.path.splitext(safe)[1].lower()
    resp = send_file(full, mimetype=_MIME.get(ext), conditional=True)
    resp.headers["Cache-Control"] = "no-cache"
    resp.headers["Access-Control-Allow-Origin"] = "*"
    return resp


@bp.get("/api/streams/<sid>/overlay")
@bp.get("/api/streams/<sid>/overlay/<oid>")
def api_stream_overlay(sid, oid=None):
    if oid is not None and not _SAFE_ID.match(oid):
        abort(404)
    try:
        path = manager.get_overlay_path(sid, oid)
    except (KeyError, ValueError):
        abort(404)
    resp = send_file(path, conditional=True)
    resp.headers["Cache-Control"] = "no-cache"
    return resp

@bp.get("/api/streams/<sid>/thumbnail")
def api_stream_thumbnail(sid):
    try:
        path = manager.get_thumbnail(sid)
    except (KeyError, ValueError):
        abort(404)
    resp = send_file(path, mimetype="image/jpeg")
    resp.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    return resp

@bp.get("/api/streams/<sid>/mediainfo")
def api_stream_mediainfo(sid):
    try:
        return jsonify(manager.stream_mediainfo(sid))
    except KeyError as exc:
        return jsonify({"error": str(exc)}), 404

@bp.get("/api/jobs/<jid>/play")
def api_play_job(jid):
    """Serve a finished output inline (with HTTP range support) for in-browser playback."""
    try:
        path, name = manager.get_output(jid)
    except KeyError:
        abort(404)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    ext = os.path.splitext(path)[1].lower()
    resp = send_file(path, mimetype=_MIME.get(ext, "application/octet-stream"),
                     conditional=True, download_name=name)
    resp.headers["Cache-Control"] = "private, max-age=0"
    return resp

@bp.post("/api/jobs/<jid>/stop")
def api_stop_job(jid):
    try:
        job = manager.stop_job(jid)
    except KeyError as exc:
        return jsonify({"error": str(exc)}), 404
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify(manager.public_job(job))

@bp.get("/api/metrics/catalog")
def api_metrics_catalog():
    def fmt(table):
        return [{"id": k, "label": v[1], "unit": v[2]} for k, v in table.items()]
    return jsonify({
        "video": fmt(VIDEO_METRICS),
        "system": fmt(SYSTEM_METRICS),
        "ranges": [{"id": k, "label": k} for k in _METRIC_RANGES],
        "interval": config.METRICS_INTERVAL,
    })
@bp.get("/api/metrics/query")
def api_metrics_query():
    scope = request.args.get("scope", "system")
    metric = request.args.get("metric", "")
    start = _METRIC_RANGES.get(request.args.get("range", "6h"), "-6h")
    if scope == "video":
        if metric not in VIDEO_METRICS:
            return jsonify({"error": "Unknown metric"}), 400
        sid = request.args.get("stream", "")
        if not _SAFE_ID.match(sid):
            return jsonify({"error": "Invalid stream id"}), 400
        field, tags, measurement = VIDEO_METRICS[metric][0], {"stream_id": sid}, STREAM_MEASUREMENT
        unit = VIDEO_METRICS[metric][2]
    else:
        if metric not in SYSTEM_METRICS:
            return jsonify({"error": "Unknown metric"}), 400
        field, tags, measurement = SYSTEM_METRICS[metric][0], {}, SYSTEM_MEASUREMENT
        unit = SYSTEM_METRICS[metric][2]
    try:
        series = metrics_service.query(measurement, field, tags, start=start)
    except MetricsUnavailable as exc:
        return jsonify({"error": str(exc)}), 503
    return jsonify({"metric": metric, "unit": unit, "series": series})
@bp.post("/api/metrics/collect")
def api_metrics_collect():
    threading.Thread(target=metrics_service.collect_once, daemon=True).start()
    return jsonify({"status": "collecting"})
@bp.get("/mosaics/new")
def new_mosaic_page():
    return render_template("add_mosaic.html")
@bp.post("/api/mosaics")
def api_create_mosaic():
    try:
        stream = manager.create_mosaic(request.form.to_dict(),
                                       request.form.getlist("inputs"))
    except (ValueError, KeyError) as exc:
        return jsonify({"error": str(exc)}), 400
    body = manager.public_stream(stream, request.host_url)
    if stream.get("_start_error"):
        body["warning"] = "Mosaic created, but it failed to start: " + stream["_start_error"]
    return jsonify(body), 201