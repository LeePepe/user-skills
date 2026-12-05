"""Zero-PII sanitization, deterministic clock parsing, and atomic state I/O."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import socket
import sqlite3
import tempfile
from typing import Any, Mapping

SCHEMA_VERSION = "capability-radar/v1"
DEFAULT_STATE_REL_PATH = ".local/state/workflow-hub/capability-radar.json"
DEFAULT_STALE_DAYS = 14

_HOME_PATH_RE = re.compile(r"(?:file://)?/" + r"(?:Users|home)/[^/\s\"']+")
_VOLUME_PATH_RE = re.compile(r"(?:file://)?/Volumes/[^/\s\"']+")
_EMAIL_RE = re.compile(
    r"(?<![A-Za-z0-9._%+-])[A-Za-z0-9][A-Za-z0-9._%+-]*@"
    r"[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?)+"
)
_SECRET_RE = re.compile(
    r"(?i)\b(?:ghp_[A-Za-z0-9_-]+|github_pat_[A-Za-z0-9_-]+|lin_api_[A-Za-z0-9_-]+|sk-[A-Za-z0-9_-]+)\b"
)
_BEARER_RE = re.compile(r"(?i)(Bearer\s+)[A-Za-z0-9._~+\-/]+=*")


class RadarInputError(ValueError):
    """Fail-closed CLI/API input contract error mapped to exit code 2."""


def parse_utc_now(raw_now: str | datetime | None = None) -> datetime:
    """Parse an optional ISO-8601 timestamp into UTC `datetime`."""
    if raw_now is None or raw_now == "":
        return datetime.now(timezone.utc).replace(microsecond=0)
    if isinstance(raw_now, datetime):
        dt = raw_now
    elif isinstance(raw_now, str):
        cleaned = raw_now.strip()
        if not cleaned:
            return datetime.now(timezone.utc).replace(microsecond=0)
        if cleaned.endswith(("Z", "z")):
            cleaned = cleaned[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(cleaned)
        except ValueError as exc:
            raise RadarInputError(f"invalid --now ISO-8601 timestamp: {raw_now!r}") from exc
    else:
        raise RadarInputError(f"unsupported --now value type: {type(raw_now).__name__}")
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    else:
        dt = dt.astimezone(timezone.utc)
    return dt.replace(microsecond=0)


def format_utc_iso(dt: datetime) -> str:
    """Format a timezone-aware datetime as canonical `YYYY-MM-DDTHH:MM:SSZ`."""
    return dt.astimezone(timezone.utc).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_any_timestamp_utc(value: Any) -> datetime | None:
    """Parse ISO-8601 string or epoch seconds/milliseconds into UTC datetime."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        num = float(value)
        if num <= 0:
            return None
        if num > 1e11:
            num /= 1000.0
        try:
            return datetime.fromtimestamp(num, tz=timezone.utc)
        except (OSError, OverflowError, ValueError):
            return None
    raw = str(value).strip()
    if not raw:
        return None
    if re.fullmatch(r"\d+(?:\.\d+)?", raw):
        return parse_any_timestamp_utc(float(raw))
    norm = raw[:-1] + "+00:00" if raw.endswith(("Z", "z")) else raw
    try:
        dt = datetime.fromisoformat(norm)
    except ValueError:
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
            try:
                dt = datetime.strptime(raw[:19], fmt)
                break
            except ValueError:
                dt = None  # type: ignore[assignment]
        if dt is None:
            return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def compute_host_scope(
    *, hostname_override: str | None = None, profile: str = "personal", profile_source: str = "auto"
) -> dict[str, str]:
    """Return non-PII host fingerprint (`sha256:` prefix) and OS platform."""
    raw_host = (
        hostname_override
        if hostname_override is not None
        else os.environ.get("CAPABILITY_RADAR_HOST_ID") or socket.gethostname() or "unknown-host"
    )
    digest = hashlib.sha256(str(raw_host).strip().lower().encode("utf-8")).hexdigest()[:16]
    sys_name = platform.system().lower() or sys.platform if "sys" in globals() else platform.system().lower()
    machine = platform.machine().lower() or "unknown"
    return {
        "hostname_hash": f"sha256:{digest}",
        "os_platform": f"{sys_name}-{machine}",
        "profile": profile,
        "profile_source": profile_source,
    }


def sanitize_radar_text(value: str, *, home_dir: Path | None = None) -> str:
    """Strip macOS/POSIX user home prefixes, external volume mounts, emails, and tokens."""
    text = str(value)
    if home_dir is not None:
        home_str = str(home_dir.expanduser()).rstrip("/")
        if home_str and home_str != "/":
            text = text.replace(home_str, "~")
    try:
        real_home = str(Path.home()).rstrip("/")
        if real_home and real_home != "/":
            text = text.replace(real_home, "~")
    except RuntimeError:
        pass
    text = _VOLUME_PATH_RE.sub("<external-volume>", text)
    text = _HOME_PATH_RE.sub("~", text)
    text = _EMAIL_RE.sub("<redacted-email>", text)
    text = _SECRET_RE.sub("<redacted-secret>", text)
    return _BEARER_RE.sub(r"\1<redacted-secret>", text)


def sanitize_radar_payload(value: Any, *, home_dir: Path | None = None) -> Any:
    """Recursively sanitize all strings and dict keys in a radar payload."""
    if isinstance(value, str):
        return sanitize_radar_text(value, home_dir=home_dir)
    if isinstance(value, list):
        return [sanitize_radar_payload(item, home_dir=home_dir) for item in value]
    if isinstance(value, tuple):
        return [sanitize_radar_payload(item, home_dir=home_dir) for item in value]
    if isinstance(value, Mapping):
        return {
            sanitize_radar_text(str(k), home_dir=home_dir): sanitize_radar_payload(v, home_dir=home_dir)
            for k, v in value.items()
        }
    return value


