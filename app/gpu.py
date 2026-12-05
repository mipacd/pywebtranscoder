"""Best-effort NVIDIA GPU metrics via NVML (nvidia-ml-py).
Everything degrades gracefully when no NVIDIA GPU / driver is present.
"""
import logging
import threading
import time
log = logging.getLogger("pywebtranscoder")
try:
    import pynvml
except Exception:                       # pragma: no cover - optional
    pynvml = None
_lock = threading.Lock()
_state = {"init": False, "ok": False}
def _ensure_init():
    if _state["init"]:
        return _state["ok"]
    _state["init"] = True
    if pynvml is None:
        return False
    try:
        pynvml.nvmlInit()
        _state["ok"] = True
    except Exception as exc:
        log.info("NVML not available: %s", exc)
        _state["ok"] = False
    return _state["ok"]
def available():
    with _lock:
        return _ensure_init()
def _handles():
    return [pynvml.nvmlDeviceGetHandleByIndex(i)
            for i in range(pynvml.nvmlDeviceGetCount())]
def system_gpu():
    """-> {"utilization": pct, "memory": pct} averaged over all GPUs, or {}."""
    with _lock:
        if not _ensure_init():
            return {}
        try:
            util, mem = [], []
            for h in _handles():
                rates = pynvml.nvmlDeviceGetUtilizationRates(h)
                info = pynvml.nvmlDeviceGetMemoryInfo(h)
                util.append(float(rates.gpu))
                mem.append(float(info.used) / float(info.total) * 100.0
                           if info.total else 0.0)
            if not util:
                return {}
            return {"utilization": sum(util) / len(util),
                    "memory": sum(mem) / len(mem)}
        except Exception as exc:
            log.debug("system_gpu failed: %s", exc)
            return {}
def process_gpu(pids):
    """Best-effort per-process GPU SM utilisation (percent) summed over `pids`.
    Uses nvmlDeviceGetProcessUtilization, which reports the utilisation of the
    last internal sampling window. Returns None when nothing is available.
    """
    pids = {int(p) for p in pids if p}
    if not pids:
        return None
    with _lock:
        if not _ensure_init():
            return None
        total, found = 0.0, False
        since = int(time.time() * 1_000_000) - 2_000_000
        for h in _handles():
            try:
                samples = pynvml.nvmlDeviceGetProcessUtilization(h, since)
            except Exception:
                continue
            for s in samples or []:
                if s.pid in pids:
                    total += float(s.smUtil)
                    found = True
        return total if found else None
def encoder_utilization():
    """Device-wide NVENC utilisation (percent), max over all GPUs, or None."""
    with _lock:
        if not _ensure_init():
            return None
        vals = []
        for h in _handles():
            try:
                util, _period = pynvml.nvmlDeviceGetEncoderUtilization(h)
                vals.append(float(util))
            except Exception:
                continue
        return max(vals) if vals else None
