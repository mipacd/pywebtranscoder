"""Extract image files from uploaded archives (zip, tar, 7z)."""
import logging
import os
import tarfile
import zipfile
import shutil
from . import config
log = logging.getLogger("pywebtranscoder")
try:
    import py7zr
except Exception:                       # pragma: no cover - optional
    py7zr = None
IMAGE_EXT = (".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif", ".tif", ".tiff")
ARCHIVE_EXT = (".zip", ".7z", ".tar", ".tar.gz", ".tgz", ".tar.bz2", ".tbz2",
               ".tar.xz", ".txz")
def _max_bytes():
    return config.MAX_ARCHIVE_EXTRACT_MB * 1024 * 1024
def is_archive(filename):
    return (filename or "").lower().endswith(ARCHIVE_EXT)
def is_image(filename):
    return (filename or "").lower().endswith(IMAGE_EXT)
def _detect_format(path):
    try:
        with open(path, "rb") as fh:
            head = fh.read(16)
    except OSError:
        return "tar"
    if head[:4] == b"PK\x03\x04" or head[:4] == b"PK\x05\x06":
        return "zip"
    if head[:6] == b"7z\xbc\xaf\x27\x1c":
        return "7z"
    return "tar"
def _safe_name(name):
    name = (name or "").replace("\\", "/")
    if not name or name.endswith("/"):
        return None
    parts = [p for p in name.split("/") if p not in ("", ".")]
    if not parts or any(p == ".." for p in parts):
        return None
    return "/".join(parts)
def _write_entries(entries, read_fn, dest_dir, start_index):
    entries = [e for e in entries if e[0] and is_image(e[0])]
    entries.sort(key=lambda e: e[0].lower())
    if not entries:
        raise ValueError("The archive does not contain any image files")
    if len(entries) > config.MAX_SLIDESHOW_IMAGES:
        raise ValueError(f"The archive contains too many images "
                         f"(limit is {config.MAX_SLIDESHOW_IMAGES})")
    declared = sum(s or 0 for _n, s, _k in entries)
    if declared and declared > _max_bytes():
        raise ValueError("The archive expands to more than the allowed size")
    names, total = [], 0
    for offset, (name, _size, key) in enumerate(entries):
        data = read_fn(key)
        total += len(data)
        if total > _max_bytes():
            raise ValueError("The archive expands to more than the allowed size")
        ext = os.path.splitext(name)[1].lower()
        out_name = f"slide_{start_index + offset:05d}{ext}"
        with open(os.path.join(dest_dir, out_name), "wb") as fh:
            fh.write(data)
        names.append(out_name)
    return names
def _extract_7z(archive_path, dest_dir, start_index):
    if py7zr is None:
        raise ValueError("7z archives are not supported on this server "
                         "(py7zr is not installed)")
    staging = os.path.join(dest_dir, f"_7z_staging_{start_index}")
    shutil.rmtree(staging, ignore_errors=True)
    os.makedirs(staging, exist_ok=True)
    try:
        with py7zr.SevenZipFile(archive_path, mode="r") as zf:
            try:
                if getattr(zf.archiveinfo(), "uncompressed", 0) > _max_bytes():
                    raise ValueError("The archive expands to more than the allowed size")
            except ValueError:
                raise
            except Exception:
                pass
            zf.extractall(staging)
        found = []
        for root, _dirs, files in os.walk(staging):
            for fname in files:
                full = os.path.join(root, fname)
                rel = os.path.relpath(full, staging).replace(os.sep, "/")
                if is_image(rel):
                    found.append((rel, full))
        found.sort(key=lambda e: e[0].lower())
        if not found:
            raise ValueError("The archive does not contain any image files")
        if len(found) > config.MAX_SLIDESHOW_IMAGES:
            raise ValueError(f"The archive contains too many images "
                             f"(limit is {config.MAX_SLIDESHOW_IMAGES})")
        names, total = [], 0
        for offset, (rel, full) in enumerate(found):
            total += os.path.getsize(full)
            if total > _max_bytes():
                raise ValueError("The archive expands to more than the allowed size")
            ext = os.path.splitext(rel)[1].lower()
            out_name = f"slide_{start_index + offset:05d}{ext}"
            os.replace(full, os.path.join(dest_dir, out_name))
            names.append(out_name)
        return names
    finally:
        shutil.rmtree(staging, ignore_errors=True)
def extract_images(archive_path, dest_dir, start_index=1):
    fmt = _detect_format(archive_path)
    try:
        if fmt == "zip":
            with zipfile.ZipFile(archive_path) as zf:
                entries = [(_safe_name(i.filename), i.file_size, i.filename)
                           for i in zf.infolist() if not i.is_dir()]
                return _write_entries(entries, lambda k: zf.read(k),
                                      dest_dir, start_index)
        if fmt == "7z":
            return _extract_7z(archive_path, dest_dir, start_index)
        with tarfile.open(archive_path) as tf:
            entries = []
            for m in tf.getmembers():
                if m.isfile():
                    entries.append((_safe_name(m.name), m.size, m))
            return _write_entries(entries, lambda m: tf.extractfile(m).read(),
                                  dest_dir, start_index)
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError(f"Could not read the archive: {exc}")
