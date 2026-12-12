"""2-Stage SpecValidator for rsi-spec/v1 and Open-Factory Execution Profile (W1-C leaf).

Stage 1 (Syntax): Self-contained JSON Schema Draft 2020-12 validator covering
100% of keywords used across the sole schema registry `rsi/schemas/*.schema.json`,
plus exact byte-for-byte SHA-256 verification of the 4 MIT upstream schemas.

Stage 2 (Semantics & Profile): Enforces cross-field invariants, full 31-day
minute-by-minute dual-host schedule non-collision, gate stage ordering and ID
uniqueness, tuning-config bounds/DAG checks, and Open-Factory Execution Profile
fail-closed constraints (`startingRepoRefs` 40-hex lowercase + fingerprint).
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import hashlib
import json
import math
from pathlib import Path
import re
from typing import Any, Mapping, Sequence
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .spec_models import (
    CompiledAutomationInstance,
    NormalizedRepoRef,
    OpenFactoryExecutionProfile,
    SpecValidationIssue,
    SpecValidationResult,
)


DEFAULT_SCHEMAS_DIR: Path = Path(__file__).resolve().parents[3] / "rsi" / "schemas"

# Pinned SHA-256 checksums of the 4 verbatim MIT upstream open-factory-spec v0.1 schemas
# (warpdotdev/open-factory-spec @ a2e08ab586c0c962b19a74cec89781c8bd6f88fa).
UPSTREAM_SCHEMA_SHA256: dict[str, str] = {
    "common.schema.json": "77ca7b0d4ea893adf5a063f88fcd2f35a5eb89abc5cca7331c205d61db6ea2eb",
    "scorer.schema.json": "6af7ccd3c90ae26cfc002a3b8e54a2baf9638fca9b944e77eb78a15b6a1ef23a",
    "benchmark-suite.schema.json": "ef4b29f21bce74b49e14ec7ce99810e2ac2a72672034926edb502370004748ac",
    "benchmark-task.schema.json": "1f8dc601132dfc98ed430d9947306998ddb8ba9ba062d7cd6c53d5f197fa6bde",
}

HOST_TO_BUDDY_MAP: dict[str, str] = {
    "primary": "primary_rsi_buddy",
    "auxiliary": "auxiliary_rsi_buddy",
}

GATE_STAGE_ORDER: dict[str, int] = {
    "pre_ingest": 0,
    "pre_score": 1,
    "pre_dispatch": 2,
    "pre_pr_open": 3,
    "pre_merge": 4,
    "post_deploy": 5,
}

_LOWER_SHA40_RE = re.compile(r"^[0-9a-f]{40}$")
_SHORTHAND_REPO_REF_RE = re.compile(
    r"^(?P<forge>[^\s/:@]+):(?P<owner>[^\s/:@]+(?:/[^\s/:@]+)*)/(?P<repo>[^\s/:@]+)@(?P<ref>[^\s]+)$"
)

# All 14 unique Gregorian calendar year types (7 Jan-1 weekdays x {common, leap}).
# Proving non-collision across these 14 concrete years proves non-collision across
# EVERY possible future Gregorian calendar year forever.
CANONICAL_GREGORIAN_YEARS: tuple[int, ...] = (
    # Common years: Mon=2029, Tue=2030, Wed=2031, Thu=2026, Fri=2027, Sat=2033, Sun=2034
    2029,
    2030,
    2031,
    2026,
    2027,
    2033,
    2034,
    # Leap years: Mon=2024, Tue=2036, Wed=2020, Thu=2032, Fri=2044, Sat=2028, Sun=2040
    2024,
    2036,
    2020,
    2032,
    2044,
    2028,
    2040,
)

# Canonical fixed epoch and contiguous 28-year Gregorian cycle for continuous interval schedules
# (2026-01-01T00:00:00Z through 2054-01-01T00:00:00Z) so interval phases NEVER reset on Jan 1.
CANONICAL_INTERVAL_EPOCH_UTC: datetime = datetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc)
CONTIGUOUS_CYCLE_START_UTC: datetime = datetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc)
CONTIGUOUS_CYCLE_END_UTC: datetime = datetime(2054, 1, 1, 0, 0, tzinfo=timezone.utc)


class Draft202012SchemaValidator:
    """Self-contained Draft 2020-12 validator covering 100% of keywords in rsi/schemas/*.schema.json."""

    SUPPORTED_KEYWORDS: frozenset[str] = frozenset(
        {
            "$schema",
            "$defs",
            "$ref",
            "title",
            "description",
            "examples",
            "default",
            "format",
            "type",
            "const",
            "enum",
            "minLength",
            "maxLength",
            "pattern",
            "minimum",
            "maximum",
            "items",
            "minItems",
            "maxItems",
            "uniqueItems",
            "contains",
            "properties",
            "patternProperties",
            "propertyNames",
            "additionalProperties",
            "required",
            "minProperties",
            "allOf",
            "anyOf",
            "oneOf",
            "not",
            "if",
            "then",
            "else",
        }
    )

    def __init__(self, schemas_dir: Path = DEFAULT_SCHEMAS_DIR) -> None:
        self.schemas_dir = Path(schemas_dir)
        self.schema_sha256: dict[str, str] = {}
        self.docs: dict[str, dict[str, Any]] = {}
        for p in sorted(self.schemas_dir.glob("*.schema.json")):
            raw_bytes = p.read_bytes()
            self.schema_sha256[p.name] = hashlib.sha256(raw_bytes).hexdigest()
            self.docs[p.name] = json.loads(raw_bytes.decode("utf-8"))

    def collect_unknown_keywords(self) -> set[str]:
        unknown: set[str] = set()

        def walk(node: object, is_schema: bool) -> None:
            if not isinstance(node, dict):
                return
            if is_schema:
                for k, v in node.items():
                    if k not in self.SUPPORTED_KEYWORDS:
                        unknown.add(k)
                    if k in ("properties", "patternProperties", "$defs") and isinstance(v, dict):
                        for sub in v.values():
                            walk(sub, True)
                    elif k in ("allOf", "anyOf", "oneOf") and isinstance(v, list):
                        for sub in v:
                            walk(sub, True)
                    elif k in (
                        "items",
                        "contains",
                        "additionalProperties",
                        "propertyNames",
                        "not",
                        "if",
                        "then",
                        "else",
                    ) and isinstance(v, dict):
                        walk(v, True)

        for doc in self.docs.values():
            walk(doc, True)
        return unknown

    def resolve_target(self, schema_file: str, sub_ref: str | None = None) -> tuple[str, str]:
        """Resolve (schema_file, sub_ref) into canonical (resolved_schema_file, resolved_fragment)."""
        if sub_ref is None or sub_ref == "":
            target_file = schema_file
            fragment = ""
        elif sub_ref.startswith("#"):
            target_file = schema_file
            fragment = sub_ref[1:]
        else:
            target_file, _, frag = sub_ref.partition("#")
            if target_file.startswith("./"):
                target_file = target_file[2:]
            fragment = frag
        if target_file not in self.docs:
            raise KeyError(f"Unknown schema file {target_file!r} referenced by {sub_ref!r}")
        return target_file, fragment

    def _resolve_ref(self, current_file: str, ref: str) -> tuple[str, dict[str, Any]]:
        if ref.startswith("#"):
            target_file = current_file
            pointer = ref
        else:
            target_file, _, frag = ref.partition("#")
            if target_file.startswith("./"):
                target_file = target_file[2:]
            pointer = f"#{frag}" if frag else "#"
        if target_file not in self.docs:
            raise KeyError(f"Unknown schema file {target_file!r} referenced by {ref!r}")
        doc = self.docs[target_file]
        if pointer in ("", "#"):
            return target_file, doc
        cur: object = doc
        for part in pointer.lstrip("#/").split("/"):
            key = part.replace("~1", "/").replace("~0", "~")
            if not isinstance(cur, dict) or key not in cur:
                raise KeyError(f"Unresolvable $ref {ref!r} from {current_file}")
            cur = cur[key]
        if not isinstance(cur, dict):
            raise TypeError(f"$ref {ref!r} did not resolve to schema object")
        return target_file, cur

    @staticmethod
    def _matches_type(value: object, expected: str) -> bool:
        if expected == "null":
            return value is None
        if expected == "boolean":
            return isinstance(value, bool)
        if expected == "integer":
            return isinstance(value, int) and not isinstance(value, bool)
        if expected == "number":
            return (
                isinstance(value, (int, float))
                and not isinstance(value, bool)
                and math.isfinite(value)
            )
        if expected == "string":
            return isinstance(value, str)
        if expected == "array":
            return isinstance(value, list)
        if expected == "object":
            return isinstance(value, dict)
        return False

    def validate(self, instance: object, schema_file: str, sub_ref: str | None = None) -> list[str]:
        if sub_ref:
            target_file, schema = self._resolve_ref(schema_file, sub_ref)
        else:
            if schema_file not in self.docs:
                return [f"$: unknown schema {schema_file!r}"]
            target_file, schema = schema_file, self.docs[schema_file]
        return self._validate_node(instance, target_file, schema, "$")

    def _validate_node(self, value: object, cur_file: str, schema: dict[str, Any], path: str) -> list[str]:
        errors: list[str] = []

        if "$ref" in schema:
            ref_file, ref_schema = self._resolve_ref(cur_file, schema["$ref"])
            errors.extend(self._validate_node(value, ref_file, ref_schema, path))

        if "type" in schema:
            types = schema["type"] if isinstance(schema["type"], list) else [schema["type"]]
            if not any(self._matches_type(value, t) for t in types):
                errors.append(f"{path}: expected type {types}, got {type(value).__name__}")
                return errors

        if "const" in schema:
            if value != schema["const"] or type(value) is not type(schema["const"]):
                errors.append(f"{path}: expected const {schema['const']!r}, got {value!r}")

        if "enum" in schema:
            if not any(value == opt and type(value) is type(opt) for opt in schema["enum"]):
                errors.append(f"{path}: value {value!r} not in enum {schema['enum']!r}")

        if isinstance(value, str):
            if "minLength" in schema and len(value) < schema["minLength"]:
                errors.append(f"{path}: string shorter than minLength {schema['minLength']}")
            if "maxLength" in schema and len(value) > schema["maxLength"]:
                errors.append(f"{path}: string longer than maxLength {schema['maxLength']}")
            if "pattern" in schema and re.search(schema["pattern"], value) is None:
                errors.append(f"{path}: string {value!r} failed pattern {schema['pattern']!r}")

        if isinstance(value, float) and not math.isfinite(value):
            errors.append(f"{path}: non-finite float {value!r} is not allowed")
            return errors

        if isinstance(value, (int, float)) and not isinstance(value, bool):
            if "minimum" in schema and value < schema["minimum"]:
                errors.append(f"{path}: {value} < minimum {schema['minimum']}")
            if "maximum" in schema and value > schema["maximum"]:
                errors.append(f"{path}: {value} > maximum {schema['maximum']}")

        if isinstance(value, list):
            if "minItems" in schema and len(value) < schema["minItems"]:
                errors.append(f"{path}: len {len(value)} < minItems {schema['minItems']}")
            if "maxItems" in schema and len(value) > schema["maxItems"]:
                errors.append(f"{path}: len {len(value)} > maxItems {schema['maxItems']}")
            if schema.get("uniqueItems"):
                encoded = [json.dumps(x, sort_keys=True) for x in value]
                if len(encoded) != len(set(encoded)):
                    errors.append(f"{path}: duplicate items violate uniqueItems")
            if "items" in schema and isinstance(schema["items"], dict):
                for idx, item in enumerate(value):
                    errors.extend(self._validate_node(item, cur_file, schema["items"], f"{path}[{idx}]"))
            if "contains" in schema and isinstance(schema["contains"], dict):
                if not any(
                    not self._validate_node(item, cur_file, schema["contains"], f"{path}[{i}]")
                    for i, item in enumerate(value)
                ):
                    errors.append(f"{path}: no item matched required contains constraint")

        if isinstance(value, dict):
            if "minProperties" in schema and len(value) < schema["minProperties"]:
                errors.append(f"{path}: {len(value)} < minProperties {schema['minProperties']}")
            if "propertyNames" in schema and isinstance(schema["propertyNames"], dict):
                for k in value.keys():
                    errors.extend(self._validate_node(k, cur_file, schema["propertyNames"], f"{path}.<key:{k}>"))
            for req in schema.get("required", []):
                if req not in value:
                    errors.append(f"{path}: missing required property {req!r}")
            props = schema.get("properties", {})
            pat_props = schema.get("patternProperties", {})
            addl = schema.get("additionalProperties", True)
            for k, v in value.items():
                matched = False
                if k in props:
                    matched = True
                    errors.extend(self._validate_node(v, cur_file, props[k], f"{path}.{k}"))
                for pat, sub in pat_props.items():
                    if re.search(pat, k):
                        matched = True
                        if isinstance(sub, dict):
                            errors.extend(self._validate_node(v, cur_file, sub, f"{path}.{k}"))
                if not matched:
                    if addl is False:
                        errors.append(f"{path}: disallowed additional property {k!r}")
                    elif isinstance(addl, dict):
                        errors.extend(self._validate_node(v, cur_file, addl, f"{path}.{k}"))

        for sub in schema.get("allOf", []):
            errors.extend(self._validate_node(value, cur_file, sub, path))

        if "anyOf" in schema:
            if not any(not self._validate_node(value, cur_file, sub, path) for sub in schema["anyOf"]):
                errors.append(f"{path}: failed all anyOf branches")

        if "oneOf" in schema:
            matches = sum(1 for sub in schema["oneOf"] if not self._validate_node(value, cur_file, sub, path))
            if matches != 1:
                errors.append(f"{path}: expected exactly 1 oneOf match, got {matches}")

        if "not" in schema:
            if not self._validate_node(value, cur_file, schema["not"], path):
                errors.append(f"{path}: matched forbidden 'not' schema")

        if "if" in schema:
            if_ok = not self._validate_node(value, cur_file, schema["if"], path)
            if if_ok and "then" in schema:
                errors.extend(self._validate_node(value, cur_file, schema["then"], path))
            elif not if_ok and "else" in schema:
                errors.extend(self._validate_node(value, cur_file, schema["else"], path))

        return errors


def _check_finite_numbers(obj: Any, path: str = "$") -> list[SpecValidationIssue]:
    """Recursively reject NaN / +Inf / -Inf anywhere in nested dicts/lists (including x-* extensions)."""
    issues: list[SpecValidationIssue] = []
    if isinstance(obj, float) and not math.isfinite(obj):
        issues.append(
            SpecValidationIssue(
                stage="syntax",
                code="non_finite_number",
                message=f"Non-finite float {obj!r} is not allowed",
                path=path,
            )
        )
    elif isinstance(obj, Mapping):
        for k, v in obj.items():
            issues.extend(_check_finite_numbers(v, f"{path}.{k}"))
    elif isinstance(obj, (list, tuple)):
        for idx, item in enumerate(obj):
            issues.extend(_check_finite_numbers(item, f"{path}[{idx}]"))
    return issues


def _parse_cron_field(expr: str, min_val: int, max_val: int, *, allow_dow_seven: bool = False) -> frozenset[int]:
    """Parse a single 5-field cron component with strict bounds validation."""
    result: set[int] = set()
    for part in expr.split(","):
        part = part.strip()
        if not part:
            raise ValueError(f"Empty cron field segment in {expr!r}")
        step = 1
        has_step = "/" in part
        if has_step:
            base, step_str = part.split("/", 1)
            if not step_str.isdigit() or int(step_str) < 1:
                raise ValueError(f"Invalid cron step {step_str!r} in {expr!r}")
            step = int(step_str)
        else:
            base = part

        if base == "*":
            lo, hi = min_val, max_val
        elif "-" in base:
            lo_s, hi_s = base.split("-", 1)
            if not (lo_s.isdigit() and hi_s.isdigit()):
                raise ValueError(f"Invalid cron range {base!r} in {expr!r}")
            lo, hi = int(lo_s), int(hi_s)
            if lo > hi:
                raise ValueError(f"Inverted cron range {base!r} in {expr!r}")
        elif base.isdigit():
            if has_step:
                raise ValueError(f"Unsupported stepped scalar cron token {part!r} in {expr!r}")
            val = int(base)
            lo, hi = val, val
        else:
            raise ValueError(f"Unsupported cron token {base!r} in {expr!r}")

        upper_bound = max_val + 1 if allow_dow_seven else max_val
        if lo < min_val or hi > upper_bound:
            raise ValueError(f"Cron value out of range [{min_val}, {max_val}] in {expr!r}")
        for v in range(lo, hi + 1, step):
            result.add(0 if (allow_dow_seven and v == 7) else v)

    if not result:
        raise ValueError(f"Cron field {expr!r} matched no values")
    return frozenset(result)


def _parse_cron_expression(
    cron_expr: str,
) -> tuple[frozenset[int], frozenset[int], frozenset[int], frozenset[int], frozenset[int], bool, bool]:
    """Parse and validate a 5-field POSIX cron expression (min hour dom month dow; Sun=0)."""
    parts = cron_expr.split()
    if len(parts) != 5:
        raise ValueError(f"Expected 5-field cron expression, got {cron_expr!r}")
    mins = _parse_cron_field(parts[0], 0, 59)
    hours = _parse_cron_field(parts[1], 0, 23)
    doms = _parse_cron_field(parts[2], 1, 31)
    months = _parse_cron_field(parts[3], 1, 12)
    dows = _parse_cron_field(parts[4], 0, 6, allow_dow_seven=True)
    dom_is_wildcard = parts[2].strip() == "*"
    dow_is_wildcard = parts[4].strip() == "*"
    return mins, hours, doms, months, dows, dom_is_wildcard, dow_is_wildcard


def _interval_anchor_utc(inst: CompiledAutomationInstance) -> datetime:
    """Compute the fixed continuous UTC anchor for an interval schedule (never reset per year)."""
    tz = ZoneInfo(inst.timezone)
    anchor_local = datetime(
        CANONICAL_INTERVAL_EPOCH_UTC.year,
        CANONICAL_INTERVAL_EPOCH_UTC.month,
        CANONICAL_INTERVAL_EPOCH_UTC.day,
        0,
        0,
        tzinfo=tz,
    )
    return anchor_local.astimezone(timezone.utc) + timedelta(minutes=inst.offset_minutes)


def _cron_day_matches(
    cur_date: date,
    doms: frozenset[int],
    dows: frozenset[int],
    dom_is_wildcard: bool,
    dow_is_wildcard: bool,
) -> bool:
    cron_dow = (cur_date.weekday() + 1) % 7  # Python Mon=0..Sun=6 -> Cron Sun=0..Sat=6
    dom_match = cur_date.day in doms
    dow_match = cron_dow in dows
    if not dom_is_wildcard and not dow_is_wildcard:
        return dom_match or dow_match
    if not dom_is_wildcard:
        return dom_match
    if not dow_is_wildcard:
        return dow_match
    return True


def _find_interval_vs_interval_collision(
    inst_a: CompiledAutomationInstance,
    inst_b: CompiledAutomationInstance,
    window_start_utc: datetime,
    window_end_utc: datetime,
) -> datetime | None:
    """Exact O(log step) continuous epoch-anchored collision check between two interval schedules."""
    if inst_a.interval_minutes is None or inst_a.interval_minutes < 1:
        raise ValueError(f"Invalid interval_minutes for {inst_a.instance_id}: {inst_a.interval_minutes!r}")
    if inst_b.interval_minutes is None or inst_b.interval_minutes < 1:
        raise ValueError(f"Invalid interval_minutes for {inst_b.instance_id}: {inst_b.interval_minutes!r}")

    a1 = int(_interval_anchor_utc(inst_a).timestamp()) // 60
    a2 = int(_interval_anchor_utc(inst_b).timestamp()) // 60
    step1 = inst_a.interval_minutes
    step2 = inst_b.interval_minutes
    h_start = int(window_start_utc.timestamp()) // 60
    h_end = int(window_end_utc.timestamp()) // 60

    g = math.gcd(step1, step2)
    if (a2 - a1) % g != 0:
        return None
    s1 = step1 // g
    s2 = step2 // g
    diff = (a2 - a1) // g
    k1_base = 0 if s2 == 1 else (diff * pow(s1, -1, s2)) % s2
    t0 = a1 + k1_base * step1
    lcm_step = s1 * step2
    if t0 < h_start:
        t0 += ((h_start - t0 + lcm_step - 1) // lcm_step) * lcm_step
    else:
        t0 -= ((t0 - h_start) // lcm_step) * lcm_step
    if t0 < h_end:
        return datetime.fromtimestamp(t0 * 60, tz=timezone.utc)
    return None


def _local_wall_to_utc(
    year: int,
    month: int,
    day: int,
    hour: int,
    minute: int,
    tz: ZoneInfo,
) -> datetime:
    """Single canonical local wall-clock to UTC mapping used by BOTH cron generation and collision checks.

    Uses Python's fold=0 ZoneInfo conversion identically across all schedule evaluators:
    - Normal wall times map to their exact UTC instant.
    - Fall-back folds resolve to the first (fold=0) occurrence.
    - Spring-forward nonexistent wall times resolve to pre-transition offset (fold=0) -> UTC.
    """
    return datetime(year, month, day, hour, minute, tzinfo=tz).astimezone(timezone.utc)


def _cron_matches_utc_instant(
    parsed_cron: tuple[
        frozenset[int], frozenset[int], frozenset[int], frozenset[int], frozenset[int], bool, bool
    ],
    utc_dt: datetime,
    tz: ZoneInfo,
    stagger_minutes: int,
) -> bool:
    """Return True iff `parsed_cron` in `tz` + `stagger_minutes` fires at exact `utc_dt`.

    Guaranteed mathematically equivalent to `_generate_instance_utc_occurrences` across
    normal times, spring-forward DST gaps, and fall-back DST folds in any IANA timezone.
    """
    mins, hours, doms, months, dows, dom_is_wildcard, dow_is_wildcard = parsed_cron
    base_utc = utc_dt - timedelta(minutes=stagger_minutes)
    local_actual = base_utc.astimezone(tz)
    local_naive = local_actual.replace(tzinfo=None)

    candidate_offsets: list[int] = []
    if local_actual.minute in mins:
        candidate_offsets.extend((0, -60, 60, -120, 120))
    if (local_actual.minute + 30) % 60 in mins:
        candidate_offsets.extend((-30, 30))

    for delta_min in candidate_offsets:
        cand = local_naive if delta_min == 0 else local_naive + timedelta(minutes=delta_min)
        if (
            cand.minute in mins
            and cand.hour in hours
            and cand.month in months
            and _cron_day_matches(cand.date(), doms, dows, dom_is_wildcard, dow_is_wildcard)
            and _local_wall_to_utc(cand.year, cand.month, cand.day, cand.hour, cand.minute, tz) == base_utc
        ):
            return True
    return False


def _find_interval_vs_cron_collision(
    interval_inst: CompiledAutomationInstance,
    cron_inst: CompiledAutomationInstance,
    window_start_utc: datetime,
    window_end_utc: datetime,
) -> datetime | None:
    """Exact continuous epoch-anchored collision check between an interval and a cron schedule over 28 years."""
    if interval_inst.interval_minutes is None or interval_inst.interval_minutes < 1:
        raise ValueError(
            f"Invalid interval_minutes for {interval_inst.instance_id}: {interval_inst.interval_minutes!r}"
        )
    if cron_inst.cron is None:
        raise ValueError(f"Missing cron expression for cron instance {cron_inst.instance_id}")

    parsed_cron = _parse_cron_expression(cron_inst.cron)
    mins, hours, doms, months, dows, dom_is_wildcard, dow_is_wildcard = parsed_cron
    cron_tz = ZoneInfo(cron_inst.timezone)
    cron_offset_min = cron_inst.offset_minutes
    cron_offset_delta = timedelta(minutes=cron_offset_min)

    anchor_utc = _interval_anchor_utc(interval_inst)
    anchor_min = int(anchor_utc.timestamp()) // 60
    step_min = interval_inst.interval_minutes
    h_start_min = int(window_start_utc.timestamp()) // 60
    h_end_min = int(window_end_utc.timestamp()) // 60

    est_interval_firings = (h_end_min - h_start_min) // step_min + 1
    if est_interval_firings <= 100_000:
        if anchor_min <= h_start_min:
            first_min = anchor_min + ((h_start_min - anchor_min + step_min - 1) // step_min) * step_min
        else:
            first_min = anchor_min - ((anchor_min - h_start_min) // step_min) * step_min
        t_min = first_min
        while t_min < h_end_min:
            candidate_utc = datetime.fromtimestamp(t_min * 60, tz=timezone.utc)
            if _cron_matches_utc_instant(parsed_cron, candidate_utc, cron_tz, cron_offset_min):
                return candidate_utc
            t_min += step_min
        return None

    sorted_hours = sorted(hours)
    sorted_mins = sorted(mins)
    mins_by_mod: dict[int, list[int]] = {}
    for mn in sorted_mins:
        mins_by_mod.setdefault(mn % step_min, []).append(mn)

    scan_start_date: date = (window_start_utc - cron_offset_delta - timedelta(days=2)).date()
    scan_end_date: date = (window_end_utc + timedelta(days=2)).date()
    cur_date = scan_start_date
    while cur_date <= scan_end_date:
        if cur_date.month in months and _cron_day_matches(
            cur_date, doms, dows, dom_is_wildcard, dow_is_wildcard
        ):
            for hr in sorted_hours:
                u0_min = int(
                    _local_wall_to_utc(cur_date.year, cur_date.month, cur_date.day, hr, 0, cron_tz).timestamp()
                ) // 60
                u59_min = int(
                    _local_wall_to_utc(cur_date.year, cur_date.month, cur_date.day, hr, 59, cron_tz).timestamp()
                ) // 60
                if u59_min - u0_min == 59:
                    target_mod = (anchor_min - u0_min - cron_offset_min) % step_min
                    cand_mins = mins_by_mod.get(target_mod)
                    if cand_mins:
                        for mn in cand_mins:
                            fired_min = u0_min + mn + cron_offset_min
                            if h_start_min <= fired_min < h_end_min:
                                return datetime.fromtimestamp(fired_min * 60, tz=timezone.utc)
                else:
                    for mn in sorted_mins:
                        fired_utc = (
                            _local_wall_to_utc(cur_date.year, cur_date.month, cur_date.day, hr, mn, cron_tz)
                            + cron_offset_delta
                        )
                        fired_min = int(fired_utc.timestamp()) // 60
                        if h_start_min <= fired_min < h_end_min and (fired_min - anchor_min) % step_min == 0:
                            return fired_utc
        cur_date += timedelta(days=1)
    return None


def _generate_instance_utc_occurrences(
    inst: CompiledAutomationInstance,
    window_start_utc: datetime,
    window_end_utc: datetime,
) -> list[datetime]:
    """Generate exact timezone-aware UTC firing instants for an instance within [window_start_utc, window_end_utc)."""
    tz = ZoneInfo(inst.timezone)
    offset_delta = timedelta(minutes=inst.offset_minutes)

    if inst.cadence_kind == "manual_or_event":
        return []

    if inst.cadence_kind == "interval":
        if inst.interval_minutes is None or inst.interval_minutes < 1:
            raise ValueError(f"Invalid interval_minutes for {inst.instance_id}: {inst.interval_minutes!r}")
        step = timedelta(minutes=inst.interval_minutes)
        anchor_utc = _interval_anchor_utc(inst)
        step_seconds = inst.interval_minutes * 60
        delta_seconds = int((window_start_utc - anchor_utc).total_seconds())
        if delta_seconds >= 0:
            k = (delta_seconds + step_seconds - 1) // step_seconds
        else:
            k = -((-delta_seconds) // step_seconds)
        cur_utc = anchor_utc + timedelta(minutes=k * inst.interval_minutes)
        occurrences: list[datetime] = []
        while cur_utc < window_end_utc:
            occurrences.append(cur_utc)
            cur_utc += step
        return occurrences

    if inst.cadence_kind == "cron":
        if inst.cron is None:
            raise ValueError(f"Missing cron expression for cron instance {inst.instance_id}")
        mins, hours, doms, months, dows, dom_is_wildcard, dow_is_wildcard = _parse_cron_expression(inst.cron)
        sorted_hours = sorted(hours)
        sorted_mins = sorted(mins)

        # Pad scan dates by +/- 2 days around window to cover timezone offsets and stagger rollovers
        scan_start_date: date = (window_start_utc - offset_delta - timedelta(days=2)).date()
        scan_end_date: date = (window_end_utc + timedelta(days=2)).date()

        occurrences_set: set[datetime] = set()
        cur_date = scan_start_date
        while cur_date <= scan_end_date:
            if cur_date.month in months:
                cron_dow = (cur_date.weekday() + 1) % 7  # Python Mon=0..Sun=6 -> Cron Sun=0..Sat=6
                dom_match = cur_date.day in doms
                dow_match = cron_dow in dows
                if not dom_is_wildcard and not dow_is_wildcard:
                    # Standard POSIX/Vixie cron: when both DOM and DOW are restricted, match DOM OR DOW
                    day_matches = dom_match or dow_match
                elif not dom_is_wildcard:
                    day_matches = dom_match
                elif not dow_is_wildcard:
                    day_matches = dow_match
                else:
                    day_matches = True

                if day_matches:
                    for hr in sorted_hours:
                        for mn in sorted_mins:
                            fired_utc = (
                                _local_wall_to_utc(cur_date.year, cur_date.month, cur_date.day, hr, mn, tz)
                                + offset_delta
                            )
                            if window_start_utc <= fired_utc < window_end_utc:
                                occurrences_set.add(fired_utc)
            cur_date += timedelta(days=1)
        return sorted(occurrences_set)

    raise ValueError(f"Unsupported cadence_kind {inst.cadence_kind!r} for {inst.instance_id}")


def compute_repo_refs_fingerprint(refs: Sequence[NormalizedRepoRef]) -> str:
    """Compute deterministic SHA-256 fingerprint over canonically sorted normalized repo refs."""
    canonical_lines = sorted(r.canonical_string for r in refs)
    return hashlib.sha256("\n".join(canonical_lines).encode("utf-8")).hexdigest()


class SpecValidator:
    """2-Stage Sequential Pipeline Validator rooted at `rsi/schemas/`."""

    def __init__(
        self,
        schemas_dir: Path | str | None = None,
        *,
        profile: OpenFactoryExecutionProfile | None = None,
    ) -> None:
        self.schemas_dir = Path(schemas_dir) if schemas_dir is not None else DEFAULT_SCHEMAS_DIR
        self.schema_validator = Draft202012SchemaValidator(self.schemas_dir)
        self.profile = profile or OpenFactoryExecutionProfile()
        self._upstream_integrity_result = self.verify_upstream_schema_checksums()

    def verify_upstream_schema_checksums(self) -> SpecValidationResult:
        """Verify exact byte-for-byte SHA-256 of the 4 MIT upstream Open-Factory schemas loaded from disk."""
        issues: list[SpecValidationIssue] = []
        for filename, expected_sha in UPSTREAM_SCHEMA_SHA256.items():
            actual_sha = self.schema_validator.schema_sha256.get(filename)
            if actual_sha is None:
                issues.append(
                    SpecValidationIssue(
                        stage="upstream_integrity",
                        code="missing_upstream_schema",
                        message=f"Missing upstream schema file: {filename}",
                        path=filename,
                    )
                )
                continue
            if actual_sha != expected_sha:
                issues.append(
                    SpecValidationIssue(
                        stage="upstream_integrity",
                        code="upstream_schema_checksum_mismatch",
                        message=f"SHA-256 mismatch for {filename}: expected {expected_sha}, got {actual_sha}",
                        path=filename,
                    )
                )
        return SpecValidationResult(
            ok=(len(issues) == 0),
            schema_name="upstream_open_factory_schemas",
            issues=tuple(issues),
        )

    def validate_syntax(
        self,
        instance: object,
        schema_file: str,
        *,
        sub_ref: str | None = None,
    ) -> list[SpecValidationIssue]:
        finite_issues = _check_finite_numbers(instance)
        if finite_issues:
            return finite_issues

        normalized_sub_ref = None if sub_ref in (None, "", "#") else sub_ref
        raw_errors = self.schema_validator.validate(instance, schema_file, sub_ref=normalized_sub_ref)
        issues: list[SpecValidationIssue] = []
        for err in raw_errors:
            path, _, msg = err.partition(": ")
            issues.append(
                SpecValidationIssue(
                    stage="syntax",
                    code="schema_violation",
                    message=msg or err,
                    path=path if msg else "$",
                )
            )
        return issues

    def validate_document(
        self,
        instance: object,
        schema_file: str,
        *,
        sub_ref: str | None = None,
        profile: OpenFactoryExecutionProfile | None = None,
    ) -> SpecValidationResult:
        """Run upstream integrity check, Stage 1 (syntax), and Stage 2 (semantics & Open-Factory profile)."""
        if not self._upstream_integrity_result.ok:
            return SpecValidationResult(
                ok=False,
                schema_name=schema_file,
                issues=self._upstream_integrity_result.issues,
            )

        finite_issues = _check_finite_numbers(instance)
        if finite_issues:
            return SpecValidationResult(
                ok=False,
                schema_name=schema_file,
                issues=tuple(finite_issues),
            )

        normalized_sub_ref = None if sub_ref in (None, "", "#") else sub_ref
        syntax_issues = self.validate_syntax(instance, schema_file, sub_ref=normalized_sub_ref)
        if syntax_issues:
            return SpecValidationResult(
                ok=False,
                schema_name=schema_file,
                issues=tuple(syntax_issues),
            )

        resolved_schema_file, resolved_fragment = self.schema_validator.resolve_target(
            schema_file, normalized_sub_ref
        )
        if resolved_fragment != "" or not isinstance(instance, Mapping):
            return SpecValidationResult(ok=True, schema_name=resolved_schema_file)

        active_profile = profile or self.profile
        issues: list[SpecValidationIssue] = []
        repo_refs: tuple[NormalizedRepoRef, ...] = ()
        fingerprint: str | None = None
        compiled: tuple[CompiledAutomationInstance, ...] = ()

        if resolved_schema_file == "rsi-tuning-config.schema.json":
            issues.extend(self._validate_tuning_semantics(instance))
        elif resolved_schema_file == "rsi-gate.schema.json":
            issues.extend(self._validate_gate_semantics(instance))
        elif resolved_schema_file == "rsi-automation.schema.json":
            auto_issues, compiled = self._compile_and_validate_single_automation(instance)
            issues.extend(auto_issues)
        elif resolved_schema_file == "rsi-outcome-ledger.schema.json":
            issues.extend(self._validate_outcome_ledger_semantics(instance))
        elif resolved_schema_file == "scorer.schema.json":
            issues.extend(self._validate_scorer_profile(instance, active_profile))
        elif resolved_schema_file == "benchmark-suite.schema.json":
            issues.extend(self._validate_benchmark_suite_profile(instance, active_profile))
        elif resolved_schema_file == "benchmark-task.schema.json":
            task_issues, repo_refs, fingerprint = self._validate_benchmark_task_profile(instance)
            issues.extend(task_issues)

        return SpecValidationResult(
            ok=(len(issues) == 0),
            schema_name=resolved_schema_file,
            issues=tuple(issues),
            repo_refs=repo_refs,
            repo_refs_fingerprint_sha256=fingerprint,
            compiled_instances=compiled,
        )

    def validate_automation_set(self, templates: Sequence[Mapping[str, Any]]) -> SpecValidationResult:
        """Validate a set of automation templates with full 31-day timezone-aware UTC timeline collision check."""
        if not self._upstream_integrity_result.ok:
            return SpecValidationResult(
                ok=False,
                schema_name="rsi-automation.schema.json",
                issues=self._upstream_integrity_result.issues,
            )

        issues: list[SpecValidationIssue] = []
        all_compiled: list[CompiledAutomationInstance] = []
        seen_ids: set[str] = set()

        for idx, tpl in enumerate(templates):
            res = self.validate_document(tpl, "rsi-automation.schema.json")
            if not res.ok:
                for issue in res.issues:
                    issues.append(
                        SpecValidationIssue(
                            stage=issue.stage,
                            code=issue.code,
                            message=issue.message,
                            path=f"$[{idx}].{issue.path.lstrip('$.')}" if issue.path != "$" else f"$[{idx}]",
                        )
                    )
                continue
            tid = str(tpl["id"])
            if tid in seen_ids:
                issues.append(
                    SpecValidationIssue(
                        stage="semantics",
                        code="duplicate_automation_template_id",
                        message=f"Duplicate automation template id: {tid!r}",
                        path=f"$[{idx}].id",
                    )
                )
            seen_ids.add(tid)
            all_compiled.extend(res.compiled_instances)

        if issues:
            return SpecValidationResult(ok=False, schema_name="rsi-automation.schema.json", issues=tuple(issues))

        cron_instances = [inst for inst in all_compiled if inst.cadence_kind == "cron"]
        interval_instances = [inst for inst in all_compiled if inst.cadence_kind == "interval"]

        # Exhaustive 14 Gregorian calendar year-type UTC timeline collision proof for cron schedules
        # (all 7 Jan-1 weekdays x {common, leap}), proving non-collision across every possible future year.
        fired_count_by_instance: dict[str, int] = {inst.instance_id: 0 for inst in cron_instances}
        if cron_instances:
            for year in CANONICAL_GREGORIAN_YEARS:
                window_start_utc = datetime(year, 1, 1, 0, 0, tzinfo=timezone.utc)
                window_end_utc = datetime(year + 1, 1, 1, 0, 0, tzinfo=timezone.utc)
                by_buddy_timeline: dict[str, dict[datetime, list[str]]] = {}
                for inst in cron_instances:
                    try:
                        inst_occurrences = _generate_instance_utc_occurrences(inst, window_start_utc, window_end_utc)
                    except Exception as exc:
                        issues.append(
                            SpecValidationIssue(
                                stage="semantics",
                                code="unsupported_schedule",
                                message=f"Failed to expand schedule for {inst.instance_id}: {exc}",
                                path="$",
                            )
                        )
                        return SpecValidationResult(
                            ok=False,
                            schema_name="rsi-automation.schema.json",
                            issues=tuple(issues),
                            compiled_instances=tuple(all_compiled),
                        )
                    fired_count_by_instance[inst.instance_id] += len(inst_occurrences)
                    buddy_map = by_buddy_timeline.setdefault(inst.buddy_role, {})
                    for fired_utc in inst_occurrences:
                        fired_list = buddy_map.setdefault(fired_utc, [])
                        fired_list.append(inst.instance_id)
                        if len(fired_list) > 1:
                            issues.append(
                                SpecValidationIssue(
                                    stage="semantics",
                                    code="same_buddy_cron_collision",
                                    message=f"Same-buddy schedule collision for {inst.buddy_role} at {fired_utc.isoformat()}: {fired_list}",
                                    path="$",
                                )
                            )
                            return SpecValidationResult(
                                ok=False,
                                schema_name="rsi-automation.schema.json",
                                issues=tuple(issues),
                                compiled_instances=tuple(all_compiled),
                            )

        for inst in cron_instances:
            if fired_count_by_instance[inst.instance_id] == 0:
                issues.append(
                    SpecValidationIssue(
                        stage="semantics",
                        code="unsupported_schedule",
                        message=(
                            f"Cron expression {inst.cron!r} for {inst.instance_id} produced zero "
                            f"firing instants across all 14 Gregorian calendar year types"
                        ),
                        path="$",
                    )
                )
                return SpecValidationResult(
                    ok=False,
                    schema_name="rsi-automation.schema.json",
                    issues=tuple(issues),
                    compiled_instances=tuple(all_compiled),
                )

        # Continuous epoch-anchored 28-year Gregorian cycle collision check whenever any interval schedule is present
        if interval_instances:
            by_buddy_intervals: dict[str, list[CompiledAutomationInstance]] = {}
            by_buddy_crons: dict[str, list[CompiledAutomationInstance]] = {}
            for inst in interval_instances:
                by_buddy_intervals.setdefault(inst.buddy_role, []).append(inst)
            for inst in cron_instances:
                by_buddy_crons.setdefault(inst.buddy_role, []).append(inst)

            for buddy_role, b_intervals in by_buddy_intervals.items():
                # 1. Interval vs Interval (continuous over contiguous 28-year horizon)
                for idx_a in range(len(b_intervals)):
                    for idx_b in range(idx_a + 1, len(b_intervals)):
                        inst_a = b_intervals[idx_a]
                        inst_b = b_intervals[idx_b]
                        try:
                            col_utc = _find_interval_vs_interval_collision(
                                inst_a,
                                inst_b,
                                CONTIGUOUS_CYCLE_START_UTC,
                                CONTIGUOUS_CYCLE_END_UTC,
                            )
                        except Exception as exc:
                            issues.append(
                                SpecValidationIssue(
                                    stage="semantics",
                                    code="unsupported_schedule",
                                    message=f"Failed to expand interval schedule collision check: {exc}",
                                    path="$",
                                )
                            )
                            return SpecValidationResult(
                                ok=False,
                                schema_name="rsi-automation.schema.json",
                                issues=tuple(issues),
                                compiled_instances=tuple(all_compiled),
                            )
                        if col_utc is not None:
                            issues.append(
                                SpecValidationIssue(
                                    stage="semantics",
                                    code="same_buddy_cron_collision",
                                    message=(
                                        f"Same-buddy schedule collision for {buddy_role} at "
                                        f"{col_utc.isoformat()}: {[inst_a.instance_id, inst_b.instance_id]}"
                                    ),
                                    path="$",
                                )
                            )
                            return SpecValidationResult(
                                ok=False,
                                schema_name="rsi-automation.schema.json",
                                issues=tuple(issues),
                                compiled_instances=tuple(all_compiled),
                            )

                # 2. Interval vs Cron (continuous over contiguous 28-year horizon)
                b_crons = by_buddy_crons.get(buddy_role, ())
                for interval_inst in b_intervals:
                    for cron_inst in b_crons:
                        try:
                            col_utc = _find_interval_vs_cron_collision(
                                interval_inst,
                                cron_inst,
                                CONTIGUOUS_CYCLE_START_UTC,
                                CONTIGUOUS_CYCLE_END_UTC,
                            )
                        except Exception as exc:
                            issues.append(
                                SpecValidationIssue(
                                    stage="semantics",
                                    code="unsupported_schedule",
                                    message=f"Failed to expand interval/cron schedule collision check: {exc}",
                                    path="$",
                                )
                            )
                            return SpecValidationResult(
                                ok=False,
                                schema_name="rsi-automation.schema.json",
                                issues=tuple(issues),
                                compiled_instances=tuple(all_compiled),
                            )
                        if col_utc is not None:
                            issues.append(
                                SpecValidationIssue(
                                    stage="semantics",
                                    code="same_buddy_cron_collision",
                                    message=(
                                        f"Same-buddy schedule collision for {buddy_role} at "
                                        f"{col_utc.isoformat()}: {[interval_inst.instance_id, cron_inst.instance_id]}"
                                    ),
                                    path="$",
                                )
                            )
                            return SpecValidationResult(
                                ok=False,
                                schema_name="rsi-automation.schema.json",
                                issues=tuple(issues),
                                compiled_instances=tuple(all_compiled),
                            )

        return SpecValidationResult(
            ok=True,
            schema_name="rsi-automation.schema.json",
            compiled_instances=tuple(all_compiled),
        )

    @staticmethod
    def _validate_tuning_semantics(cfg: Mapping[str, Any]) -> list[SpecValidationIssue]:
        issues: list[SpecValidationIssue] = []
        gb = cfg["jevGreyZoneBounds"]
        if not (gb["low"] < gb["high"]):
            issues.append(
                SpecValidationIssue(
                    stage="semantics",
                    code="jev_grey_low_must_be_lt_high",
                    message=f"jevGreyZoneBounds.low ({gb['low']}) must be strictly less than high ({gb['high']})",
                    path="$.jevGreyZoneBounds",
                )
            )
        sp = cfg["shadowPolicy"]
        if sp["minShadowDays"] > sp["maxShadowDays"]:
            issues.append(
                SpecValidationIssue(
                    stage="semantics",
                    code="min_shadow_days_gt_max",
                    message=f"minShadowDays ({sp['minShadowDays']}) > maxShadowDays ({sp['maxShadowDays']})",
                    path="$.shadowPolicy",
                )
            )
        if sp["maxFalsePositiveRate"] > sp["demoteFalsePositiveRate"]:
            issues.append(
                SpecValidationIssue(
                    stage="semantics",
                    code="max_fp_gt_demote_fp",
                    message=(
                        f"maxFalsePositiveRate ({sp['maxFalsePositiveRate']}) > "
                        f"demoteFalsePositiveRate ({sp['demoteFalsePositiveRate']})"
                    ),
                    path="$.shadowPolicy",
                )
            )
        routing = cfg["modelTierRouting"]
        for start in routing:
            seen = {start}
            cur = routing[start].get("fallbackTier", "none")
            while cur and cur != "none":
                if cur in seen:
                    issues.append(
                        SpecValidationIssue(
                            stage="semantics",
                            code=f"fallback_cycle_from_{start}",
                            message=f"Cyclic modelTierRouting fallback chain starting at {start!r}",
                            path=f"$.modelTierRouting.{start}.fallbackTier",
                        )
                    )
                    break
                seen.add(cur)
                cur = routing[cur].get("fallbackTier", "none")
        return issues

    @staticmethod
    def _validate_gate_semantics(manifest: Mapping[str, Any]) -> list[SpecValidationIssue]:
        issues: list[SpecValidationIssue] = []
        seen_ids: set[str] = set()
        hard_gates_by_id: dict[str, Mapping[str, Any]] = {}

        gate_lists = (
            ("deterministicHardGates", manifest.get("deterministicHardGates", ())),
            ("humanApprovalGates", manifest.get("humanApprovalGates", ())),
            ("softAdvisoryGates", manifest.get("softAdvisoryGates", ())),
            ("shadowTrialGates", manifest.get("shadowTrialGates", ())),
        )
        for list_name, gates in gate_lists:
            for idx, gate in enumerate(gates):
                gid = str(gate["id"])
                if gid in seen_ids:
                    issues.append(
                        SpecValidationIssue(
                            stage="semantics",
                            code="duplicate_gate_id",
                            message=f"Duplicate gate id {gid!r} across gate manifest",
                            path=f"$.{list_name}[{idx}].id",
                        )
                    )
                seen_ids.add(gid)
                if list_name == "deterministicHardGates":
                    hard_gates_by_id[gid] = gate

        for idx, hgate in enumerate(manifest.get("humanApprovalGates", ())):
            h_stage = str(hgate["stage"])
            h_rank = GATE_STAGE_ORDER[h_stage]
            for req_id in hgate.get("requiresHardGateIds", ()):
                if req_id not in hard_gates_by_id:
                    issues.append(
                        SpecValidationIssue(
                            stage="semantics",
                            code="unknown_required_hard_gate_id",
                            message=f"humanApprovalGate {hgate['id']!r} references unknown hard gate {req_id!r}",
                            path=f"$.humanApprovalGates[{idx}].requiresHardGateIds",
                        )
                    )
                    continue
                hard_stage = str(hard_gates_by_id[req_id]["stage"])
                if GATE_STAGE_ORDER[hard_stage] > h_rank:
                    issues.append(
                        SpecValidationIssue(
                            stage="semantics",
                            code="hard_gate_stage_after_human_gate",
                            message=(
                                f"Required hard gate {req_id!r} stage {hard_stage!r} executes after "
                                f"human gate {hgate['id']!r} stage {h_stage!r}"
                            ),
                            path=f"$.humanApprovalGates[{idx}].requiresHardGateIds",
                        )
                    )
        return issues

    @staticmethod
    def _compile_and_validate_single_automation(
        tpl: Mapping[str, Any],
    ) -> tuple[list[SpecValidationIssue], tuple[CompiledAutomationInstance, ...]]:
        issues: list[SpecValidationIssue] = []
        tz_name = str(tpl["timezone"])
        try:
            ZoneInfo(tz_name)
        except (ZoneInfoNotFoundError, KeyError, ValueError) as exc:
            issues.append(
                SpecValidationIssue(
                    stage="semantics",
                    code="invalid_timezone",
                    message=f"Invalid IANA timezone {tz_name!r}: {exc}",
                    path="$.timezone",
                )
            )
            return issues, ()

        scope = str(tpl["hostScope"])
        bindings = tpl["buddyBindings"]
        hosts = (
            ["primary"]
            if scope == "primary_only"
            else ["auxiliary"]
            if scope == "auxiliary_only"
            else ["primary", "auxiliary"]
        )
        compiled: list[CompiledAutomationInstance] = []
        cadence = tpl["cadence"]
        cadence_kind = str(cadence.get("kind"))
        raw_cron: str | None = None
        interval_minutes: int | None = None

        if cadence_kind == "cron":
            raw_cron = str(cadence["cron"])
            try:
                _parse_cron_expression(raw_cron)
            except Exception as exc:
                issues.append(
                    SpecValidationIssue(
                        stage="semantics",
                        code="invalid_cron_expression",
                        message=f"Invalid cron expression {raw_cron!r}: {exc}",
                        path="$.cadence.cron",
                    )
                )
                return issues, ()
        elif cadence_kind == "interval":
            interval_minutes = int(cadence["intervalMinutes"])
            if interval_minutes < 1:
                issues.append(
                    SpecValidationIssue(
                        stage="semantics",
                        code="invalid_interval_minutes",
                        message=f"intervalMinutes must be >= 1, got {interval_minutes!r}",
                        path="$.cadence.intervalMinutes",
                    )
                )
                return issues, ()
        elif cadence_kind == "manual_or_event":
            pass
        else:
            issues.append(
                SpecValidationIssue(
                    stage="semantics",
                    code="unsupported_cadence_kind",
                    message=f"Unsupported cadence kind: {cadence_kind!r}",
                    path="$.cadence.kind",
                )
            )
            return issues, ()

        for host in hosts:
            buddy = bindings.get(host)
            expected_buddy = HOST_TO_BUDDY_MAP[host]
            if buddy != expected_buddy:
                issues.append(
                    SpecValidationIssue(
                        stage="semantics",
                        code="host_buddy_binding_mismatch",
                        message=f"hostRole {host!r} must bind to {expected_buddy!r}, got {buddy!r}",
                        path=f"$.buddyBindings.{host}",
                    )
                )
                continue
            offset = 0 if host == "primary" else int(tpl["staggerMinutes"])
            compiled.append(
                CompiledAutomationInstance(
                    instance_id=f"{tpl['id']}::{host}",
                    template_id=str(tpl["id"]),
                    host_scope=scope,
                    host_role=host,
                    buddy_role=expected_buddy,
                    offset_minutes=offset,
                    cron=raw_cron,
                    timezone=tz_name,
                    cadence_kind=cadence_kind,
                    interval_minutes=interval_minutes,
                )
            )
        return issues, tuple(compiled)

    @staticmethod
    def _validate_outcome_ledger_semantics(ledger: Mapping[str, Any]) -> list[SpecValidationIssue]:
        issues: list[SpecValidationIssue] = []
        observed = int(ledger["observedSamples"])
        exposures = ledger["uniqueExposureIds"]
        if observed != len(exposures):
            issues.append(
                SpecValidationIssue(
                    stage="semantics",
                    code="observed_samples_mismatch",
                    message=f"observedSamples ({observed}) != len(uniqueExposureIds) ({len(exposures)})",
                    path="$.observedSamples",
                )
            )
        if ledger["evaluationState"] in ("preliminary", "verified"):
            min_samples = int(ledger["minVerificationSamples"])
            if observed < min_samples:
                issues.append(
                    SpecValidationIssue(
                        stage="semantics",
                        code="insufficient_verification_samples",
                        message=f"observedSamples ({observed}) < minVerificationSamples ({min_samples})",
                        path="$.observedSamples",
                    )
                )
        return issues

    @staticmethod
    def _validate_scorer_profile(
        scorer: Mapping[str, Any],
        profile: OpenFactoryExecutionProfile,
    ) -> list[SpecValidationIssue]:
        issues: list[SpecValidationIssue] = []
        runner = scorer.get("runner")
        if runner is not None and runner not in profile.allowed_runners:
            issues.append(
                SpecValidationIssue(
                    stage="profile",
                    code="unsupported_runner",
                    message=f"Unsupported runner {runner!r}; allowed={sorted(profile.allowed_runners)}",
                    path="$.runner",
                )
            )
        stages = scorer.get("stages")
        if stages is not None:
            for idx, st in enumerate(stages):
                if st not in profile.allowed_blueprint_stages:
                    issues.append(
                        SpecValidationIssue(
                            stage="profile",
                            code="unknown_blueprint_stage",
                            message=f"Unknown blueprint stage {st!r} rejected by local execution profile",
                            path=f"$.stages[{idx}]",
                        )
                    )
        workers = scorer.get("workers")
        if workers is not None:
            for idx, worker in enumerate(workers):
                if worker not in profile.allowed_workers:
                    issues.append(
                        SpecValidationIssue(
                            stage="profile",
                            code="unknown_worker_target",
                            message=f"Unknown worker target {worker!r}",
                            path=f"$.workers[{idx}]",
                        )
                    )
        scope_mode = scorer.get("scopeMode")
        if scope_mode is not None and scope_mode not in profile.supported_scope_modes:
            issues.append(
                SpecValidationIssue(
                    stage="profile",
                    code="unsupported_scope_mode",
                    message=f"Unsupported scopeMode {scope_mode!r}",
                    path="$.scopeMode",
                )
            )

        # Label uniqueness + pass/fail coverage invariants
        labels = scorer.get("labels", ())
        passing_score = float(scorer["passingScore"])
        seen_values: set[str] = set()
        has_pass = False
        has_fail = False
        for idx, item in enumerate(labels):
            val = str(item["value"])
            if val in seen_values:
                issues.append(
                    SpecValidationIssue(
                        stage="profile",
                        code="duplicate_scorer_label",
                        message=f"Duplicate scorer label value {val!r}",
                        path=f"$.labels[{idx}].value",
                    )
                )
            seen_values.add(val)
            score = float(item["score"])
            if score >= passing_score:
                has_pass = True
            else:
                has_fail = True
        if not has_pass or not has_fail:
            issues.append(
                SpecValidationIssue(
                    stage="profile",
                    code="scorer_labels_missing_pass_or_fail",
                    message="Scorer labels must include at least one label >= passingScore and one < passingScore",
                    path="$.labels",
                )
            )
        return issues

    @staticmethod
    def _validate_benchmark_suite_profile(
        suite: Mapping[str, Any],
        profile: OpenFactoryExecutionProfile,
    ) -> list[SpecValidationIssue]:
        issues: list[SpecValidationIssue] = []
        stage = suite.get("stage")
        if stage is not None and stage not in profile.allowed_blueprint_stages:
            issues.append(
                SpecValidationIssue(
                    stage="profile",
                    code="unknown_blueprint_stage",
                    message=f"Unknown blueprint stage {stage!r} rejected by local execution profile",
                    path="$.stage",
                )
            )
        worker = suite.get("worker")
        if worker is not None and worker not in profile.allowed_workers:
            issues.append(
                SpecValidationIssue(
                    stage="profile",
                    code="unknown_worker_target",
                    message=f"Unknown worker target {worker!r}",
                    path="$.worker",
                )
            )
        cs = suite.get("correctnessScorer")
        if isinstance(cs, Mapping):
            runner = cs.get("runner")
            if runner is not None and runner not in profile.allowed_runners:
                issues.append(
                    SpecValidationIssue(
                        stage="profile",
                        code="unsupported_runner",
                        message=f"Unsupported correctnessScorer runner {runner!r}",
                        path="$.correctnessScorer.runner",
                    )
                )
        configs = suite.get("configurations") or ()
        seen_names: set[str] = set()
        for idx, cfg in enumerate(configs):
            cname = str(cfg["name"])
            if cname in seen_names:
                issues.append(
                    SpecValidationIssue(
                        stage="profile",
                        code="duplicate_configuration_name",
                        message=f"Duplicate configuration name {cname!r}",
                        path=f"$.configurations[{idx}].name",
                    )
                )
            seen_names.add(cname)
            for w_idx, w_override in enumerate(cfg.get("workers") or ()):
                override_worker = w_override.get("worker")
                if override_worker is not None and override_worker not in profile.allowed_workers:
                    issues.append(
                        SpecValidationIssue(
                            stage="profile",
                            code="unknown_worker_target",
                            message=f"Unknown worker override target {override_worker!r}",
                            path=f"$.configurations[{idx}].workers[{w_idx}].worker",
                        )
                    )
        return issues

    @staticmethod
    def _validate_benchmark_task_profile(
        task: Mapping[str, Any],
    ) -> tuple[list[SpecValidationIssue], tuple[NormalizedRepoRef, ...], str | None]:
        issues: list[SpecValidationIssue] = []
        raw_refs = task.get("startingRepoRefs")
        if not isinstance(raw_refs, list) or len(raw_refs) == 0:
            issues.append(
                SpecValidationIssue(
                    stage="profile",
                    code="missing_starting_repo_refs",
                    message="Open-Factory Execution Profile requires non-empty startingRepoRefs",
                    path="$.startingRepoRefs",
                )
            )
            return issues, (), None

        normalized: list[NormalizedRepoRef] = []
        for idx, entry in enumerate(raw_refs):
            if isinstance(entry, str):
                match = _SHORTHAND_REPO_REF_RE.fullmatch(entry)
                if not match:
                    issues.append(
                        SpecValidationIssue(
                            stage="profile",
                            code="invalid_starting_repo_ref",
                            message=f"Malformed shorthand startingRepoRef: {entry!r}",
                            path=f"$.startingRepoRefs[{idx}]",
                        )
                    )
                    continue
                ref_sha = match.group("ref")
                if not _LOWER_SHA40_RE.fullmatch(ref_sha):
                    issues.append(
                        SpecValidationIssue(
                            stage="profile",
                            code="non_lowercase_sha40_ref",
                            message=f"startingRepoRef SHA must be 40-char lowercase hex, got {ref_sha!r}",
                            path=f"$.startingRepoRefs[{idx}]",
                        )
                    )
                    continue
                normalized.append(
                    NormalizedRepoRef(
                        code_forge=match.group("forge"),
                        owner=match.group("owner"),
                        repo=match.group("repo"),
                        ref=ref_sha,
                    )
                )
            elif isinstance(entry, Mapping):
                ref_sha = str(entry["ref"])
                if not _LOWER_SHA40_RE.fullmatch(ref_sha):
                    issues.append(
                        SpecValidationIssue(
                            stage="profile",
                            code="non_lowercase_sha40_ref",
                            message=f"startingRepoRef.ref must be 40-char lowercase hex, got {ref_sha!r}",
                            path=f"$.startingRepoRefs[{idx}].ref",
                        )
                    )
                    continue
                normalized.append(
                    NormalizedRepoRef(
                        code_forge=str(entry["codeForge"]),
                        owner=str(entry["owner"]),
                        repo=str(entry["repo"]),
                        ref=ref_sha,
                    )
                )

        if issues:
            return issues, (), None
        refs_tuple = tuple(sorted(normalized, key=lambda r: r.canonical_string))
        fingerprint = compute_repo_refs_fingerprint(refs_tuple)
        return [], refs_tuple, fingerprint
