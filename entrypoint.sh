#!/bin/sh
set -e
# Make NVIDIA / WSL driver libraries discoverable.
# (WSL keeps libnvidia-encode.so.1 / libnvcuvid.so.1 in /usr/lib/wsl/lib)
if [ -d /usr/lib/wsl/lib ]; then
  echo /usr/lib/wsl/lib > /etc/ld.so.conf.d/000-wsl.conf
fi
ldconfig 2>/dev/null || true
exec "$@"