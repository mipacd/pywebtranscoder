# --- Stage 1: Build Full FFmpeg 8.1 with TensorFlow & Codecs ---
FROM debian:trixie-slim AS ffmpeg-builder

ENV DEBIAN_FRONTEND=noninteractive

# Install compilation tools and dependencies
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    git \
    pkg-config \
    nasm \
    yasm \
    ca-certificates \
    wget \
    libssl-dev \
    zlib1g-dev \
    libpng-dev \
    libjpeg-dev \
    libharfbuzz-dev \
    libfribidi-dev \
    libwebp-dev \
    libx264-dev \
    libx265-dev \
    libsvtav1enc-dev \
    libaom-dev \
    libmp3lame-dev \
    libopus-dev \
    libvorbis-dev \
    libass-dev \
    libfreetype6-dev \
    libfontconfig1-dev \
 && rm -rf /var/lib/apt/lists/*

# Install TensorFlow C API for DNN / sr filter
WORKDIR /tmp
RUN wget -q https://storage.googleapis.com/tensorflow/libtensorflow/libtensorflow-cpu-linux-x86_64-2.11.0.tar.gz \
 && tar -C /usr/local -xzf libtensorflow-cpu-linux-x86_64-2.11.0.tar.gz \
 && ldconfig \
 && rm libtensorflow-cpu-linux-x86_64-2.11.0.tar.gz

# Clone FFmpeg 8.1
WORKDIR /build
RUN git clone --depth 1 --branch release/8.1 https://git.ffmpeg.org/ffmpeg.git ffmpeg

WORKDIR /build/ffmpeg
# Configure FFmpeg with OpenSSL, HTTPS/TLS, native AAC, and standard codecs
RUN ./configure \
    --prefix=/usr/local \
    --enable-openssl \
    --enable-protocol=https \
    --enable-protocol=http \
    --enable-protocol=tls \
    --enable-libtensorflow \
    --enable-libfontconfig \
    --enable-libharfbuzz \
    --enable-libfribidi \
    --enable-libx264 \
    --enable-libx265 \
    --enable-libsvtav1 \
    --enable-libaom \
    --enable-libmp3lame \
    --enable-libopus \
    --enable-libvorbis \
    --enable-libass \
    --enable-libfreetype \
    --enable-zlib \
    --enable-gpl \
    --enable-nonfree \
    --disable-debug \
    --disable-doc \
 && make -j$(nproc) \
 && make install

# --- Stage 2: Final Runtime Image (Matching Trixie Base) ---
FROM debian:trixie-slim

ENV DEBIAN_FRONTEND=noninteractive

# Copy compiled FFmpeg binaries and TensorFlow C API from Stage 1
COPY --from=ffmpeg-builder /usr/local/bin/ffmpeg /usr/local/bin/ffmpeg
COPY --from=ffmpeg-builder /usr/local/bin/ffprobe /usr/local/bin/ffprobe
COPY --from=ffmpeg-builder /usr/local/lib /usr/local/lib

RUN ldconfig

# Install Python and identical dependencies to Stage 1. 
# Using -dev packages ensures we always get the correct rolling runtime version.
RUN apt-get update && apt-get install -y --no-install-recommends \
    python3 \
    python3-pip \
    python3-venv \
    ca-certificates \
    libssl-dev \
    zlib1g-dev \
    libpng-dev \
    libjpeg-dev \
    libwebp-dev \
    libharfbuzz-dev \
    libfribidi-dev \
    fonts-dejavu-core \
    libx264-dev \
    libx265-dev \
    libsvtav1enc-dev \
    libaom-dev \
    libmp3lame-dev \
    libopus-dev \
    libvorbis-dev \
    libass-dev \
    libfreetype6-dev \
    libfontconfig1-dev \
 && rm -rf /var/lib/apt/lists/*

# Set up 'python' alias
RUN ln -sf /usr/bin/python3 /usr/local/bin/python

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir --break-system-packages -r requirements.txt
COPY . .
RUN chmod +x /app/entrypoint.sh
ENV DATA_DIR=/data \
    PORT=8000 \
    NVIDIA_VISIBLE_DEVICES=all \
    NVIDIA_DRIVER_CAPABILITIES=all
EXPOSE 8000
VOLUME ["/data"]
ENTRYPOINT ["/app/entrypoint.sh"]
CMD ["python", "run.py"]