def sanitize_logical_path(path: Path | str, *, home_dir: Path | None = None, dev_root: Path | None = None) -> str:
    """Convert a filesystem path into a logical repo/home-relative path with zero PII."""
    p = Path(path).expanduser()
    if dev_root is not None:
        try:
            rel_dev = p.relative_to(dev_root.expanduser())
            return sanitize_radar_text(f"~/Development/{rel_dev.as_posix()}", home_dir=home_dir)
        except ValueError:
            pass
    effective_home = home_dir.expanduser() if home_dir is not None else Path.home()
    try:
        rel_home = p.relative_to(effective_home)
        return sanitize_radar_text(f"~/{rel_home.as_posix()}", home_dir=effective_home)
    except ValueError:
        return sanitize_radar_text(p.as_posix(), home_dir=effective_home)


def is_safe_regular_file(path: Path | None) -> bool:
    """Non-blocking file check skipping macOS dataless cloud stubs (`SF_DATALESS`)."""
    if path is None:
        return False
    try:
        st = os.stat(path, follow_symlinks=True)
    except OSError:
        return False
    if int(getattr(st, "st_flags", 0) or 0) & 0x40000000:
        return False
    raw = str(path)
    if (
        ("Mobile Documents" in raw or "com~apple~CloudDocs" in raw or "/Volumes/" in raw)
        and getattr(st, "st_blocks", None) is not None
        and int(st.st_blocks) == 0
        and int(getattr(st, "st_size", 0) or 0) > 0
    ):
        return False
    return path.is_file()


def probe_readable_dir(path: Path | None) -> bool:
    """Fast non-blocking directory readability check."""
    if path is None:
        return False
    try:
        if not path.is_dir():
            return False
        with os.scandir(path) as it:
            next(it, None)
        return True
    except OSError:
        return False


def file_mtime_utc(path: Path | None) -> datetime | None:
    """Return UTC modification timestamp of a file or directory if accessible."""
    if path is None:
        return None
    try:
        st = path.stat()
    except OSError:
        return None
    return datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).replace(microsecond=0)


def build_freshness_entry(
    *,
    status: str,
    now_dt: datetime,
    as_of_dt: datetime | None = None,
    reason: str = "",
    stale_after_days: int = DEFAULT_STALE_DAYS,
) -> dict[str, Any]:
    """Build a standardized `coverage_and_freshness` record."""
    effective_status = status
    if (
        effective_status in {"observed", "manifest_cached"}
        and as_of_dt is not None
        and stale_after_days > 0
        and (now_dt - as_of_dt).total_seconds() > stale_after_days * 86400
    ):
        effective_status = "stale"
        if not reason:
            reason = f"source_older_than_{stale_after_days}d"
    return {
        "status": effective_status,
        "as_of": format_utc_iso(as_of_dt) if as_of_dt is not None else None,
        "reason": reason or ("ok" if effective_status == "observed" else effective_status),
    }


def validate_repo_root(repo_root: Path | str | None, *, default_root: Path) -> Path:
    """Validate `--repo-root` fail-closed when missing `how-to-nodes.md`."""
    candidate = Path(repo_root).expanduser() if repo_root is not None else default_root
    try:
        resolved = candidate.resolve()
    except OSError as exc:
        raise RadarInputError(f"unreadable --repo-root: {sanitize_radar_text(str(candidate))}") from exc
    nodes_doc = resolved / "skills" / "workflow-hub" / "references" / "how-to-nodes.md"
    skills_dir = resolved / "skills"
    if not resolved.is_dir() or not skills_dir.is_dir() or not nodes_doc.is_file():
        raise RadarInputError(
            f"invalid --repo-root ({sanitize_radar_text(str(candidate))}): missing skills/workflow-hub/references/how-to-nodes.md"
        )
    return resolved


def open_readonly_sqlite(db_path: Path) -> sqlite3.Connection:
    """Open an existing SQLite database strictly in read-only mode (`?mode=ro`) and verify header."""
    if not is_safe_regular_file(db_path):
        raise RadarInputError(f"SQLite database does not exist or is not a local file: {sanitize_radar_text(str(db_path))}")
    try:
        resolved = db_path.resolve()
        uri = f"{resolved.as_uri()}?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=2.0)
        conn.row_factory = sqlite3.Row
        conn.execute("SELECT name FROM sqlite_master LIMIT 1").fetchall()
        return conn
    except (OSError, ValueError, sqlite3.Error) as exc:
        raise RadarInputError(
            f"unreadable SQLite database ({sanitize_radar_text(str(db_path))}): {exc.__class__.__name__}"
        ) from exc


def atomic_write_json(target_path: Path, payload: Mapping[str, Any], *, private_parent: bool = False) -> Path:
    """Atomically write pretty UTF-8 JSON via temp file + `os.replace`."""
    dest = target_path.expanduser()
    parent = dest.parent
    if private_parent:
        parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        try:
            os.chmod(parent, 0o700)
        except OSError:
            pass
    else:
        parent.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=parent,
            prefix=f".{dest.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            tmp_path = Path(handle.name)
            if private_parent:
                try:
                    os.chmod(tmp_path, 0o600)
                except OSError:
                    pass
            handle.write(serialized)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, dest)
    finally:
        if tmp_path is not None and tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
    return dest
