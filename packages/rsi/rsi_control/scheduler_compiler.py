"""Deterministic 4-to-7 RSI schedule compiler and durable rollback snapshots."""

from __future__ import annotations

from dataclasses import asdict, dataclass, is_dataclass
import hashlib
import json
import os
from pathlib import Path
import tempfile
from typing import Any, Literal, Mapping, Sequence

from .spec_models import CompiledAutomationInstance
from .spec_validator import SpecValidator, _parse_cron_field


TargetHost = Literal["primary", "auxiliary", "all"]
HostRole = Literal["primary", "auxiliary"]


@dataclass(frozen=True)
class CompiledScheduleInstance:
    instance_id: str
    template_id: str
    host_scope: str
    host_role: HostRole
    buddy_role: str
    cron: str
    timezone: str
    stagger_minutes: int

    @property
    def offset_minutes(self) -> int:
        return self.stagger_minutes

    def to_wire_dict(self) -> dict[str, Any]:
        return {
            "instanceId": self.instance_id,
            "templateId": self.template_id,
            "hostScope": self.host_scope,
            "hostRole": self.host_role,
            "buddyRole": self.buddy_role,
            "cron": self.cron,
            "timezone": self.timezone,
            "staggerMinutes": self.stagger_minutes,
        }


@dataclass(frozen=True)
class CompiledSchedulePlan:
    target_host: TargetHost
    dry_run: bool
    instances: tuple[CompiledScheduleInstance, ...]
    preflight_diff: tuple[str, ...]

    @property
    def compiled_instances(self) -> tuple[CompiledScheduleInstance, ...]:
        return self.instances

    def to_wire_dict(self) -> dict[str, Any]:
        return {
            "targetHost": self.target_host,
            "dryRun": self.dry_run,
            "instances": [instance.to_wire_dict() for instance in self.instances],
            "preflightDiff": list(self.preflight_diff),
        }


@dataclass(frozen=True)
class RollbackSnapshotReceipt:
    snapshot_path: Path
    sha256: str
    schedule_count: int
    mode: int


class SchedulerCompiler:
    """Validate and compile host-bound schedules without performing schedule writes."""

    def __init__(self, *, validator: SpecValidator | None = None) -> None:
        self.validator = validator or SpecValidator()

    def compile(
        self,
        templates: Sequence[Mapping[str, Any]],
        target_host: TargetHost = "all",
        dry_run: bool = False,
    ) -> CompiledSchedulePlan:
        if target_host not in ("primary", "auxiliary", "all"):
            raise ValueError("target_host must be 'primary', 'auxiliary', or 'all'")
        materialized = tuple(templates)
        validation = self.validator.validate_automation_set(materialized)
        if not validation.ok:
            raise ValueError(f"invalid automation set: {'; '.join(validation.messages)}")
        instances: list[CompiledScheduleInstance] = []
        for instance in validation.compiled_instances:
            if target_host != "all" and instance.host_role != target_host:
                continue
            instances.append(self._materialize(instance))
        # SpecValidator emits templates in source order and each dual-host pair as
        # primary then auxiliary. Preserve that canonical declaration order.
        ordered = tuple(instances)
        diff = tuple(
            f"add {item.instance_id} host={item.host_role} buddy={item.buddy_role} "
            f"cron={item.cron!r} timezone={item.timezone}"
            for item in ordered
        )
        return CompiledSchedulePlan(
            target_host=target_host,
            dry_run=bool(dry_run),
            instances=ordered,
            preflight_diff=diff,
        )

    compile_schedules = compile

    @staticmethod
    def _shift_cron(cron: str, offset_minutes: int) -> str:
        return _shift_cron(cron, offset_minutes)

    @staticmethod
    def _materialize(instance: CompiledAutomationInstance) -> CompiledScheduleInstance:
        if instance.cadence_kind != "cron" or instance.cron is None:
            raise ValueError(f"unsupported non-cron runtime schedule: {instance.instance_id}")
        cron = _shift_cron(instance.cron, instance.offset_minutes)
        return CompiledScheduleInstance(
            instance_id=instance.instance_id,
            template_id=instance.template_id,
            host_scope=instance.host_scope,
            host_role=instance.host_role,  # type: ignore[arg-type]
            buddy_role=instance.buddy_role,
            cron=cron,
            timezone=instance.timezone,
            stagger_minutes=instance.offset_minutes,
        )

    def export_rollback_snapshot(
        self,
        snapshot_path: str | Path,
        existing_schedules: Sequence[Mapping[str, Any] | CompiledScheduleInstance | CompiledAutomationInstance | object],
    ) -> RollbackSnapshotReceipt:
        """Durably export a mode-0600 JSON snapshot and verify its read-back SHA-256."""
        path = Path(snapshot_path).absolute()
        parent = path.parent
        _mkdir_durably(parent)
        serializable = [_json_safe(schedule) for schedule in existing_schedules]
        body = json.dumps(
            {"schemaVersion": "rsi-spec/v1", "existingSchedules": serializable},
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        expected_sha = hashlib.sha256(body).hexdigest()

        fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=parent)
        temp_path = Path(temp_name)
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "wb", closefd=True) as stream:
                stream.write(body)
                stream.flush()
                os.fsync(stream.fileno())
            fd = -1
            os.replace(temp_path, path)
            _fsync_directory(parent)
            read_back = path.read_bytes()
            actual_sha = hashlib.sha256(read_back).hexdigest()
            if actual_sha != expected_sha or read_back != body:
                raise OSError("rollback snapshot read-back verification failed")
            parsed = json.loads(read_back.decode("utf-8"))
            if parsed.get("existingSchedules") != serializable:
                raise OSError("rollback snapshot JSON round-trip verification failed")
            mode = path.stat().st_mode & 0o777
            if mode != 0o600:
                raise OSError(f"rollback snapshot mode is not 0600: {mode:o}")
            return RollbackSnapshotReceipt(path, actual_sha, len(serializable), mode)
        finally:
            if fd >= 0:
                os.close(fd)
            if temp_path.exists():
                temp_path.unlink()


