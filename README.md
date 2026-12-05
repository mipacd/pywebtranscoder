# pywebtranscoder

pywebtranscoder is a Flask web interface for FFmpeg. It manages live streams and file-based transcode jobs from a browser, with a JSON API for the main controls.

## What it does

- **Live video:** Relay or transcode RTP, RTMP, RTSP, HLS, SRT, HTTP, and YouTube sources. Serve HLS or DASH playback from the app, or push to RTMP, RTSP, or UDP destinations. Start, stop, edit, and delete streams from the dashboard.
- **Mosaics and overlays:** Combine multiple direct stream URLs into a video grid. Add image, text, or date/time overlays to live streams. Streams with coordinates appear on the map tab.
- **Static jobs:** Upload video, audio, or images; fetch a URL or YouTube source; join video files; or make a slideshow from images or an archive. Watch job progress, then play or download the result.
- **Encoding controls:** Choose output resolution, frame rate, codecs, bitrate, audio layout, and a CPU or supported hardware encoder. Optional super resolution uses an FFmpeg model placed under `data/models/`.
- **Monitoring:** Inspect live and system metrics in the dashboard. The Docker Compose setup includes InfluxDB for metrics storage.

## Run with Docker Compose

1. Install Docker with the Compose plugin. The default Compose file reserves an NVIDIA GPU; install NVIDIA Container Toolkit and enable GPU support in Docker. For a CPU-only host, remove the `deploy.resources.reservations.devices` block from `docker-compose.yml` before starting.
2. Review `docker-compose.yml`. Replace the sample InfluxDB password and both matching token values before using the app on a shared network. The web interface has no built-in authentication, so keep port 8000 private or put it behind an authenticated proxy.
3. From the repository root, run:

   ```bash
   docker compose up --build -d
   ```

4. Open [http://localhost:8000](http://localhost:8000). To stop the services, run `docker compose down`.

The first build compiles FFmpeg with TensorFlow support and can take a while. Compose mounts `./data` at `/data` for the job database, uploads, outputs, stream segments, logs, models, and InfluxDB data. This directory is excluded from Git. Keep a backup if you need to preserve jobs or metrics.

### First steps

On **Live Video**, choose **Add new stream**, enter a source URL, select an output format, and start the stream. For HLS or DASH, copy its playback URL from the dashboard. Use **Add new mosaic** to combine several direct stream URLs. On **Static Video**, choose **Add new video** to upload files, enter a URL, or create a slideshow; download the result when the job finishes. Open a job or stream's **Log** to inspect FFmpeg errors.

## Hardware acceleration

The image builds FFmpeg with NVIDIA NVENC, Intel QSV, and VAAPI support. The matching host drivers and devices must also be available in the container. For Intel or AMD devices, the commented `/dev/dri` and `video` group lines in `docker-compose.yml` show the required mounts. Apple VideoToolbox is available only when running natively on macOS, not in the Linux container. The UI marks unavailable encoders as `not detected`; set `SKIP_ENCODER_PROBE=1` to skip the startup probe.

On Windows with Docker Desktop and WSL2, enable GPU support in Docker Desktop. The image exposes NVIDIA driver capabilities and the entrypoint adds WSL driver libraries to the linker path. To verify NVENC in the running container:

```bash
docker compose exec pywebtranscoder ffmpeg -v error -f lavfi \
  -i color=black:s=320x240:d=0.5 -c:v h264_nvenc -f null -
```

Codec passthrough (`copy`) works only when the input streams fit the selected output format. RTMP output uses FLV and is effectively limited to H.264 video; use HLS or DASH for HEVC or AV1.

## Configuration and API

The Compose file sets the main runtime options. Other environment variables include `PORT`, `DATA_DIR`, `MAX_UPLOAD_MB`, `MAX_CONCURRENT_JOBS`, `THREADS`, `FFMPEG_BIN`, `FFPROBE_BIN`, `VAAPI_DEVICE`, `METRICS_ENABLED`, `TRUST_PROXY`, and `SECRET_KEY`. `app/config.py` lists the full set and defaults. If using a reverse proxy, set `TRUST_PROXY=1` only when the app is reachable through a trusted proxy.

| Endpoint | Purpose |
| --- | --- |
| `GET /healthz` | Health check |
| `GET /api/options` | Available output and encoder options |
| `GET, POST /api/streams` | List and create live streams |
| `GET, PUT, PATCH, DELETE /api/streams/<id>` | Read, edit, and delete a stream |
| `POST /api/streams/<id>/start` or `/stop` | Control a stream |
| `POST /api/mosaics` | Create a mosaic stream |
| `GET, POST /api/jobs` | List and create static jobs |
| `POST /api/jobs/<id>/cancel` or `/stop` | Cancel or stop a job |
| `GET /api/jobs/<id>/download` | Download a completed output |
| `DELETE /api/jobs/<id>` | Delete a job and its files |
| `GET /streams/<id>/<file>` | Serve HLS or DASH playlists and segments |

You can also run the Python app directly after installing `requirements.txt` and a suitable FFmpeg/ffprobe on your path (`python run.py`). Set `DATA_DIR` to choose where runtime files are written. Metrics require an accessible InfluxDB instance unless disabled with `METRICS_ENABLED=0`.
