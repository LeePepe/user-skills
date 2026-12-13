"""Private, per-host runtime manifest for the RSI v2 deterministic runner."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
from typing import Any, Callable, Mapping


SCHEMA_VERSION = "rsi-host-manifest/v1"
SOURCE_KINDS: tuple[str, ...] = (
    "pi_session",
    "cindy_session",
    "copilot_cli_session",
    "claude_code_session",
    "codex_session",
    "info_flow_event",
    "falcon_jev",
)
_HOST_ROLES = frozenset({"primary", "auxiliary"})
_DEVICE_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_DEFAULT_EXCLUDED_MARKERS: tuple[str, ...] = (
    "RSI v2 ·",
    "RSI ·",
    "rsi-v2-runtime",
)


def _canonical_identity(warehouse_path: Path, device_id: str, host_role: str) -> str:
    payload = {
        "device_id": device_id,
        "host_role": host_role,
        "warehouse_path": str(warehouse_path.expanduser().resolve()),
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _path_value(value: str | os.PathLike[str] | Path) -> Path:
    return Path(value).expanduser()


def default_source_config(host_role: str, home_dir: str | os.PathLike[str] | Path | None = None) -> dict[str, dict[str, Any]]:
    """Return the seven explicit source configurations without touching the filesystem."""
    if host_role not in _HOST_ROLES:
        raise ValueError("host_role must be 'primary' or 'auxiliary'")
    home = _path_value(home_dir) if home_dir is not None else Path.home()
    mac_app_support = home / "Library" / "Application Support"
    app_support = mac_app_support / "CindyGlobal"
    return {
        "pi_session": {
            "enabled": True,
            "paths": [
                str(app_support / "pi-agent-home" / "sessions"),
                str(home / ".pi" / "agent" / "sessions"),
            ],
            "max_files_per_run": 20,
        },
        "cindy_session": {
            "enabled": True,
            "paths": [str(app_support)],
            "max_files_per_run": 20,
        },
        "copilot_cli_session": {
            "enabled": True,
            "paths": [str(home / ".copilot" / "session-state")],
            "max_files_per_run": 20,
        },
        "claude_code_session": {
            "enabled": True,
            "paths": [str(home / ".claude" / "projects")],
            "max_files_per_run": 20,
        },
        "codex_session": {
            "enabled": True,
            "paths": [str(home / ".codex" / "sessions")],
            "max_files_per_run": 20,
        },
        "info_flow_event": {
            "enabled": host_role == "primary",
            "paths": [
                str(home / ".local" / "state" / "work-patrols"),
                str(home / ".local" / "lib" / "cindy-work-patrols"),
                str(home / ".local" / "state" / "wat-email"),
                str(home / ".local" / "state" / "wat-teams"),
            ],
            "max_files_per_run": 20,
        },
        "falcon_jev": {
            "enabled": True,
            "paths": [str(mac_app_support / "Falcon" / "falcon.sqlite")],
            "max_files_per_run": 20,
        },
    }


@dataclass(frozen=True)
class HostRuntimeManifest:
    """Validated host-local configuration; the serialized file is mode 0600."""

    host_role: str
    device_id: str
    runtime_root: Path
    state_root: Path
    allowed_delivery_repos: Mapping[str, Mapping[str, str]]
    sources: Mapping[str, Mapping[str, Any]]
    runtime_sha: str | None = None
    excluded_session_markers: tuple[str, ...] = _DEFAULT_EXCLUDED_MARKERS
    warehouse_path: Path | None = None
    warehouse_identity_sha256: str | None = None
    schema_version: str = SCHEMA_VERSION

    def __post_init__(self) -> None:
        if self.schema_version != SCHEMA_VERSION:
            raise ValueError(f"unsupported host manifest schema: {self.schema_version!r}")
        if self.host_role not in _HOST_ROLES:
            raise ValueError("host_role must be 'primary' or 'auxiliary'")
        if not isinstance(self.device_id, str) or not _DEVICE_ID_RE.fullmatch(self.device_id) or ".." in self.device_id:
            raise ValueError("device_id must be a safe non-empty identifier")
        runtime = _path_value(self.runtime_root).resolve()
        state = _path_value(self.state_root).resolve()
        warehouse = _path_value(self.warehouse_path) if self.warehouse_path is not None else state / "warehouse.db"
        warehouse = warehouse.resolve()
        object.__setattr__(self, "runtime_root", runtime)
        object.__setattr__(self, "state_root", state)
        object.__setattr__(self, "warehouse_path", warehouse)
        runtime_sha = hashlib.sha256(str(runtime).encode("utf-8")).hexdigest()
        if self.runtime_sha is not None and self.runtime_sha != runtime_sha:
            raise ValueError("runtime_sha does not match runtime_root")
        object.__setattr__(self, "runtime_sha", runtime_sha)
        identity = _canonical_identity(warehouse, self.device_id, self.host_role)
        if self.warehouse_identity_sha256 is not None and self.warehouse_identity_sha256 != identity:
            raise ValueError("warehouse_identity_sha256 does not match canonical warehouse identity")
        object.__setattr__(self, "warehouse_identity_sha256", identity)

        if not isinstance(self.allowed_delivery_repos, Mapping):
            raise ValueError("allowed_delivery_repos must be a mapping")
        for alias, repo in self.allowed_delivery_repos.items():
            if not isinstance(alias, str) or not isinstance(repo, Mapping):
                raise ValueError("allowed_delivery_repos entries must be mappings")
            for key in ("path", "privacy_tier", "scope_id"):
                if not isinstance(repo.get(key), str) or not repo[key].strip():
                    raise ValueError(f"allowed_delivery_repos[{alias!r}] requires {key!r}")

        if set(self.sources) != set(SOURCE_KINDS):
            raise ValueError("sources must contain exactly the seven canonical source kinds")
        for kind in SOURCE_KINDS:
            cfg = self.sources[kind]
            if not isinstance(cfg, Mapping) or type(cfg.get("enabled")) is not bool:
                raise ValueError(f"invalid source configuration for {kind!r}")
            paths = cfg.get("paths")
            max_files = cfg.get("max_files_per_run")
            if not isinstance(paths, (list, tuple)) or not all(isinstance(p, str) for p in paths):
                raise ValueError(f"source {kind!r} paths must be strings")
            if type(max_files) is not int or max_files < 0:
                raise ValueError(f"source {kind!r} max_files_per_run must be a non-negative int")
        if not isinstance(self.excluded_session_markers, tuple) or not all(
            isinstance(marker, str) and marker for marker in self.excluded_session_markers
        ):
            raise ValueError("excluded_session_markers must be a tuple of non-empty strings")

    def to_wire_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "host_role": self.host_role,
            "device_id": self.device_id,
            "runtime_root": str(self.runtime_root),
            "runtime_sha": self.runtime_sha,
            "state_root": str(self.state_root),
            "warehouse_path": str(self.warehouse_path),
            "warehouse_identity_sha256": self.warehouse_identity_sha256,
            "allowed_delivery_repos": {str(k): dict(v) for k, v in self.allowed_delivery_repos.items()},
            "sources": {kind: dict(self.sources[kind]) for kind in SOURCE_KINDS},
            "excluded_session_markers": list(self.excluded_session_markers),
        }

    @classmethod
    def from_wire_dict(cls, payload: Mapping[str, Any]) -> HostRuntimeManifest:
        required = {
            "schema_version", "host_role", "device_id", "runtime_root", "runtime_sha",
            "state_root", "warehouse_path", "warehouse_identity_sha256",
            "allowed_delivery_repos", "sources", "excluded_session_markers",
        }
        if not isinstance(payload, Mapping) or set(payload) != required:
            raise ValueError("invalid host manifest fields")
        runtime_root = _path_value(str(payload["runtime_root"]))
        runtime_sha = payload["runtime_sha"]
        expected_runtime_sha = hashlib.sha256(str(runtime_root.resolve()).encode("utf-8")).hexdigest()
        if runtime_sha != expected_runtime_sha:
            raise ValueError("runtime_sha does not match runtime_root")
        markers = payload["excluded_session_markers"]
        if not isinstance(markers, list):
            raise ValueError("excluded_session_markers must be a JSON array")
        return cls(
            schema_version=str(payload["schema_version"]),
            host_role=str(payload["host_role"]),
            device_id=str(payload["device_id"]),
            runtime_root=runtime_root,
            runtime_sha=str(runtime_sha),
            state_root=_path_value(str(payload["state_root"])),
            warehouse_path=_path_value(str(payload["warehouse_path"])),
            warehouse_identity_sha256=str(payload["warehouse_identity_sha256"]),
            allowed_delivery_repos=payload["allowed_delivery_repos"],
            sources=payload["sources"],
            excluded_session_markers=tuple(str(marker) for marker in markers),
        )


def _manifest_path(state_root: Path) -> Path:
    return state_root / "host-manifest.json"


def bootstrap_host_manifest(
    host_role: str,
    *,
    device_id: str | None = None,
    runtime_root: str | os.PathLike[str] | Path | None = None,
    state_root: str | os.PathLike[str] | Path | None = None,
    warehouse_path: str | os.PathLike[str] | Path | None = None,
    allowed_delivery_repos: Mapping[str, Mapping[str, str]] | None = None,
    sources: Mapping[str, Mapping[str, Any]] | None = None,
    home_dir: str | os.PathLike[str] | Path | None = None,
    warehouse_initializer: Callable[[Path], None] | None = None,
) -> HostRuntimeManifest:
    """Create the manifest and optionally initialize its warehouse through a caller-owned callback."""
    root = _path_value(runtime_root) if runtime_root is not None else Path.cwd()
    state = _path_value(state_root) if state_root is not None else Path.home() / ".local" / "state" / "rsi-v2"
    manifest = HostRuntimeManifest(
        host_role=host_role,
        device_id=device_id or f"rsi-{host_role}-host",
        runtime_root=root,
        state_root=state,
        warehouse_path=_path_value(warehouse_path) if warehouse_path is not None else None,
        allowed_delivery_repos=allowed_delivery_repos or {},
        sources=sources or default_source_config(host_role, home_dir=home_dir),
    )
    manifest.state_root.mkdir(parents=True, mode=0o700, exist_ok=True)
    os.chmod(manifest.state_root, 0o700)
    if manifest.warehouse_path.exists() and not manifest.warehouse_path.is_file():
        raise FileNotFoundError(f"warehouse path is not a regular file: {manifest.warehouse_path}")
    if warehouse_initializer is not None:
        warehouse_initializer(manifest.warehouse_path)
        if not manifest.warehouse_path.is_file():
            raise FileNotFoundError(f"warehouse initializer did not create a regular file: {manifest.warehouse_path}")
        os.chmod(manifest.warehouse_path, 0o600)
    body = (json.dumps(manifest.to_wire_dict(), sort_keys=True, separators=(",", ":"), ensure_ascii=False) + "\n").encode("utf-8")
    manifest_path = _manifest_path(manifest.state_root)
    fd, temp_name = tempfile.mkstemp(prefix=f".{manifest_path.name}.", dir=str(manifest_path.parent))
    temp_path = Path(temp_name)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as stream:
            fd = -1
            stream.write(body)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp_path, manifest_path)
        dir_fd = os.open(manifest_path.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    finally:
        if fd != -1:
            os.close(fd)
        try:
            temp_path.unlink()
        except FileNotFoundError:
            pass
    return manifest


def load_host_manifest(path: str | os.PathLike[str] | Path | None = None, *, require_existing_warehouse: bool = True) -> HostRuntimeManifest:
    """Load a manifest and fail closed if its expected warehouse is absent or changed."""
    manifest_path = _path_value(path) if path is not None else Path.home() / ".local" / "state" / "rsi-v2" / "host-manifest.json"
    if manifest_path.is_symlink() or not manifest_path.is_file():
        raise FileNotFoundError(f"host manifest not found: {manifest_path}")
    payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest = HostRuntimeManifest.from_wire_dict(payload)
    if require_existing_warehouse and not manifest.warehouse_path.is_file():
        raise FileNotFoundError(f"production warehouse database not found: {manifest.warehouse_path}")
    expected = _canonical_identity(manifest.warehouse_path, manifest.device_id, manifest.host_role)
    if manifest.warehouse_identity_sha256 != expected:
        raise ValueError("warehouse identity check failed")
    return manifest


__all__ = [
    "HostRuntimeManifest",
    "SCHEMA_VERSION",
    "SOURCE_KINDS",
    "bootstrap_host_manifest",
    "default_source_config",
    "load_host_manifest",
]