def _shift_cron(cron: str, offset_minutes: int) -> str:
    """Shift a cron only when its exact result is representable by one cron.

    A minute/hour cross-product can turn into a non-rectangular set when some
    combinations carry into the next hour or day.  Emitting separate fields
    for that shape silently changes the schedule, so this function rejects it.
    """
    parts = cron.split()
    if len(parts) != 5:
        raise ValueError(
            "Staggered cron cannot be represented losslessly as a single 5-field cron expression "
            f"(expected five fields: {cron!r})"
        )
    if type(offset_minutes) is not int:
        raise ValueError(
            "Staggered cron cannot be represented losslessly as a single 5-field cron expression "
            f"(stagger must be an exact int: {offset_minutes!r})"
        )
    minute_token, hour_token, dom, month, dow = parts
    try:
        minutes = _parse_cron_field(minute_token, 0, 59)
        hours = _parse_cron_field(hour_token, 0, 23)
        _parse_cron_field(dom, 1, 31)
        _parse_cron_field(month, 1, 12)
        dows = _parse_cron_field(dow, 0, 6, allow_dow_seven=True)
    except ValueError as exc:
        raise ValueError(
            "Staggered cron cannot be represented losslessly as a single 5-field cron expression "
            f"({cron!r}: {exc})"
        ) from exc

    shifted: set[tuple[int, int, int]] = set()
    for hour in hours:
        for minute in minutes:
            total = hour * 60 + minute + offset_minutes
            day_offset, minute_of_day = divmod(total, 24 * 60)
            new_hour, new_minute = divmod(minute_of_day, 60)
            shifted.add((day_offset, new_hour, new_minute))

    day_offsets = {day for day, _, _ in shifted}
    pairs = {(hour, minute) for _, hour, minute in shifted}
    unique_hours = {hour for hour, _ in pairs}
    unique_minutes = {minute for _, minute in pairs}
    expected_pairs = {(hour, minute) for hour in unique_hours for minute in unique_minutes}
    if (
        len(day_offsets) != 1
        or not day_offsets.issubset({0, 1})
        or pairs != expected_pairs
    ):
        raise ValueError(
            "Staggered cron cannot be represented losslessly as a single 5-field cron expression "
            f"(minute/hour combinations have non-factorable day carry: {cron!r} + {offset_minutes}m)"
        )

    day_offset = next(iter(day_offsets))
    if day_offset != 0 and (dom != "*" or month != "*"):
        raise ValueError(
            "Staggered cron cannot be represented losslessly as a single 5-field cron expression "
            "(day carry requires dom='*' and month='*')"
        )

    shifted_hours = {hour for hour, _ in pairs}
    shifted_minutes = {minute for _, minute in pairs}
    # Retain a lossless stepped/ranged hour token when it remains unchanged;
    # otherwise the explicit sorted set is unambiguous and deterministic.
    shifted_hour_token = (
        hour_token if day_offset == 0 and shifted_hours == set(hours) else _format_values(shifted_hours, 0, 23)
    )
    shifted_minute_token = _format_values(shifted_minutes, 0, 59)
    shifted_dow = (
        dow
        if day_offset == 0
        else _format_values({(value + day_offset) % 7 for value in dows}, 0, 6)
    )
    return " ".join((shifted_minute_token, shifted_hour_token, dom, month, shifted_dow))


def _format_values(values: Sequence[int] | set[int], minimum: int, maximum: int) -> str:
    unique = sorted(set(values))
    if not unique:
        raise ValueError("cron field has no values")
    if len(unique) == maximum - minimum + 1:
        return "*"
    return ",".join(str(value) for value in unique)


def _json_safe(value: Any) -> Any:
    if hasattr(value, "to_wire_dict") and callable(getattr(value, "to_wire_dict")):
        return _json_safe(value.to_wire_dict())
    if is_dataclass(value) and not isinstance(value, type):
        return _json_safe(asdict(value))
    if isinstance(value, Mapping):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [_json_safe(item) for item in value]
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    raise TypeError(f"rollback snapshot contains unsupported value {type(value).__name__}")


def _mkdir_durably(path: Path) -> None:
    missing: list[Path] = []
    probe = path
    while not probe.exists():
        missing.append(probe)
        if probe.parent == probe:
            break
        probe = probe.parent
    if probe.exists() and not probe.is_dir():
        raise NotADirectoryError(str(probe))
    for directory in reversed(missing):
        directory.mkdir()
        _fsync_directory(directory.parent)
    _fsync_directory(path)


def _fsync_directory(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
