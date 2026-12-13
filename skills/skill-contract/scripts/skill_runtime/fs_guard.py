"""Non-blocking local filesystem guards and a stat-watermark cache."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import sys
import threading
import time
from typing import Any, Mapping

_RSI_ROOT = Path(__file__).resolve().parents[4] / "packages" / "rsi"
AtomicFlockFileStoreAdapter = None
if _RSI_ROOT.is_dir():
    if str(_RSI_ROOT) not in sys.path:
        sys.path.insert(0, str(_RSI_ROOT))
    from rsi_evolution.state_store import AtomicFlockFileStoreAdapter

_SF_DATALESS = getattr(os, "SF_DATALESS", 0x40000000)
_CACHE: dict[tuple[str, str], tuple[float, tuple[int, int, int, str], Any]] = {}
_LOCK = threading.RLock()


def _path(value: str | os.PathLike[str]) -> Path:
    return Path(os.fspath(value)).expanduser()


def resolve_vendor_repos_root(
    *, home_dir: Path | None = None, env: Mapping[str, str] | None = None,
    ssd_root: Path | None = None,
) -> Path:
    """Resolve vendor repos without requiring an external disk or creating paths.

    Injected homes skip host SSD discovery unless ssd_root is also supplied.
    """
    home = home_dir if home_dir is not None else Path.home()
    environ = os.environ if env is None else env
    for key in ("VENDOR_REPOS_DIR", "EXT_REPOS_ROOT"):
        value = environ.get(key, "").strip()
        if value:
            return Path(value).expanduser()
    logical = home / "Development/vendor-cache/collected-tools-repos"
    manifest = home / ".agents/vault/tools/repos-manifest.json"
    try:
        data = json.loads(manifest.read_text(encoding="utf-8"))
        value = data.get("vendor_cache_root") if isinstance(data, dict) else None
        if isinstance(value, str) and value.strip():
            cached = Path(value.strip()).expanduser()
            if cached.is_dir():
                return logical if logical.is_dir() else cached
    except (OSError, ValueError):
        pass
    if logical.is_dir():
        return logical
    ssd = ssd_root
    if ssd is None and home_dir is None:
        ssd = Path("/Volumes/SSD/Development/vendor-cache/collected-tools-repos")
    if ssd is not None and ssd.is_dir():
        return ssd
    legacy = home / "Development/Personal/collected-tools/repos"
    return legacy if legacy.is_dir() else logical


def format_logical_vendor_repos_root(
    *, home_dir: Path | None = None, env: Mapping[str, str] | None = None,
    ssd_root: Path | None = None,
) -> str:
    """Keep home-relative route paths portable while preserving explicit overrides."""
    root = resolve_vendor_repos_root(home_dir=home_dir, env=env, ssd_root=ssd_root)
    home = home_dir if home_dir is not None else Path.home()
    return str(Path("~") / root.relative_to(home)) if root.is_relative_to(home) else str(root)


def _unsafe(path: Path) -> bool:
    try:
        absolute = Path(os.path.abspath(os.fspath(path)))
        parts = {part.casefold() for part in absolute.parts}
        if absolute == Path("/Volumes") or Path("/Volumes") in absolute.parents:
            return True
        if "mobile documents" in parts or "com~apple~clouddocs" in parts:
            return True
        stat_result = os.lstat(absolute)
        return bool(getattr(stat_result, "st_flags", 0) & _SF_DATALESS)
    except (OSError, ValueError):
        return False


def is_safe_local_file(path: str | os.PathLike[str]) -> bool:
    """Return true only for an existing, regular, non-dataless local file."""
    candidate = _path(path)
    try:
        return candidate.is_file() and not candidate.is_symlink() and not _unsafe(candidate)
    except OSError:
        return False


def is_safe_local_dir(path: str | os.PathLike[str]) -> bool:
    """Return true only for an existing, regular, non-dataless local directory."""
    candidate = _path(path)
    try:
        return candidate.is_dir() and not candidate.is_symlink() and not _unsafe(candidate)
    except OSError:
        return False


def safe_read_text(path: str | os.PathLike[str], *, encoding: str = "utf-8", default: str | None = None, max_bytes: int = 4 * 1024 * 1024) -> str | None:
    if not is_safe_local_file(path):
        return default
    try:
        with open(_path(path), "rb") as handle:
            raw = handle.read(max_bytes + 1)
        if len(raw) > max_bytes:
            return default
        return raw.decode(encoding)
    except (OSError, UnicodeError):
        return default


def atomic_write_json(path: str | os.PathLike[str], payload: Any, *, encoding: str = "utf-8") -> Path:
    """Atomically write JSON through RSI, or use a standalone stdlib fallback."""
    target = _path(path)
    if not is_safe_local_dir(target.parent) or target.is_symlink():
        raise OSError(f"unsafe local path: {target}")
    data = (json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode(encoding)
    if _RSI_ROOT.is_dir() and AtomicFlockFileStoreAdapter is not None:
        AtomicFlockFileStoreAdapter.atomic_write_bytes(target, data, mode=0o600)
        return target

    tmp = target.parent / f".{target.name}.{os.getpid()}.{threading.get_ident()}.{time.time_ns()}.tmp"
    fd: int | None = None
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
        os.fchmod(fd, 0o600)
        remaining = memoryview(data)
        while remaining:
            remaining = remaining[os.write(fd, remaining):]
        os.fsync(fd)
        os.close(fd)
        fd = None
        os.replace(tmp, target)
        if os.chmod in os.supports_follow_symlinks:
            os.chmod(target, 0o600, follow_symlinks=False)
        parent_fd = os.open(target.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(parent_fd)
        finally:
            os.close(parent_fd)
        return target
    finally:
        if fd is not None:
            os.close(fd)
        try:
            tmp.unlink()
        except FileNotFoundError:
            pass


def _watermark(path: Path) -> tuple[int, int, int, str]:
    stat_result = path.stat()
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(64 * 1024), b""):
            digest.update(chunk)
    return (stat_result.st_mtime_ns, stat_result.st_size, getattr(stat_result, "st_ino", 0), digest.hexdigest())


class StatWatermarkCache:
    """Object form of the module cache for callers that prefer an injected seam."""

    get = staticmethod(lambda path, key="default", ttl=60.0: get_cached(path, key, ttl=ttl))
    put = staticmethod(lambda path, value, key="default", ttl=60.0: put_cached(path, value, key, ttl=ttl))


stat_watermark_cache = StatWatermarkCache()


def get_cached(path: str | os.PathLike[str], key: str = "default", *, ttl: float = 60.0) -> Any:
    candidate = _path(path)
    try:
        watermark = _watermark(candidate)
    except OSError:
        return None
    with _LOCK:
        item = _CACHE.get((str(candidate), key))
        if item and time.monotonic() - item[0] <= ttl and item[1] == watermark:
            return item[2]
    return None


def put_cached(path: str | os.PathLike[str], value: Any, key: str = "default", *, ttl: float = 60.0) -> Any:
    del ttl
    candidate = _path(path)
    try:
        watermark = _watermark(candidate)
    except OSError:
        return value
    with _LOCK:
        _CACHE[(str(candidate), key)] = (time.monotonic(), watermark, value)
    return value
