#!/usr/bin/env python3
"""Schema-driven Draft 2020-12, file-backed SQLite WAL round-trip, full-week cron, and 23+1 Zero-PII tests."""

from __future__ import annotations

from datetime import date, datetime, timedelta
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile
import unittest
from urllib.parse import unquote


REPO_ROOT = Path(__file__).resolve().parent.parent
SCHEMAS_DIR = REPO_ROOT / "rsi" / "schemas"
WAREHOUSE_SCHEMA_SQL = REPO_ROOT / "rsi" / "warehouse" / "schema.sql"
CONTRACT_MATRIX_PATH = SCHEMAS_DIR / "rsi-contract-matrix.json"
DEFAULT_HANDOFF_SPEC_PATH = Path(__file__).resolve().parents[3] / "handoff" / "rsi-v2-architecture" / "spec.md"

# Explicit pinned manifest of all 26 Phase 1 + Phase 1.5 repository files (works on clean committed checkout or dirty worktree)
PHASE1_RELEASE_MANIFEST: tuple[str, ...] = (
    "CONTEXT.md",
    "docs/adr/0001-dual-host-asymmetric-readonly-topology.md",
    "docs/adr/0002-standalone-sqlite-layered-rsi-warehouse.md",
    "docs/adr/0003-three-layer-rsi-spec-with-open-factory-eval-subset.md",
    "docs/adr/0004-decoupled-warehouse-dual-track-discovery-and-evidence-bundle.md",
    "docs/adr/0005-jev-l15-soft-hard-shadow-and-progressive-disclosure.md",
    "docs/rsi/architecture-and-seams.md",
    "docs/rsi/parallel-implementation-plan.md",
    "docs/rsi/warehouse-blueprint.md",
    "rsi/schemas/LICENSE-OPEN-FACTORY-SPEC.txt",
    "rsi/schemas/README.md",
    "rsi/schemas/benchmark-suite.schema.json",
    "rsi/schemas/benchmark-task.schema.json",
    "rsi/schemas/common.schema.json",
    "rsi/schemas/rsi-automation.schema.json",
    "rsi/schemas/rsi-candidate.schema.json",
    "rsi/schemas/rsi-common.schema.json",
    "rsi/schemas/rsi-contract-matrix.json",
    "rsi/schemas/rsi-evidence-bundle.schema.json",
    "rsi/schemas/rsi-gate.schema.json",
    "rsi/schemas/rsi-outcome-ledger.schema.json",
    "rsi/schemas/rsi-taste-rubric.schema.json",
    "rsi/schemas/rsi-tuning-config.schema.json",
    "rsi/schemas/scorer.schema.json",
    "rsi/warehouse/schema.sql",
    "tests/test_rsi_v2_phase1_contracts.py",
)

# Synthetic PII scanner test fixtures (only these 10 exact literals are exempted when scanning this test file itself)
_SYNTHETIC_PII_CASES: tuple[tuple[str, str], ...] = (
    ("/".join(("", "Users", "")) + "someone/file.txt", "raw:home_path_mac"),
    ("user%40corp.invalid", "decoded:email_domain:corp.invalid"),
    ("host=172.16.0.10", "raw:ipv4_172"),
    ("id=12345678-1234-4123-8123-123456789abc", "raw:uuid"),
    (r'"C:\\Users\\someone\\file.txt"', "raw:local_path_win"),
    (r'"c:\\users\\someone\\file.txt"', "raw:local_path_win"),
    (r'"D:\\uSeRs\\示例用户\\file.txt"', "raw:local_path_win"),
    (r'"D:\\uSeRs\\\u793a\u4f8b\u7528\u6237\\file.txt"', "json_string:local_path_win"),
    (r'"\u002fUsers\/someone\/file.txt"', "json_string:home_path_mac"),
    ('Prose with stray " quote\n```json\n{"path":"\\u002fUsers\\/someone\\/file.txt"}\n```', "json_string:home_path_mac"),
)


class Draft202012SchemaValidator:
    """Self-contained Draft 2020-12 validator covering 100% of keywords used across rsi/schemas/*.schema.json."""

    SUPPORTED_KEYWORDS: frozenset[str] = frozenset(
        {
            "$schema", "$defs", "$ref", "title", "description", "examples", "default", "format",
            "type", "const", "enum",
            "minLength", "maxLength", "pattern",
            "minimum", "maximum",
            "items", "minItems", "maxItems", "uniqueItems", "contains",
            "properties", "patternProperties", "propertyNames", "additionalProperties", "required", "minProperties",
            "allOf", "anyOf", "oneOf", "not", "if", "then", "else",
        }
    )

    def __init__(self, schemas_dir: Path) -> None:
        self.docs: dict[str, dict] = {
            p.name: json.loads(p.read_text(encoding="utf-8"))
            for p in sorted(schemas_dir.glob("*.schema.json"))
        }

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
                    elif k in ("items", "contains", "additionalProperties", "propertyNames", "not", "if", "then", "else") and isinstance(v, dict):
                        walk(v, True)

        for doc in self.docs.values():
            walk(doc, True)
        return unknown

    def _resolve_ref(self, current_file: str, ref: str) -> tuple[str, dict]:
        if ref.startswith("#"):
            target_file = current_file
            pointer = ref
        else:
            target_file, _, frag = ref.partition("#")
            pointer = f"#{frag}" if frag else "#"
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
            return isinstance(value, (int, float)) and not isinstance(value, bool)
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
            target_file, schema = schema_file, self.docs[schema_file]
        return self._validate_node(instance, target_file, schema, "$")

    def _validate_node(self, value: object, cur_file: str, schema: dict, path: str) -> list[str]:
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
                if not any(not self._validate_node(item, cur_file, schema["contains"], f"{path}[{i}]") for i, item in enumerate(value)):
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


def _open_writer_connection(db_path: Path) -> sqlite3.Connection:
    """Enforce per-connection writer open contract: set AND read back foreign_keys=1 & recursive_triggers=1."""
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA recursive_triggers = ON;")
    fk = conn.execute("PRAGMA foreign_keys;").fetchone()[0]
    rt = conn.execute("PRAGMA recursive_triggers;").fetchone()[0]
    if fk != 1 or rt != 1:
        conn.close()
        raise RuntimeError(f"Writer PRAGMA contract violated: foreign_keys={fk}, recursive_triggers={rt}")
    return conn


def _first_line_sha256_fd(fh) -> str:
    """Read first newline-terminated line from an already-open binary file descriptor."""
    fh.seek(0)
    line = fh.readline()
    if not line.endswith(b"\n"):
        raise ValueError("Incomplete first line; wait for complete newline-terminated record before minting generation")
    return hashlib.sha256(line).hexdigest()


def _first_line_sha256(path: Path) -> str:
    with path.open("rb") as fh:
        return _first_line_sha256_fd(fh)


def _consumed_prefix_sha256_fd(fh, watermark_offset: int) -> str:
    """Full-prefix continuity proof over bytes [0, watermark_offset) on an already-open binary FD."""
    fh.seek(0)
    h = hashlib.sha256()
    remaining = watermark_offset
    while remaining > 0:
        chunk = fh.read(min(65536, remaining))
        if not chunk:
            raise ValueError("File shorter than watermark; truncated")
        h.update(chunk)
        remaining -= len(chunk)
    return h.hexdigest()


def _consumed_prefix_sha256(path: Path, watermark_offset: int) -> str:
    with path.open("rb") as fh:
        return _consumed_prefix_sha256_fd(fh, watermark_offset)


def _read_continued_bytes_single_fd(
    path: Path,
    *,
    expected_inode_token: str,
    expected_first_line_sha256: str,
    watermark_offset: int,
    last_known_size_bytes: int,
    expected_consumed_prefix_sha256: str | None,
    on_after_open=None,
) -> tuple[bool, bytes]:
    """Single-FD atomic verify-and-read chain: opens ONE FD, verifies inode/first-line/prefix, and reads new bytes from that SAME FD."""
    with path.open("rb") as fh:
        if on_after_open is not None:
            on_after_open()
        st = os.fstat(fh.fileno())
        inode_token = f"{st.st_dev}:{st.st_ino}"
        if inode_token != expected_inode_token or st.st_size < max(watermark_offset, last_known_size_bytes):
            return False, b""
        if _first_line_sha256_fd(fh) != expected_first_line_sha256:
            return False, b""
        if watermark_offset == 0 and expected_consumed_prefix_sha256 is None:
            fh.seek(0)
            return True, fh.read()
        if expected_consumed_prefix_sha256 is None:
            return False, b""
        if _consumed_prefix_sha256_fd(fh, watermark_offset) != expected_consumed_prefix_sha256:
            return False, b""
        fh.seek(watermark_offset)
        return True, fh.read()


def _can_continue_same_generation(
    path: Path,
    *,
    expected_inode_token: str,
    expected_first_line_sha256: str,
    watermark_offset: int,
    last_known_size_bytes: int,
    expected_consumed_prefix_sha256: str | None,
) -> bool:
    ok, _ = _read_continued_bytes_single_fd(
        path,
        expected_inode_token=expected_inode_token,
        expected_first_line_sha256=expected_first_line_sha256,
        watermark_offset=watermark_offset,
        last_known_size_bytes=last_known_size_bytes,
        expected_consumed_prefix_sha256=expected_consumed_prefix_sha256,
    )
    return ok


def _shift_cron_minutes(cron_expr: str, offset_minutes: int) -> str:
    parts = cron_expr.split()
    minute = int(parts[0]) + offset_minutes
    hour_part = parts[1]
    if minute >= 60:
        minute -= 60
        if hour_part.isdigit():
            hour_part = str((int(hour_part) + 1) % 24)
    parts[0] = str(minute)
    parts[1] = hour_part
    return " ".join(parts)


def _cron_matches(cron_expr: str, dt: datetime) -> bool:
    """Evaluate 5-field cron (minute hour dom month dow; Sunday=0) for exact collision checks."""
    f_min, f_hour, f_dom, f_mon, f_dow = cron_expr.split()

    def match_field(expr: str, val: int) -> bool:
        if expr == "*":
            return True
        if expr.startswith("*/"):
            return val % int(expr[2:]) == 0
        return val in {int(x) for x in expr.split(",")}

    cron_dow = (dt.weekday() + 1) % 7  # Python Mon=0..Sun=6 -> Cron Sun=0..Sat=6
    return (
        match_field(f_min, dt.minute)
        and match_field(f_hour, dt.hour)
        and match_field(f_dom, dt.day)
        and match_field(f_mon, dt.month)
        and match_field(f_dow, cron_dow)
    )


def _compile_validated_automations(
    templates: list[dict], validator: Draft202012SchemaValidator
) -> list[dict]:
    compiled: list[dict] = []
    for tpl in templates:
        errs = validator.validate(tpl, "rsi-automation.schema.json")
        if errs:
            raise ValueError(f"Schema validation failed for {tpl.get('id')}: {errs}")
        scope = tpl["hostScope"]
        hosts = ["primary"] if scope == "primary_only" else ["auxiliary"] if scope == "auxiliary_only" else ["primary", "auxiliary"]
        for host in hosts:
            offset = 0 if host == "primary" else int(tpl["staggerMinutes"])
            compiled.append(
                {
                    "instanceId": f"{tpl['id']}::{host}",
                    "templateId": tpl["id"],
                    "hostScope": scope,
                    "hostRole": host,
                    "buddyRole": tpl["buddyBindings"][host],
                    "offsetMinutes": offset,
                    "cron": _shift_cron_minutes(tpl["cadence"]["cron"], offset),
                    "timezone": tpl["timezone"],
                }
            )
    return compiled


# Pinned SHA-256 checksums of the 4 verbatim MIT upstream open-factory-spec v0.1 schemas (commit a2e08ab586c0c962b19a74cec89781c8bd6f88fa)
UPSTREAM_SCHEMA_SHA256: dict[str, str] = {
    "common.schema.json": "77ca7b0d4ea893adf5a063f88fcd2f35a5eb89abc5cca7331c205d61db6ea2eb",
    "scorer.schema.json": "6af7ccd3c90ae26cfc002a3b8e54a2baf9638fca9b944e77eb78a15b6a1ef23a",
    "benchmark-suite.schema.json": "ef4b29f21bce74b49e14ec7ce99810e2ac2a72672034926edb502370004748ac",
    "benchmark-task.schema.json": "1f8dc601132dfc98ed430d9947306998ddb8ba9ba062d7cd6c53d5f197fa6bde",
}


def _validate_tuning_semantics(cfg: dict) -> list[str]:
    """W1-C Stage 2 semantic validator for rsi-tuning-config.schema.json."""
    errs: list[str] = []
    gb = cfg["jevGreyZoneBounds"]
    if not (gb["low"] < gb["high"]):
        errs.append("jev_grey_low_must_be_lt_high")
    sp = cfg["shadowPolicy"]
    if sp["minShadowDays"] > sp["maxShadowDays"]:
        errs.append("min_shadow_days_gt_max")
    if sp["maxFalsePositiveRate"] > sp["demoteFalsePositiveRate"]:
        errs.append("max_fp_gt_demote_fp")
    routing = cfg["modelTierRouting"]
    # Acyclic fallback graph check across all 4 tiers
    for start in routing:
        seen = {start}
        cur = routing[start].get("fallbackTier", "none")
        while cur and cur != "none":
            if cur in seen:
                errs.append(f"fallback_cycle_from_{start}")
                break
            seen.add(cur)
            cur = routing[cur].get("fallbackTier", "none")
    return errs


def _scan_text_for_pii(text: str) -> list[str]:
    hits: list[str] = []
    email_re = re.compile(r"[A-Za-z0-9._%+-]+@([A-Za-z0-9.-]+\.[A-Za-z]{2,})")
    allowed_email_domains = {"example.com", "example.org", "example.net"}
    uuid_re = re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b")
    patterns = [
        ("home_path_mac", re.compile(re.escape("/".join(("", "Users", ""))) + r"[A-Za-z0-9_.-]+")),
        ("home_path_linux", re.compile(r"/home/[A-Za-z0-9_.-]+")),
        ("local_path_volumes", re.compile(r"/Volumes/[A-Za-z0-9_.-]+")),
        ("local_path_private_var", re.compile(r"/private/var/[A-Za-z0-9_.-]+")),
        ("local_path_win", re.compile(r"[A-Za-z]:\\{1,2}Users\\{1,2}[^\s/\\\"'`]+", re.I)),
        ("bot_id", re.compile(r"bot_\d{10,}", re.I)),
        ("ipv4_192", re.compile(r"\b192\.168\.\d{1,3}\.\d{1,3}\b")),
        ("ipv4_10", re.compile(r"\b10\.\d{1,3}\.\d{1,3}\.\d{1,3}\b")),
        ("ipv4_172", re.compile(r"\b172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3}\b")),
    ]
    decoded = unquote(text)
    json_strings: list[str] = []
    decoder = json.JSONDecoder()
    pos = text.find('"')
    while pos != -1:
        try:
            val, _end = decoder.raw_decode(text, pos)
            if isinstance(val, str):
                json_strings.append(unquote(val))
        except json.JSONDecodeError:
            pass
        pos = text.find('"', pos + 1)
    json_string_corpus = "\n".join(json_strings)
    for label, candidate in (("raw", text), ("decoded", decoded), ("json_string", json_string_corpus)):
        for kind, pat in patterns:
            if pat.search(candidate):
                hits.append(f"{label}:{kind}")
        if uuid_re.search(candidate):
            hits.append(f"{label}:uuid")
        for m in email_re.finditer(candidate):
            if m.group(1).lower() not in allowed_email_domains:
                hits.append(f"{label}:email_domain:{m.group(1).lower()}")
    return sorted(set(hits))


class RsiV2Phase1ContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.validator = Draft202012SchemaValidator(SCHEMAS_DIR)
        cls.matrix = json.loads(CONTRACT_MATRIX_PATH.read_text(encoding="utf-8"))
        cls.sql_text = WAREHOUSE_SCHEMA_SQL.read_text(encoding="utf-8")

    def _create_file_db(self, tmpdir: Path) -> Path:
        db_path = tmpdir / "rsi-warehouse.db"
        conn = _open_writer_connection(db_path)
        try:
            conn.executescript(self.sql_text)
            conn.commit()
        finally:
            conn.close()
        return db_path

    def _seed_base_dims(self, conn: sqlite3.Connection, *, as_of_date: str = "2026-12-11") -> None:
        t0 = 1765411200000
        now_ms = 1796947200000
        conn.execute(
            "INSERT INTO ods_warehouse_clock (clock_id, as_of_utc_ms, as_of_date_cst, updated_at_utc_ms) VALUES (1, ?, ?, ?)",
            (now_ms, as_of_date, now_ms),
        )
        conn.execute(
            "INSERT INTO ods_trial_policy (policy_id, trial_status, trial_period_days, auto_merge_enabled, updated_at_utc_ms) VALUES (1, 'active', 14, 0, ?)",
            (now_ms,),
        )
        conn.executemany(
            "INSERT INTO dim_device (device_id, host_role, collection_status, created_at_utc_ms, updated_at_utc_ms) VALUES (?, ?, ?, ?, ?)",
            [
                ("dev-primary", "primary", "active", t0, now_ms),
                ("dev-aux", "auxiliary", "active", t0, now_ms),
            ],
        )
        conn.executemany(
            "INSERT INTO dim_agent_host (agent_host, display_name, log_format, supports_skill_exposure, supports_token_usage, created_at_utc_ms) VALUES (?, ?, ?, ?, ?, ?)",
            [
                ("pi", "Pi", "jsonl", 1, 1, t0),
                ("cindy", "Cindy", "sqlite", 1, 1, t0),
                ("copilot_cli", "Copilot CLI", "sqlite", 1, 1, t0),
                ("claude_code", "Claude Code", "jsonl", 1, 1, t0),
                ("codex", "Codex", "jsonl", 1, 1, t0),
            ],
        )
        conn.execute(
            "INSERT INTO dim_model_harness (harness_type, model_id, provider_family, reasoning_level, created_at_utc_ms) VALUES ('pi', 'model-a', 'prov-a', 'high', ?)",
            (t0,),
        )
        conn.execute(
            "INSERT INTO ods_ingest_batch (batch_id, device_id, collector_name, collector_version, started_at_utc_ms, finished_at_utc_ms, status) VALUES ('b-1', 'dev-primary', 'pi_collector', '1.0.0', ?, ?, 'committed')",
            (now_ms - 1000, now_ms),
        )
        conn.execute(
            "INSERT INTO dwd_evidence_bundle (evidence_bundle_id, eval_kind, privacy_tier, scope_id, zero_pii_verified, evidence_complete, scorable, raw_pointer_count, bundle_sha256, assembled_at_utc_ms, ingest_batch_id) VALUES ('bundle-pub-ok', 'skill_edit_review', 'public', 'global_public', 1, 1, 1, 1, ?, ?, 'b-1')",
            ("9" * 64, now_ms),
        )
        conn.execute(
            "INSERT INTO dwd_evidence_bundle (evidence_bundle_id, eval_kind, privacy_tier, scope_id, zero_pii_verified, evidence_complete, scorable, raw_pointer_count, bundle_sha256, assembled_at_utc_ms, ingest_batch_id) VALUES ('bundle-work-ok', 'skill_edit_review', 'work', 'work_primary', 1, 1, 1, 1, ?, ?, 'b-1')",
            ("7" * 64, now_ms),
        )
        conn.commit()

    def test_01_validator_keyword_completeness_refs_license_and_maxlength(self) -> None:
        # Ensure validator covers 100% of keywords present in all 12 delivered schemas
        self.assertEqual(self.validator.collect_unknown_keywords(), set())
        self.assertEqual(len(self.validator.docs), 12)

        lic = (SCHEMAS_DIR / "LICENSE-OPEN-FACTORY-SPEC.txt").read_text(encoding="utf-8")
        self.assertIn("MIT License", lic)
        self.assertIn("a2e08ab586c0c962b19a74cec89781c8bd6f88fa", lic)
        # Verify exact byte-for-byte SHA-256 integrity of all 4 verbatim MIT upstream schemas
        for fname, expected_sha in UPSTREAM_SCHEMA_SHA256.items():
            actual_sha = hashlib.sha256((SCHEMAS_DIR / fname).read_bytes()).hexdigest()
            self.assertEqual(actual_sha, expected_sha, f"Upstream schema modified: {fname}")

        # maxLength negative: 129-char slug MUST fail rsi-common.schema.json#/$defs/slug
        self.assertEqual(self.validator.validate("a" * 128, "rsi-common.schema.json", "#/$defs/slug"), [])
        self.assertTrue(self.validator.validate("a" * 129, "rsi-common.schema.json", "#/$defs/slug"))

        # Verify BOTH single scorerResult AND full ScorerReport (wrapper with scorerResults[], aggregateStatus, evidenceBundleId, evaluatedAtUtcMs)
        valid_scorer_result = {
            "scorerSlug": "pr-quality",
            "verdict": "scored",
            "label": "approve",
            "score": 0.92,
            "passingScore": 0.8,
            "passed": True,
            "evaluatedAtUtcMs": 1796947200000,
        }
        valid_scorer_report = {
            "evidenceBundleId": "bundle-pub-ok",
            "scorerResults": [valid_scorer_result],
            "aggregateStatus": "pass",
            "evaluatedAtUtcMs": 1796947200000,
        }
        self.assertEqual(
            self.validator.validate(valid_scorer_result, "rsi-candidate.schema.json", "#/$defs/scorerResult"),
            [],
        )
        self.assertEqual(
            self.validator.validate(valid_scorer_report, "rsi-candidate.schema.json", "#/$defs/scorerReport"),
            [],
        )
        bad_scorer_report = {
            **valid_scorer_report,
            "scorerResults": [{**valid_scorer_result, "scorerName": "legacy-bad"}],
        }
        self.assertTrue(
            self.validator.validate(bad_scorer_report, "rsi-candidate.schema.json", "#/$defs/scorerReport")
        )
        # Fail-closed ScorerReport rule: aggregateStatus='pass' with incomplete_evidence child MUST fail schema!
        bad_incomplete_pass = {
            "evidenceBundleId": "bundle-pub-ok",
            "scorerResults": [
                {
                    "scorerSlug": "pr-quality",
                    "verdict": "incomplete_evidence",
                    "label": None,
                    "score": None,
                    "passingScore": 0.8,
                    "passed": None,
                }
            ],
            "aggregateStatus": "pass",
            "evaluatedAtUtcMs": 1796947200000,
        }
        self.assertTrue(
            self.validator.validate(bad_incomplete_pass, "rsi-candidate.schema.json", "#/$defs/scorerReport")
        )

    def test_02_gate_schema_locks_mandatory_stages_and_blocks_post_deploy_human_gate(self) -> None:
        hard_gates = [
            {"id": f"RG-0{i+1}", "displayName": cat, "category": cat, "stage": stg, "priority": 10 + i, "enforcer": "script", "mandatory": True, "blocking": True, "precedesSemanticJudge": True, "enabled": True}
            for i, (cat, stg) in enumerate([
                ("zero_pii", "pre_ingest"),
                ("evidence_completeness", "pre_score"),
                ("autonomy_redline", "pre_dispatch"),
                ("clean_worktree", "pre_pr_open"),
                ("trial_pr_merge_lock", "pre_merge"),
            ])
        ]
        human_gates = [
            {"id": "HG-01", "displayName": "create", "actionScope": "create_new_skill", "stage": "pre_dispatch", "priority": 100, "enforcer": "owner_approval", "blocking": True, "enabled": True, "requiresHardGateIds": ["RG-03"]},
            {"id": "HG-02", "displayName": "retire", "actionScope": "retire_whole_skill", "stage": "pre_dispatch", "priority": 101, "enforcer": "owner_approval", "blocking": True, "enabled": True, "requiresHardGateIds": ["RG-03"]},
            {"id": "HG-03", "displayName": "trial", "actionScope": "trial_pr_merge", "stage": "pre_merge", "priority": 102, "enforcer": "owner_approval", "blocking": True, "enabled": True, "requiresHardGateIds": ["RG-05"]},
        ]
        valid_manifest = {
            "schemaVersion": "rsi-spec/v1",
            "manifestId": "default-gates",
            "displayName": "Default Gates",
            "semanticJudgeMinPriority": 100,
            "trialPolicy": {"trialStatus": "active", "trialPeriodDays": 14, "autoMergeEnabled": False, "enforcedAtStage": "pre_merge"},
            "deterministicHardGates": hard_gates,
            "humanApprovalGates": human_gates,
        }
        self.assertEqual(self.validator.validate(valid_manifest, "rsi-gate.schema.json"), [])

        # Negative: adding a 6th blocking hard gate (e.g. file_budget) MUST fail strict 5-gate ceiling!
        extra_hard = {
            **valid_manifest,
            "deterministicHardGates": [
                *hard_gates,
                {"id": "RG-09", "displayName": "budget", "category": "file_budget", "stage": "pre_pr_open", "priority": 50, "enforcer": "script", "mandatory": False, "blocking": True, "precedesSemanticJudge": True, "enabled": True},
            ],
        }
        self.assertTrue(self.validator.validate(extra_hard, "rsi-gate.schema.json"))

        # P1 #2 negative: moving trial_pr_merge human gate to post_deploy MUST fail REAL schema!
        bad_post_deploy = {
            **valid_manifest,
            "humanApprovalGates": [human_gates[0], human_gates[1], {**human_gates[2], "stage": "post_deploy"}],
        }
        self.assertTrue(self.validator.validate(bad_post_deploy, "rsi-gate.schema.json"))

        # P1 #2 negative: moving RG-05 trial_pr_merge_lock out of pre_merge to post_deploy MUST fail REAL schema!
        bad_hard_stage = {
            **valid_manifest,
            "deterministicHardGates": [*hard_gates[:4], {**hard_gates[4], "stage": "post_deploy"}],
        }
        self.assertTrue(self.validator.validate(bad_hard_stage, "rsi-gate.schema.json"))

    def test_03_file_reopen_lossless_json_sql_json_equality_and_immutability(self) -> None:
        now_ms = 1796947200000
        ev_ref = {
            "kind": "pr",
            "refId": "pr-42",
            "sourceGenerationId": "gen-1",
            "contentSha256": "a" * 64,
            "pointerUri": "file://synthetic/pr-42.json",
            "byteStart": 0,
            "byteEnd": 256,
        }
        # Include optional notes + evidenceRefs + omitted vs explicit-null vs object evidenceRef for true lossless round-trip!
        wire_outcome = {
            "schemaVersion": "rsi-spec/v1",
            "outcomeId": "out-lossless-1",
            "candidateId": "cand-lossless-1",
            "originSource": "slow_semantic",
            "privacyTier": "public",
            "scopeId": "global_public",
            "targetKind": "public_skill",
            "actionScope": "in_skill_autonomous",
            "requiresOwner": False,
            "evidenceBundleId": "bundle-pub-ok",
            "evaluationState": "awaiting_exposure",
            "deploymentState": "deployed",
            "fixedCommitSha": "c" * 40,
            "minVerificationSamples": 5,
            "observedSamples": 0,
            "uniqueExposureIds": [],
            "trialDeadline": "2027-01-01T12:30:00Z",
            "trialPolicySnapshot": {
                "autoMergeBlockedByTrial": True,
                "trialPeriodDays": 21,
                "enforcedAtStage": "pre_merge",
            },
            "evidenceRefs": [ev_ref],
            "notes": "owner reviewed",
            "events": [
                {
                    "eventId": "evt-lossless-1",
                    "eventSeq": 1,
                    "actor": "rsi_evolution_engine",
                    "fromEvaluationState": None,
                    "toEvaluationState": "observed",
                    "fromDeploymentState": None,
                    "toDeploymentState": "unchanged",
                    "evidenceBundleId": None,
                    "occurredAtUtcMs": now_ms - 5000,
                },
                {
                    "eventId": "evt-lossless-2",
                    "eventSeq": 2,
                    "actor": "rsi_evolution_engine",
                    "fromEvaluationState": "observed",
                    "toEvaluationState": "confirmed",
                    "fromDeploymentState": "unchanged",
                    "toDeploymentState": "unchanged",
                    "evidenceBundleId": "bundle-pub-ok",
                    "evidenceRef": None,
                    "occurredAtUtcMs": now_ms - 3000,
                    "reason": None,
                },
                {
                    "eventId": "evt-lossless-3",
                    "eventSeq": 3,
                    "actor": "rsi_delivery_adapter",
                    "fromEvaluationState": "confirmed",
                    "toEvaluationState": "awaiting_exposure",
                    "fromDeploymentState": "unchanged",
                    "toDeploymentState": "deployed",
                    "evidenceBundleId": "bundle-pub-ok",
                    "evidenceRef": ev_ref,
                    "occurredAtUtcMs": now_ms - 1000,
                    "reason": "deployed PR #42",
                },
            ],
        }
        self.assertEqual(self.validator.validate(wire_outcome, "rsi-outcome-ledger.schema.json"), [])

        with tempfile.TemporaryDirectory() as td:
            db_path = self._create_file_db(Path(td))

            # Connection 1: seed & persist wire_outcome starting at observed/unchanged, then replay events
            # (AFTER INSERT on fact_outcome_event atomically projects fact_evolution_outcome!)
            c1 = _open_writer_connection(db_path)
            try:
                self._seed_base_dims(c1)
                c1.execute(
                    """
                    INSERT INTO fact_evolution_outcome (
                        outcome_id, candidate_id, origin_source, skill_slug, privacy_tier, scope_id,
                        target_kind, action_scope, requires_owner, evaluation_state, deployment_state,
                        min_verification_samples, observed_samples, fixed_commit_sha, auto_merge_blocked_by_trial,
                        trial_period_days, trial_deadline_rfc3339, evidence_refs_json, notes,
                        evidence_bundle_id, event_date_cst, observed_at_utc_ms, ingest_batch_id, updated_at_utc_ms
                    ) VALUES (?, ?, ?, 'code-review', ?, ?, ?, ?, ?, 'observed', 'unchanged', ?, 0, ?, ?, ?, ?, ?, ?, NULL, '2026-12-11', ?, 'b-1', ?)
                    """,
                    (
                        wire_outcome["outcomeId"], wire_outcome["candidateId"], wire_outcome["originSource"],
                        wire_outcome["privacyTier"], wire_outcome["scopeId"], wire_outcome["targetKind"],
                        wire_outcome["actionScope"], int(wire_outcome["requiresOwner"]),
                        wire_outcome["minVerificationSamples"], wire_outcome["fixedCommitSha"],
                        int(wire_outcome["trialPolicySnapshot"]["autoMergeBlockedByTrial"]),
                        wire_outcome["trialPolicySnapshot"]["trialPeriodDays"],
                        wire_outcome["trialDeadline"],
                        json.dumps(wire_outcome["evidenceRefs"]) if "evidenceRefs" in wire_outcome else None,
                        wire_outcome.get("notes"),
                        now_ms - 5000, now_ms - 5000,
                    ),
                )
                for ev in wire_outcome["events"]:
                    has_ev_ref = 1 if "evidenceRef" in ev else 0
                    ev_ref_val = ev.get("evidenceRef")
                    has_reason = 1 if "reason" in ev else 0
                    reason_val = ev.get("reason")
                    c1.execute(
                        """
                        INSERT INTO fact_outcome_event (
                            event_id, outcome_id, event_seq, actor, from_evaluation_state, to_evaluation_state,
                            from_deployment_state, to_deployment_state, evidence_bundle_id,
                            has_evidence_ref, evidence_ref_json, has_reason, reason,
                            occurred_at_utc_ms, ingested_at_utc_ms, ingest_batch_id
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'b-1')
                        """,
                        (
                            ev["eventId"], wire_outcome["outcomeId"], ev["eventSeq"], ev["actor"],
                            ev["fromEvaluationState"], ev["toEvaluationState"],
                            ev["fromDeploymentState"], ev["toDeploymentState"],
                            ev["evidenceBundleId"],
                            has_ev_ref,
                            json.dumps(ev_ref_val) if ev_ref_val is not None else None,
                            has_reason,
                            reason_val,
                            ev["occurredAtUtcMs"], now_ms,
                        ),
                    )
                c1.commit()
            finally:
                c1.close()

            # Connection 2 (FRESH FILE REOPEN — verifies lossless 3-state reason/evidenceRef + atomic projection!):
            c2 = _open_writer_connection(db_path)
            try:
                snap = c2.execute("SELECT * FROM fact_evolution_outcome WHERE outcome_id = 'out-lossless-1'").fetchone()
                ev_rows = c2.execute("SELECT * FROM fact_outcome_event WHERE outcome_id = 'out-lossless-1' ORDER BY event_seq").fetchall()
                exp_ids = [r[0] for r in c2.execute("SELECT exposure_id FROM fact_outcome_verification_exposure WHERE outcome_id = 'out-lossless-1' ORDER BY exposure_id").fetchall()]
                reconstructed_events = []
                for r in ev_rows:
                    ev_obj: dict = {
                        "eventId": r["event_id"],
                        "eventSeq": r["event_seq"],
                        "actor": r["actor"],
                        "fromEvaluationState": r["from_evaluation_state"],
                        "toEvaluationState": r["to_evaluation_state"],
                        "fromDeploymentState": r["from_deployment_state"],
                        "toDeploymentState": r["to_deployment_state"],
                        "evidenceBundleId": r["evidence_bundle_id"],
                        "occurredAtUtcMs": r["occurred_at_utc_ms"],
                    }
                    if r["has_evidence_ref"] == 1:
                        ev_obj["evidenceRef"] = json.loads(r["evidence_ref_json"]) if r["evidence_ref_json"] is not None else None
                    if r["has_reason"] == 1:
                        ev_obj["reason"] = r["reason"]
                    reconstructed_events.append(ev_obj)

                reconstructed: dict = {
                    "schemaVersion": "rsi-spec/v1",
                    "outcomeId": snap["outcome_id"],
                    "candidateId": snap["candidate_id"],
                    "originSource": snap["origin_source"],
                    "privacyTier": snap["privacy_tier"],
                    "scopeId": snap["scope_id"],
                    "targetKind": snap["target_kind"],
                    "actionScope": snap["action_scope"],
                    "requiresOwner": bool(snap["requires_owner"]),
                    "evidenceBundleId": snap["evidence_bundle_id"],
                    "evaluationState": snap["evaluation_state"],
                    "deploymentState": snap["deployment_state"],
                    "fixedCommitSha": snap["fixed_commit_sha"],
                    "minVerificationSamples": snap["min_verification_samples"],
                    "observedSamples": snap["observed_samples"],
                    "uniqueExposureIds": exp_ids,
                    "trialDeadline": snap["trial_deadline_rfc3339"],
                    "trialPolicySnapshot": {
                        "autoMergeBlockedByTrial": bool(snap["auto_merge_blocked_by_trial"]),
                        "trialPeriodDays": snap["trial_period_days"],
                        "enforcedAtStage": "pre_merge",
                    },
                    "events": reconstructed_events,
                }
                if snap["evidence_refs_json"] is not None:
                    reconstructed["evidenceRefs"] = json.loads(snap["evidence_refs_json"])
                if snap["notes"] is not None:
                    reconstructed["notes"] = snap["notes"]

                self.assertEqual(reconstructed, wire_outcome)
                self.assertEqual(self.validator.validate(reconstructed, "rsi-outcome-ledger.schema.json"), [])

                # Seed real public skill_exposure rows (NULL skill_exposure_sk MUST be rejected!)
                c2.execute(
                    "INSERT INTO ods_source_generation (device_id, source_kind, agent_host, source_natural_key, first_line_sha256, file_inode_token, generation_token, pointer_uri, last_known_size_bytes, first_seen_utc_ms, retention_status, first_batch_id) VALUES ('dev-primary', 'pi_session', 'pi', 'rt-s1', ?, 'inode-rt', 'gen-1', 'file://synthetic/rt-s1.jsonl', 2048, ?, 'available', 'b-1')",
                    ("a" * 64, now_ms),
                )
                c2.execute(
                    "INSERT INTO dim_skill_version (skill_slug, privacy_tier, scope_id, content_sha256, valid_from_utc_ms, valid_to_utc_ms, is_current, created_at_utc_ms) VALUES ('code-review', 'public', 'global_public', ?, ?, NULL, 1, ?)",
                    ("d" * 64, now_ms - 50000, now_ms - 50000),
                )
                pub_v_sk = c2.execute("SELECT skill_version_sk FROM dim_skill_version WHERE skill_slug='code-review'").fetchone()[0]
                c2.execute(
                    "INSERT INTO fact_session (device_id, agent_host, external_session_id, privacy_tier, scope_id, model_harness_sk, started_at_utc_ms, ended_at_utc_ms, ingested_at_utc_ms, updated_at_utc_ms, event_date_cst, source_generation_id, byte_offset_start, byte_offset_end, excerpt_sha256, ingest_batch_id) VALUES ('dev-primary', 'pi', 'sess-rt-pub', 'public', 'global_public', 1, ?, ?, ?, ?, '2026-12-11', 1, 0, 100, ?, 'b-1')",
                    (now_ms - 1000, now_ms, now_ms, now_ms, "e" * 64),
                )
                sess_sk = c2.execute("SELECT session_sk FROM fact_session WHERE external_session_id='sess-rt-pub'").fetchone()[0]

                # Negative: even with PRAGMA defer_foreign_keys=ON, inserting seq=1 event for non-existent parent MUST ABORT!
                c2.execute("PRAGMA defer_foreign_keys = ON;")
                with self.assertRaises(sqlite3.IntegrityError):
                    c2.execute(
                        "INSERT OR IGNORE INTO fact_outcome_event (event_id, outcome_id, event_seq, actor, from_evaluation_state, to_evaluation_state, from_deployment_state, to_deployment_state, evidence_bundle_id, occurred_at_utc_ms, ingested_at_utc_ms, ingest_batch_id) VALUES ('evt-orphan-defer', 'out-not-yet-created', 1, 'attacker', NULL, 'no_action', NULL, 'unchanged', NULL, ?, ?, 'b-1')",
                        (now_ms, now_ms),
                    )
                c2.execute("PRAGMA defer_foreign_keys = OFF;")

                # Negative: seq=1 with non-null from_evaluation_state rejected!
                c2.execute(
                    "INSERT INTO fact_evolution_outcome (outcome_id, candidate_id, origin_source, skill_slug, privacy_tier, scope_id, target_kind, action_scope, requires_owner, evaluation_state, deployment_state, min_verification_samples, observed_samples, fixed_commit_sha, auto_merge_blocked_by_trial, evidence_bundle_id, event_date_cst, observed_at_utc_ms, ingest_batch_id, updated_at_utc_ms) VALUES ('out-seq1-bad', 'cand-seq1-bad', 'fast_sql', 'code-review', 'public', 'global_public', 'public_skill', 'in_skill_autonomous', 0, 'observed', 'unchanged', 5, 0, NULL, 1, NULL, '2026-12-11', ?, 'b-1', ?)",
                    (now_ms, now_ms),
                )
                with self.assertRaises(sqlite3.IntegrityError):
                    c2.execute(
                        "INSERT INTO fact_outcome_event (event_id, outcome_id, event_seq, actor, from_evaluation_state, to_evaluation_state, from_deployment_state, to_deployment_state, evidence_bundle_id, occurred_at_utc_ms, ingested_at_utc_ms, ingest_batch_id) VALUES ('evt-bad-seq1', 'out-seq1-bad', 1, 'rsi_engine', 'confirmed', 'observed', 'unchanged', 'unchanged', NULL, ?, ?, 'b-1')",
                        (now_ms, now_ms),
                    )

                # Negative: INSERT OR IGNORE illegal 'verified' event while observed_samples==0 MUST ABORT (cannot split event & snapshot!)
                with self.assertRaises(sqlite3.IntegrityError):
                    c2.execute(
                        "INSERT OR IGNORE INTO fact_outcome_event (event_id, outcome_id, event_seq, actor, from_evaluation_state, to_evaluation_state, from_deployment_state, to_deployment_state, evidence_bundle_id, occurred_at_utc_ms, ingested_at_utc_ms, ingest_batch_id) VALUES ('evt-split-attack', 'out-lossless-1', 4, 'attacker', 'awaiting_exposure', 'verified', 'deployed', 'deployed', 'bundle-pub-ok', ?, ?, 'b-1')",
                        (now_ms + 10, now_ms + 10),
                    )

                # Negative: NULL skill_exposure_sk rejected (no unverified/unscoped bypass!)
                with self.assertRaises(sqlite3.IntegrityError):
                    c2.execute(
                        "INSERT INTO fact_outcome_verification_exposure (outcome_id, exposure_id, skill_exposure_sk, privacy_tier, scope_id, occurred_at_utc_ms, ingested_at_utc_ms, ingest_batch_id) VALUES ('out-lossless-1', 'exp-null', NULL, 'public', 'global_public', ?, ?, 'b-1')",
                        (now_ms, now_ms),
                    )

                for i in range(1, 6):
                    c2.execute(
                        "INSERT INTO fact_skill_exposure (session_sk, device_id, agent_host, exposure_natural_id, skill_slug, privacy_tier, scope_id, skill_version_sk, version_resolution_status, model_harness_sk, exposure_kind, occurred_at_utc_ms, ingested_at_utc_ms, event_date_cst, source_generation_id, byte_offset_start, byte_offset_end, excerpt_sha256, ingest_batch_id) VALUES (?, 'dev-primary', 'pi', ?, 'code-review', 'public', 'global_public', ?, 'resolved', 1, 'skill_md', ?, ?, '2026-12-11', 1, 0, 50, ?, 'b-1')",
                        (sess_sk, f"pub-exp-{i}", pub_v_sk, now_ms + i, now_ms + i, f"{i}" * 64),
                    )
                    sk = c2.execute("SELECT skill_exposure_sk FROM fact_skill_exposure WHERE exposure_natural_id=?", (f"pub-exp-{i}",)).fetchone()[0]
                    c2.execute(
                        "INSERT INTO fact_outcome_verification_exposure (outcome_id, exposure_id, skill_exposure_sk, privacy_tier, scope_id, occurred_at_utc_ms, ingested_at_utc_ms, ingest_batch_id) VALUES ('out-lossless-1', ?, ?, 'public', 'global_public', ?, ?, 'b-1')",
                        (f"exp-{i}", sk, now_ms + i, now_ms + i),
                    )

                # Negative: direct UPDATE without event fails; wrong from-state or non-monotonic seq fails!
                with self.assertRaises(sqlite3.IntegrityError):
                    c2.execute("UPDATE fact_evolution_outcome SET evaluation_state = 'verified' WHERE outcome_id = 'out-lossless-1'")
                with self.assertRaises(sqlite3.IntegrityError):
                    c2.execute(
                        "INSERT INTO fact_outcome_event (event_id, outcome_id, event_seq, actor, from_evaluation_state, to_evaluation_state, from_deployment_state, to_deployment_state, evidence_bundle_id, has_reason, reason, occurred_at_utc_ms, ingested_at_utc_ms, ingest_batch_id) VALUES ('evt-bad-from', 'out-lossless-1', 4, 'rsi_verifier', 'observed', 'verified', 'deployed', 'deployed', 'bundle-pub-ok', 1, 'wrong from', ?, ?, 'b-1')",
                        (now_ms + 50, now_ms + 50),
                    )
                with self.assertRaises(sqlite3.IntegrityError):
                    c2.execute(
                        "INSERT INTO fact_outcome_event (event_id, outcome_id, event_seq, actor, from_evaluation_state, to_evaluation_state, from_deployment_state, to_deployment_state, evidence_bundle_id, has_reason, reason, occurred_at_utc_ms, ingested_at_utc_ms, ingest_batch_id) VALUES ('evt-bad-seq', 'out-lossless-1', 99, 'rsi_verifier', 'awaiting_exposure', 'verified', 'deployed', 'deployed', 'bundle-pub-ok', 1, 'gap seq', ?, ?, 'b-1')",
                        (now_ms + 50, now_ms + 50),
                    )

                # Single atomic INSERT into fact_outcome_event automatically projects fact_evolution_outcome -> 'verified'!
                c2.execute(
                    "INSERT INTO fact_outcome_event (event_id, outcome_id, event_seq, actor, from_evaluation_state, to_evaluation_state, from_deployment_state, to_deployment_state, evidence_bundle_id, has_reason, reason, occurred_at_utc_ms, ingested_at_utc_ms, ingest_batch_id) VALUES ('evt-lossless-4', 'out-lossless-1', 4, 'rsi_verifier', 'awaiting_exposure', 'verified', 'deployed', 'deployed', 'bundle-pub-ok', 1, '5 deduplicated samples verified', ?, ?, 'b-1')",
                    (now_ms + 50, now_ms + 50),
                )

                # INSERT OR REPLACE on event & dwd_evidence_bundle, bridge UPDATE, and parent REPLACE all blocked
                with self.assertRaises(sqlite3.IntegrityError):
                    c2.execute(
                        "INSERT OR REPLACE INTO fact_outcome_event (event_id, outcome_id, event_seq, actor, from_evaluation_state, to_evaluation_state, from_deployment_state, to_deployment_state, evidence_bundle_id, reason, occurred_at_utc_ms, ingested_at_utc_ms, ingest_batch_id) VALUES ('evt-lossless-1', 'out-lossless-1', 1, 'attacker', NULL, 'observed', NULL, 'unchanged', NULL, 'tamper', ?, ?, 'b-1')",
                        (now_ms, now_ms),
                    )
                with self.assertRaises(sqlite3.IntegrityError):
                    c2.execute("UPDATE dwd_evidence_bundle SET evidence_complete = 0, scorable = 0 WHERE evidence_bundle_id = 'bundle-pub-ok'")
                with self.assertRaises(sqlite3.IntegrityError):
                    c2.execute("UPDATE fact_outcome_verification_exposure SET outcome_id = 'out-other' WHERE outcome_id = 'out-lossless-1'")
                with self.assertRaises(sqlite3.IntegrityError):
                    c2.execute(
                        "INSERT OR REPLACE INTO fact_evolution_outcome (outcome_id, candidate_id, origin_source, skill_slug, privacy_tier, scope_id, target_kind, action_scope, requires_owner, evaluation_state, deployment_state, min_verification_samples, observed_samples, fixed_commit_sha, auto_merge_blocked_by_trial, evidence_bundle_id, event_date_cst, observed_at_utc_ms, ingest_batch_id, updated_at_utc_ms) VALUES ('out-lossless-1', 'cand-lossless-1', 'slow_semantic', 'code-review', 'public', 'global_public', 'public_skill', 'in_skill_autonomous', 0, 'observed', 'unchanged', 5, 0, NULL, 1, NULL, '2026-12-11', ?, 'b-1', ?)",
                        (now_ms, now_ms),
                    )
                c2.commit()
            finally:
                c2.close()

            # Connection 3 (FRESH REOPEN): snapshot was projected atomically by event INSERT & rejected events never persisted!
            c3 = _open_writer_connection(db_path)
            try:
                snap3 = c3.execute("SELECT evaluation_state, deployment_state, observed_samples FROM fact_evolution_outcome WHERE outcome_id='out-lossless-1'").fetchone()
                last_ev = c3.execute("SELECT to_evaluation_state, to_deployment_state FROM fact_outcome_event WHERE outcome_id='out-lossless-1' ORDER BY event_seq DESC LIMIT 1").fetchone()
                self.assertEqual((snap3["evaluation_state"], snap3["deployment_state"]), (last_ev["to_evaluation_state"], last_ev["to_deployment_state"]))
                self.assertEqual((snap3["evaluation_state"], snap3["observed_samples"]), ("verified", 5))
                self.assertEqual(c3.execute("SELECT COUNT(*) FROM fact_outcome_event WHERE event_id IN ('evt-bad-seq1', 'evt-split-attack', 'evt-orphan-defer')").fetchone()[0], 0)
            finally:
                c3.close()

    def test_04_public_ads_blocks_work_version_and_bundle_leakage(self) -> None:
        now_ms = 1796947200000
        with tempfile.TemporaryDirectory() as td:
            db_path = self._create_file_db(Path(td))
            conn = _open_writer_connection(db_path)
            try:
                self._seed_base_dims(conn)
                conn.execute(
                    "INSERT INTO dim_skill_version (skill_slug, privacy_tier, scope_id, content_sha256, valid_from_utc_ms, valid_to_utc_ms, is_current, created_at_utc_ms) VALUES ('secret-work-skill', 'work', 'work_primary', ?, ?, NULL, 1, ?)",
                    ("a" * 64, now_ms - 50000, now_ms - 50000),
                )
                work_sk = conn.execute("SELECT skill_version_sk FROM dim_skill_version WHERE privacy_tier='work'").fetchone()[0]

                # P1 #1: public outcome attempting to reference work baseline_skill_version_sk MUST fail composite FK!
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute(
                        "INSERT INTO fact_evolution_outcome (outcome_id, candidate_id, origin_source, skill_slug, privacy_tier, scope_id, target_kind, action_scope, requires_owner, baseline_skill_version_sk, evaluation_state, deployment_state, min_verification_samples, observed_samples, fixed_commit_sha, auto_merge_blocked_by_trial, evidence_bundle_id, event_date_cst, observed_at_utc_ms, ingest_batch_id, updated_at_utc_ms) VALUES ('out-leak-v', 'cand-leak-v', 'fast_sql', 'code-review', 'public', 'global_public', 'public_skill', 'in_skill_autonomous', 0, ?, 'confirmed', 'unchanged', 5, 0, NULL, 1, 'bundle-pub-ok', '2026-12-11', ?, 'b-1', ?)",
                        (work_sk, now_ms, now_ms),
                    )

                # P1 #1: public outcome attempting to reference work evidence_bundle_id MUST fail composite FK!
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute(
                        "INSERT INTO fact_evolution_outcome (outcome_id, candidate_id, origin_source, skill_slug, privacy_tier, scope_id, target_kind, action_scope, requires_owner, evaluation_state, deployment_state, min_verification_samples, observed_samples, fixed_commit_sha, auto_merge_blocked_by_trial, evidence_bundle_id, event_date_cst, observed_at_utc_ms, ingest_batch_id, updated_at_utc_ms) VALUES ('out-leak-b', 'cand-leak-b', 'fast_sql', 'code-review', 'public', 'global_public', 'public_skill', 'in_skill_autonomous', 0, 'confirmed', 'unchanged', 5, 0, NULL, 1, 'bundle-work-ok', '2026-12-11', ?, 'b-1', ?)",
                        (now_ms, now_ms),
                    )

                # Insert legitimate public & work outcomes, then verify public ADS export exposes ZERO work hashes/IDs!
                conn.execute(
                    "INSERT INTO fact_evolution_outcome (outcome_id, candidate_id, origin_source, skill_slug, privacy_tier, scope_id, target_kind, action_scope, requires_owner, evaluation_state, deployment_state, min_verification_samples, observed_samples, fixed_commit_sha, auto_merge_blocked_by_trial, evidence_bundle_id, event_date_cst, observed_at_utc_ms, ingest_batch_id, updated_at_utc_ms) VALUES ('out-pub-clean', 'cand-pub-clean', 'fast_sql', 'code-review', 'public', 'global_public', 'public_skill', 'in_skill_autonomous', 0, 'confirmed', 'unchanged', 5, 0, NULL, 1, 'bundle-pub-ok', '2026-12-11', ?, 'b-1', ?)",
                    (now_ms, now_ms),
                )
                conn.execute(
                    "INSERT INTO fact_evolution_outcome (outcome_id, candidate_id, origin_source, skill_slug, privacy_tier, scope_id, target_kind, action_scope, requires_owner, baseline_skill_version_sk, evaluation_state, deployment_state, min_verification_samples, observed_samples, fixed_commit_sha, auto_merge_blocked_by_trial, evidence_bundle_id, event_date_cst, observed_at_utc_ms, ingest_batch_id, updated_at_utc_ms) VALUES ('out-work-clean', 'cand-work-clean', 'fast_sql', 'secret-work-skill', 'work', 'work_primary', 'private_work_skill', 'in_skill_autonomous', 0, ?, 'confirmed', 'unchanged', 5, 0, NULL, 1, 'bundle-work-ok', '2026-12-11', ?, 'b-1', ?)",
                    (work_sk, now_ms, now_ms),
                )
                pub_export = [
                    dict(r)
                    for r in conn.execute("SELECT * FROM v_ads_active_evolution_queue WHERE privacy_tier = 'public'").fetchall()
                ]
                serialized = json.dumps(pub_export)
                self.assertNotIn("secret-work-skill", serialized)
                self.assertNotIn("bundle-work-ok", serialized)
                self.assertNotIn("a" * 64, serialized)

                # Seed physical work & public exposures and PROVE:
                # (a) work exposure CANNOT count toward public outcome, and
                # (b) same public skill_exposure_sk CANNOT be counted twice under aliased exposure_ids!
                conn.execute(
                    "INSERT INTO ods_source_generation (device_id, source_kind, agent_host, source_natural_key, first_line_sha256, file_inode_token, generation_token, pointer_uri, last_known_size_bytes, first_seen_utc_ms, retention_status, first_batch_id) VALUES ('dev-primary', 'pi_session', 'pi', 's-exp', ?, 'inode-exp', 'gen-1', 'file://synthetic/s-exp.jsonl', 1024, ?, 'available', 'b-1')",
                    ("b" * 64, now_ms),
                )
                conn.execute(
                    "INSERT INTO dim_skill_version (skill_slug, privacy_tier, scope_id, content_sha256, valid_from_utc_ms, valid_to_utc_ms, is_current, created_at_utc_ms) VALUES ('code-review', 'public', 'global_public', ?, ?, NULL, 1, ?)",
                    ("d" * 64, now_ms - 50000, now_ms - 50000),
                )
                pub_sk = conn.execute("SELECT skill_version_sk FROM dim_skill_version WHERE privacy_tier='public'").fetchone()[0]
                conn.execute(
                    "INSERT INTO fact_session (device_id, agent_host, external_session_id, privacy_tier, scope_id, model_harness_sk, started_at_utc_ms, ended_at_utc_ms, ingested_at_utc_ms, updated_at_utc_ms, event_date_cst, source_generation_id, byte_offset_start, byte_offset_end, excerpt_sha256, ingest_batch_id) VALUES ('dev-primary', 'pi', 'sess-w', 'work', 'work_primary', 1, ?, ?, ?, ?, '2026-12-11', 1, 0, 100, ?, 'b-1')",
                    (now_ms - 1000, now_ms, now_ms, now_ms, "e" * 64),
                )
                conn.execute(
                    "INSERT INTO fact_session (device_id, agent_host, external_session_id, privacy_tier, scope_id, model_harness_sk, started_at_utc_ms, ended_at_utc_ms, ingested_at_utc_ms, updated_at_utc_ms, event_date_cst, source_generation_id, byte_offset_start, byte_offset_end, excerpt_sha256, ingest_batch_id) VALUES ('dev-primary', 'pi', 'sess-p', 'public', 'global_public', 1, ?, ?, ?, ?, '2026-12-11', 1, 0, 100, ?, 'b-1')",
                    (now_ms - 1000, now_ms, now_ms, now_ms, "f" * 64),
                )
                w_sess = conn.execute("SELECT session_sk FROM fact_session WHERE external_session_id='sess-w'").fetchone()[0]
                p_sess = conn.execute("SELECT session_sk FROM fact_session WHERE external_session_id='sess-p'").fetchone()[0]
                conn.execute(
                    "INSERT INTO fact_skill_exposure (session_sk, device_id, agent_host, exposure_natural_id, skill_slug, privacy_tier, scope_id, skill_version_sk, version_resolution_status, model_harness_sk, exposure_kind, occurred_at_utc_ms, ingested_at_utc_ms, event_date_cst, source_generation_id, byte_offset_start, byte_offset_end, excerpt_sha256, ingest_batch_id) VALUES (?, 'dev-primary', 'pi', 'we-1', 'secret-work-skill', 'work', 'work_primary', ?, 'resolved', 1, 'skill_md', ?, ?, '2026-12-11', 1, 0, 50, ?, 'b-1')",
                    (w_sess, work_sk, now_ms, now_ms, "1" * 64),
                )
                conn.execute(
                    "INSERT INTO fact_skill_exposure (session_sk, device_id, agent_host, exposure_natural_id, skill_slug, privacy_tier, scope_id, skill_version_sk, version_resolution_status, model_harness_sk, exposure_kind, occurred_at_utc_ms, ingested_at_utc_ms, event_date_cst, source_generation_id, byte_offset_start, byte_offset_end, excerpt_sha256, ingest_batch_id) VALUES (?, 'dev-primary', 'pi', 'pe-1', 'code-review', 'public', 'global_public', ?, 'resolved', 1, 'skill_md', ?, ?, '2026-12-11', 1, 0, 50, ?, 'b-1')",
                    (p_sess, pub_sk, now_ms, now_ms, "2" * 64),
                )
                w_exp_sk = conn.execute("SELECT skill_exposure_sk FROM fact_skill_exposure WHERE exposure_natural_id='we-1'").fetchone()[0]
                p_exp_sk = conn.execute("SELECT skill_exposure_sk FROM fact_skill_exposure WHERE exposure_natural_id='pe-1'").fetchone()[0]

                # Cross-tier exposure into public outcome MUST fail composite FK / trigger!
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute(
                        "INSERT INTO fact_outcome_verification_exposure (outcome_id, exposure_id, skill_exposure_sk, privacy_tier, scope_id, occurred_at_utc_ms, ingested_at_utc_ms, ingest_batch_id) VALUES ('out-pub-clean', 'alias-work-1', ?, 'public', 'global_public', ?, ?, 'b-1')",
                        (w_exp_sk, now_ms, now_ms),
                    )
                # Same physical public exposure counted under a 2nd aliased exposure_id MUST fail unique index!
                conn.execute(
                    "INSERT INTO fact_outcome_verification_exposure (outcome_id, exposure_id, skill_exposure_sk, privacy_tier, scope_id, occurred_at_utc_ms, ingested_at_utc_ms, ingest_batch_id) VALUES ('out-pub-clean', 'alias-pub-1', ?, 'public', 'global_public', ?, ?, 'b-1')",
                    (p_exp_sk, now_ms, now_ms),
                )
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute(
                        "INSERT INTO fact_outcome_verification_exposure (outcome_id, exposure_id, skill_exposure_sk, privacy_tier, scope_id, occurred_at_utc_ms, ingested_at_utc_ms, ingest_batch_id) VALUES ('out-pub-clean', 'alias-pub-2', ?, 'public', 'global_public', ?, ?, 'b-1')",
                        (p_exp_sk, now_ms + 1, now_ms + 1),
                    )
                # Post-link reclassification / re-pointing / INSERT OR REPLACE MUST fail IMMEDIATELY even under PRAGMA defer_foreign_keys = ON!
                conn.execute("PRAGMA defer_foreign_keys = ON;")
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute(
                        "UPDATE fact_skill_exposure SET privacy_tier = 'work', scope_id = 'work_primary', skill_version_sk = ? WHERE skill_exposure_sk = ?",
                        (work_sk, p_exp_sk),
                    )
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute(
                        "UPDATE fact_session SET privacy_tier = 'work', scope_id = 'work_primary' WHERE session_sk = ?",
                        (p_sess,),
                    )
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute(
                        "UPDATE fact_skill_exposure SET session_sk = ? WHERE skill_exposure_sk = ?",
                        (w_sess, p_exp_sk),
                    )
                # INSERT OR REPLACE parent session sess-p to work/work_primary under defer_foreign_keys=ON MUST abort immediately!
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute(
                        "INSERT OR REPLACE INTO fact_session (session_sk, device_id, agent_host, external_session_id, privacy_tier, scope_id, model_harness_sk, started_at_utc_ms, ended_at_utc_ms, ingested_at_utc_ms, updated_at_utc_ms, event_date_cst, source_generation_id, byte_offset_start, byte_offset_end, excerpt_sha256, ingest_batch_id) VALUES (?, 'dev-primary', 'pi', 'sess-p', 'work', 'work_primary', 1, ?, ?, ?, ?, '2026-12-11', 1, 0, 100, ?, 'b-1')",
                        (p_sess, now_ms - 1000, now_ms, now_ms, now_ms, "f" * 64),
                    )
                # INSERT OR REPLACE verified exposure pe-1 MUST also abort immediately!
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute(
                        "INSERT OR REPLACE INTO fact_skill_exposure (skill_exposure_sk, session_sk, device_id, agent_host, exposure_natural_id, skill_slug, privacy_tier, scope_id, skill_version_sk, version_resolution_status, model_harness_sk, exposure_kind, occurred_at_utc_ms, ingested_at_utc_ms, event_date_cst, source_generation_id, byte_offset_start, byte_offset_end, excerpt_sha256, ingest_batch_id) VALUES (?, ?, 'dev-primary', 'pi', 'pe-1', 'secret-work-skill', 'work', 'work_primary', ?, 'resolved', 1, 'skill_md', ?, ?, '2026-12-11', 1, 0, 50, ?, 'b-1')",
                        (p_exp_sk, w_sess, work_sk, now_ms, now_ms, "2" * 64),
                    )
                # Surrogate PK mutation (both declared column AND rowid/_rowid_/oid aliases) under defer_foreign_keys=ON MUST abort immediately!
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute("UPDATE fact_session SET session_sk = 99999 WHERE session_sk = ?", (p_sess,))
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute("UPDATE fact_session SET rowid = 88888 WHERE session_sk = ?", (p_sess,))
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute("UPDATE fact_skill_exposure SET skill_exposure_sk = 99999 WHERE skill_exposure_sk = ?", (p_exp_sk,))
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute("UPDATE fact_skill_exposure SET _rowid_ = 88888 WHERE skill_exposure_sk = ?", (p_exp_sk,))
                # Scorer-referenced session cannot be deleted/replaced either
                conn.execute(
                    "INSERT INTO fact_session (device_id, agent_host, external_session_id, privacy_tier, scope_id, model_harness_sk, started_at_utc_ms, ended_at_utc_ms, ingested_at_utc_ms, updated_at_utc_ms, event_date_cst, source_generation_id, byte_offset_start, byte_offset_end, excerpt_sha256, ingest_batch_id) VALUES ('dev-primary', 'pi', 'sess-scored-only', 'public', 'global_public', 1, ?, ?, ?, ?, '2026-12-11', 1, 0, 100, ?, 'b-1')",
                    (now_ms - 1000, now_ms, now_ms, now_ms, "3" * 64),
                )
                s_scored = conn.execute("SELECT session_sk FROM fact_session WHERE external_session_id='sess-scored-only'").fetchone()[0]
                conn.execute(
                    "INSERT INTO dwd_evidence_bundle (evidence_bundle_id, eval_kind, privacy_tier, scope_id, zero_pii_verified, evidence_complete, scorable, raw_pointer_count, bundle_sha256, assembled_at_utc_ms, ingest_batch_id, source_session_sk) VALUES ('bundle-pub-scored', 'skill_edit_review', 'public', 'global_public', 1, 1, 1, 1, ?, ?, 'b-1', ?)",
                    ("a" * 64, now_ms, s_scored),
                )
                conn.execute(
                    "INSERT INTO fact_scorer_judgement (scorer_slug, judgement_natural_id, skill_slug, privacy_tier, scope_id, session_sk, device_id, judge_model_harness_sk, verdict, label, score, passed, evidence_complete, evidence_bundle_id, occurred_at_utc_ms, ingested_at_utc_ms, event_date_cst, ingest_batch_id) VALUES ('pr-q', 'j-s1', 'code-review', 'public', 'global_public', ?, 'dev-primary', 1, 'scored', 'approve', 0.9, 1, 1, 'bundle-pub-scored', ?, ?, '2026-12-11', 'b-1')",
                    (s_scored, now_ms, now_ms),
                )
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute("DELETE FROM fact_session WHERE session_sk = ?", (s_scored,))
                conn.execute("PRAGMA defer_foreign_keys = OFF;")
                conn.commit()
            finally:
                conn.close()

            # Reopen file DB and confirm parent session join match AND PRAGMA foreign_key_check == []
            conn2 = _open_writer_connection(db_path)
            try:
                self.assertEqual(conn2.execute("PRAGMA foreign_key_check;").fetchall(), [])
                joined = conn2.execute(
                    "SELECT e.session_sk, e.privacy_tier AS exp_tier, e.scope_id AS exp_scope, s.privacy_tier AS sess_tier, s.scope_id AS sess_scope FROM fact_skill_exposure AS e INNER JOIN fact_session AS s ON s.session_sk = e.session_sk WHERE e.exposure_natural_id='pe-1'"
                ).fetchone()
                self.assertEqual(
                    (joined["session_sk"], joined["exp_tier"], joined["exp_scope"], joined["sess_tier"], joined["sess_scope"]),
                    (p_sess, "public", "global_public", "public", "global_public"),
                )
            finally:
                conn2.close()

    def test_05_real_short_file_append_truncate_rotate_and_ods_immutability(self) -> None:
        now_ms = 1796947200000
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            log_file = tmp / "session.jsonl"
            # Start with a short ~1KB file (smaller than 4KB!)
            line1 = json.dumps({"seq": 1, "pad": "x" * 950}) + "\n"
            log_file.write_text(line1, encoding="utf-8")
            fp_before_append = _first_line_sha256(log_file)
            size_before_append = log_file.stat().st_size

            st_before = log_file.stat()
            inode_before = f"{st_before.st_dev}:{st_before.st_ino}"
            prefix_before = _consumed_prefix_sha256(log_file, size_before_append)

            line2 = json.dumps({"seq": 2, "pad": "y" * 950}) + "\n"
            with log_file.open("a", encoding="utf-8") as fh:
                fh.write(line2)
            fp_after_append = _first_line_sha256(log_file)
            size_after_append = log_file.stat().st_size
            self.assertEqual(fp_before_append, fp_after_append)
            self.assertGreater(size_after_append, size_before_append)
            # Zero-watermark AFTER real append -> single-FD continuity returns True (NOT misclassified as rotated!)
            self.assertTrue(
                _can_continue_same_generation(
                    log_file,
                    expected_inode_token=inode_before,
                    expected_first_line_sha256=fp_before_append,
                    watermark_offset=0,
                    last_known_size_bytes=size_before_append,
                    expected_consumed_prefix_sha256=None,
                )
            )
            # Inject os.replace INSIDE the verify->read single-FD call chain (after open, before verify & read!):
            # Must still verify against the original open FD and return the ORIGINAL line2 bytes (zero TOCTOU)!
            replacement_tmp = tmp / "session-replacement.tmp"
            replacement_tmp.write_text(line1 + json.dumps({"seq": 777, "pad": "R" * 950}) + "\n", encoding="utf-8")
            ok_chain, continued_bytes = _read_continued_bytes_single_fd(
                log_file,
                expected_inode_token=inode_before,
                expected_first_line_sha256=fp_before_append,
                watermark_offset=size_before_append,
                last_known_size_bytes=size_before_append,
                expected_consumed_prefix_sha256=prefix_before,
                on_after_open=lambda: os.replace(replacement_tmp, log_file),
            )
            self.assertTrue(ok_chain)
            self.assertEqual(continued_bytes.decode("utf-8"), line2)

            # Now calling helper on the SAME path log_file (which now points to the replacement inode with same line1) MUST return False!
            self.assertFalse(
                _can_continue_same_generation(
                    log_file,
                    expected_inode_token=inode_before,
                    expected_first_line_sha256=fp_before_append,
                    watermark_offset=0,
                    last_known_size_bytes=size_before_append,
                    expected_consumed_prefix_sha256=None,
                )
            )

            # Restore fresh log_file for subsequent >16 KiB mid-file rewrite test
            log_file.write_text(line1 + line2, encoding="utf-8")
            st_restored = log_file.stat()
            inode_before = f"{st_restored.st_dev}:{st_restored.st_ino}"
            self.assertTrue(
                _can_continue_same_generation(
                    log_file,
                    expected_inode_token=inode_before,
                    expected_first_line_sha256=fp_before_append,
                    watermark_offset=size_before_append,
                    last_known_size_bytes=size_before_append,
                    expected_consumed_prefix_sha256=prefix_before,
                )
            )

            # Unconsumed tail truncation counterexample (200B -> 150B with watermark at 100B):
            # Prefix [0, size_before_append) is unchanged, yet size < last_known_size_bytes -> MUST force new generation!
            self.assertFalse(
                _can_continue_same_generation(
                    log_file,
                    expected_inode_token=inode_before,
                    expected_first_line_sha256=fp_before_append,
                    watermark_offset=size_before_append,
                    last_known_size_bytes=size_after_append + 50,
                    expected_consumed_prefix_sha256=prefix_before,
                )
            )

            # Grow file past 16 KiB, record full-prefix watermark, then rewrite ONLY mid-file line 2
            # while keeping line 1 AND the final 6 KiB byte-identical AND appending more data!
            filler_tail = "".join(json.dumps({"seq": 10 + i, "pad": "t" * 1000}) + "\n" for i in range(16))
            with log_file.open("a", encoding="utf-8") as fh:
                fh.write(filler_tail)
            wm_16k = log_file.stat().st_size
            self.assertGreater(wm_16k, 16384)
            prefix_16k = _consumed_prefix_sha256(log_file, wm_16k)

            # Mid-file equal-length rewrite outside final 4 KiB window + extra trailing append:
            rewritten_line2 = json.dumps({"seq": 2, "pad": "Z" * 950}) + "\n"
            extra_append = json.dumps({"seq": 99, "pad": "w" * 200}) + "\n"
            log_file.write_text(line1 + rewritten_line2 + filler_tail + extra_append, encoding="utf-8")
            self.assertEqual(_first_line_sha256(log_file), fp_before_append)
            self.assertGreater(log_file.stat().st_size, wm_16k)
            # Full-prefix check catches mid-file rewrite outside last 4 KiB!
            self.assertFalse(
                _can_continue_same_generation(
                    log_file,
                    expected_inode_token=inode_before,
                    expected_first_line_sha256=fp_before_append,
                    watermark_offset=wm_16k,
                    last_known_size_bytes=wm_16k,
                    expected_consumed_prefix_sha256=prefix_16k,
                )
            )

            # Rotate/truncate file with new first line -> fingerprint changes -> new generation minted!
            rotated_line = json.dumps({"seq": 100, "pad": "z" * 400}) + "\n"
            log_file.write_text(rotated_line, encoding="utf-8")
            fp_after_rotate = _first_line_sha256(log_file)
            self.assertNotEqual(fp_after_rotate, fp_before_append)

            db_path = self._create_file_db(tmp)
            conn = _open_writer_connection(db_path)
            try:
                self._seed_base_dims(conn)
                conn.execute(
                    "INSERT INTO ods_source_generation (device_id, source_kind, agent_host, source_natural_key, first_line_sha256, file_inode_token, generation_token, pointer_uri, last_known_size_bytes, first_seen_utc_ms, retention_status, first_batch_id) VALUES ('dev-primary', 'pi_session', 'pi', 'session.jsonl', ?, ?, 'gen-1', 'file://synthetic/session.jsonl', ?, ?, 'available', 'b-1')",
                    (fp_before_append, inode_before, size_before_append, now_ms),
                )
                gen1_id = conn.execute("SELECT generation_id FROM ods_source_generation WHERE generation_token='gen-1'").fetchone()[0]
                # Negative: positive watermark with NULL consumed_prefix_sha256 rejected by CHECK!
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute(
                        "INSERT INTO ods_ingest_watermark (device_id, source_kind, source_natural_key, current_generation_id, watermark_byte_offset, consumed_prefix_sha256, file_mtime_epoch_ms, collection_status, last_batch_id, updated_at_utc_ms) VALUES ('dev-primary', 'pi_session', 'session.jsonl', ?, 128, NULL, ?, 'ok', 'b-1', ?)",
                        (gen1_id, now_ms, now_ms),
                    )
                conn.execute(
                    "INSERT INTO ods_ingest_watermark (device_id, source_kind, source_natural_key, current_generation_id, watermark_byte_offset, consumed_prefix_sha256, file_mtime_epoch_ms, collection_status, last_batch_id, updated_at_utc_ms) VALUES ('dev-primary', 'pi_session', 'session.jsonl', ?, ?, ?, ?, 'ok', 'b-1', ?)",
                    (gen1_id, wm_16k, prefix_16k, now_ms, now_ms),
                )
                # Same-generation append succeeds
                conn.execute("UPDATE ods_source_generation SET last_known_size_bytes = ? WHERE generation_id = ?", (size_after_append, gen1_id))
                # Truncation in place fails trigger
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute("UPDATE ods_source_generation SET last_known_size_bytes = 100 WHERE generation_id = ?", (gen1_id,))
                # INSERT OR REPLACE in place on same generation_id blocked by BEFORE DELETE trigger!
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute(
                        "INSERT OR REPLACE INTO ods_source_generation (generation_id, device_id, source_kind, agent_host, source_natural_key, first_line_sha256, file_inode_token, generation_token, pointer_uri, last_known_size_bytes, first_seen_utc_ms, retention_status, first_batch_id) VALUES (?, 'dev-primary', 'pi_session', 'pi', 'session.jsonl', ?, ?, 'gen-hijack', 'file://synthetic/session.jsonl', 500, ?, 'available', 'b-1')",
                        (gen1_id, fp_after_rotate, inode_before, now_ms),
                    )
                # Proper rotation: mark gen-1 rotated, insert gen-2
                conn.execute("UPDATE ods_source_generation SET retention_status = 'rotated' WHERE generation_id = ?", (gen1_id,))
                conn.execute(
                    "INSERT INTO ods_source_generation (device_id, source_kind, agent_host, source_natural_key, first_line_sha256, file_inode_token, generation_token, pointer_uri, last_known_size_bytes, first_seen_utc_ms, retention_status, first_batch_id) VALUES ('dev-primary', 'pi_session', 'pi', 'session.jsonl', ?, 'inode-2', 'gen-2', 'file://synthetic/session.jsonl', ?, ?, 'available', 'b-1')",
                    (fp_after_rotate, len(rotated_line.encode("utf-8")), now_ms + 1000),
                )
            finally:
                conn.close()

    def test_06_auxiliary_local_work_and_info_flow_coverage_expectations(self) -> None:
        now_ms = 1796947200000
        old_ms = now_ms - (90 * 86400000)
        as_of = date(2026, 12, 11)
        with tempfile.TemporaryDirectory() as td:
            db_path = self._create_file_db(Path(td))
            conn = _open_writer_connection(db_path)
            try:
                # Simulate an independent AUXILIARY local warehouse (ONLY auxiliary device exists!)
                conn.execute("INSERT INTO ods_warehouse_clock (clock_id, as_of_utc_ms, as_of_date_cst, updated_at_utc_ms) VALUES (1, ?, '2026-12-11', ?)", (now_ms, now_ms))
                conn.execute("INSERT INTO dim_device (device_id, host_role, collection_status, created_at_utc_ms, updated_at_utc_ms) VALUES ('dev-aux', 'auxiliary', 'active', ?, ?)", (old_ms, now_ms))
                conn.execute("INSERT INTO dim_agent_host (agent_host, display_name, log_format, supports_skill_exposure, supports_token_usage, created_at_utc_ms) VALUES ('pi', 'Pi', 'jsonl', 1, 1, ?)", (old_ms,))
                conn.execute(
                    "INSERT INTO dim_skill_version (skill_slug, privacy_tier, scope_id, content_sha256, valid_from_utc_ms, valid_to_utc_ms, is_current, created_at_utc_ms) VALUES ('aux-work-skill', 'work', 'work_aux', ?, ?, NULL, 1, ?)",
                    ("4" * 64, old_ms, old_ms),
                )
                conn.execute(
                    "INSERT INTO dim_rule (rule_id, skill_slug, rule_kind, privacy_tier, scope_id, active_flag, introduced_at_utc_ms, updated_at_utc_ms) VALUES ('rule-aux-1', 'aux-work-skill', 'checklist', 'work', 'work_aux', 1, ?, ?)",
                    (old_ms, now_ms),
                )
                # Register explicit coverage expectations: pi_session (skill_exposure) + info_flow_event (rule_reference)
                conn.executemany(
                    "INSERT INTO dim_coverage_expectation (privacy_tier, scope_id, device_id, source_kind, metric_family, is_required, created_at_utc_ms) VALUES ('work', 'work_aux', 'dev-aux', ?, ?, 1, ?)",
                    [
                        ("pi_session", "skill_exposure", old_ms),
                        ("info_flow_event", "rule_reference", old_ms),
                    ],
                )
                # Populate 60 days of pi_session ONLY (info_flow_event halted for 30 days!)
                for delta in range(60):
                    dstr = (as_of - timedelta(days=delta)).isoformat()
                    conn.execute(
                        "INSERT INTO dws_collection_coverage_daily (event_date_cst, device_id, source_kind, privacy_tier, scope_id, coverage_status, refreshed_at_utc_ms) VALUES (?, 'dev-aux', 'pi_session', 'work', 'work_aux', 'complete', ?)",
                        (dstr, now_ms),
                    )
                # Auxiliary local work zombie CAN confirm (only depends on skill_exposure expectations),
                # while 30d rule view MUST stay unknown because info_flow_event coverage is missing (P1 #7)!
                z = conn.execute("SELECT zombie_candidate_status FROM v_ads_zombie_skills_60d WHERE skill_slug='aux-work-skill'").fetchone()
                r = conn.execute("SELECT coverage_status, unobserved_confirmed, auto_retire_eligible FROM v_ads_unobserved_rule_refs_30d WHERE rule_id='rule-aux-1'").fetchone()
                self.assertEqual(z["zombie_candidate_status"], "confirmed_zombie_60d")
                self.assertEqual(r["coverage_status"], "unknown_insufficient_coverage")
                self.assertEqual(r["unobserved_confirmed"], 0)
                self.assertEqual(r["auto_retire_eligible"], 0)

                # Fill all 30 days of info_flow_event -> now 30d rule view confirms complete_30d (still auto_retire_eligible=0)
                for delta in range(30):
                    dstr = (as_of - timedelta(days=delta)).isoformat()
                    conn.execute(
                        "INSERT INTO dws_collection_coverage_daily (event_date_cst, device_id, source_kind, privacy_tier, scope_id, coverage_status, refreshed_at_utc_ms) VALUES (?, 'dev-aux', 'info_flow_event', 'work', 'work_aux', 'complete', ?)",
                        (dstr, now_ms),
                    )
                r2 = conn.execute("SELECT coverage_status, unobserved_confirmed, auto_retire_eligible FROM v_ads_unobserved_rule_refs_30d WHERE rule_id='rule-aux-1'").fetchone()
                self.assertEqual(r2["coverage_status"], "complete_30d")
                self.assertEqual(r2["unobserved_confirmed"], 1)
                self.assertEqual(r2["auto_retire_eligible"], 0)

                # Dual-device offline counterexample across ALL 3 ADS views:
                conn.execute("INSERT INTO dim_device (device_id, host_role, collection_status, created_at_utc_ms, updated_at_utc_ms) VALUES ('dev-primary', 'primary', 'offline', ?, ?)", (old_ms, now_ms))
                conn.execute(
                    "INSERT INTO dim_skill_version (skill_slug, privacy_tier, scope_id, content_sha256, valid_from_utc_ms, valid_to_utc_ms, is_current, created_at_utc_ms) VALUES ('shared-pub', 'public', 'global_public', ?, ?, NULL, 1, ?)",
                    ("5" * 64, old_ms, old_ms),
                )
                conn.execute(
                    "INSERT INTO dim_rule (rule_id, skill_slug, rule_kind, privacy_tier, scope_id, active_flag, introduced_at_utc_ms, updated_at_utc_ms) VALUES ('rule-pub-1', 'shared-pub', 'checklist', 'public', 'global_public', 1, ?, ?)",
                    (old_ms, now_ms),
                )
                conn.executemany(
                    "INSERT INTO dim_coverage_expectation (privacy_tier, scope_id, device_id, source_kind, metric_family, is_required, created_at_utc_ms) VALUES ('public', 'global_public', ?, 'pi_session', 'skill_exposure', 1, ?)",
                    [("dev-aux", old_ms), ("dev-primary", old_ms)],
                )
                for delta in range(95):
                    dstr = (as_of - timedelta(days=delta)).isoformat()
                    conn.execute(
                        "INSERT INTO dws_collection_coverage_daily (event_date_cst, device_id, source_kind, privacy_tier, scope_id, coverage_status, refreshed_at_utc_ms) VALUES (?, 'dev-aux', 'pi_session', 'public', 'global_public', 'complete', ?)",
                        (dstr, now_ms),
                    )
                # While required dev-primary is offline, ALL 3 ADS views fail closed!
                z_off = conn.execute("SELECT zombie_candidate_status FROM v_ads_zombie_skills_60d WHERE skill_slug='shared-pub'").fetchone()
                r_off = conn.execute("SELECT coverage_status, unobserved_confirmed FROM v_ads_unobserved_rule_refs_30d WHERE rule_id='rule-pub-1'").fetchone()
                v_off = conn.execute("SELECT coverage_state, sample_sufficiency_status FROM v_ads_skill_version_comparison WHERE skill_slug='shared-pub'").fetchone()
                self.assertEqual(z_off["zombie_candidate_status"], "unknown_insufficient_coverage")
                self.assertEqual((r_off["coverage_status"], r_off["unobserved_confirmed"]), ("unknown_insufficient_coverage", 0))
                self.assertEqual((v_off["coverage_state"], v_off["sample_sufficiency_status"]), ("missing_coverage", "missing_coverage"))
                # Only after explicitly revoking retired device's expectation (is_required=0) do all 3 confirm!
                conn.execute("UPDATE dim_coverage_expectation SET is_required = 0 WHERE device_id = 'dev-primary' AND privacy_tier = 'public'")
                z_rev = conn.execute("SELECT zombie_candidate_status FROM v_ads_zombie_skills_60d WHERE skill_slug='shared-pub'").fetchone()
                r_rev = conn.execute("SELECT coverage_status, unobserved_confirmed FROM v_ads_unobserved_rule_refs_30d WHERE rule_id='rule-pub-1'").fetchone()
                v_rev = conn.execute("SELECT coverage_state, sample_sufficiency_status FROM v_ads_skill_version_comparison WHERE skill_slug='shared-pub'").fetchone()
                self.assertEqual(z_rev["zombie_candidate_status"], "confirmed_zombie_60d")
                self.assertEqual((r_rev["coverage_status"], r_rev["unobserved_confirmed"]), ("complete_30d", 1))
                self.assertEqual((v_rev["coverage_state"], v_rev["sample_sufficiency_status"]), ("covered", "confirmed_zero_exposures"))
            finally:
                conn.close()

    def test_07_real_schema_7_automations_full_month_zero_same_buddy_collision(self) -> None:
        def make_tpl(tid: str, cron: str, scope: str, stagger: int, bindings: dict) -> dict:
            return {
                "schemaVersion": "rsi-spec/v1",
                "id": tid,
                "displayName": tid,
                "cadence": {"kind": "cron", "cron": cron},
                "hostScope": scope,
                "buddyBindings": bindings,
                "staggerMinutes": stagger,
                "timezone": "Asia/Shanghai",
                "executionMode": "agent",
                "preRunHook": {"enabled": True, "command": "python3 scripts/precheck.py", "onFailure": "skip_run"},
                "silentWhenIdle": True,
                "budgetCap": {"maxTokensPerRun": 100000, "maxDispatchesPerRun": 3},
                "cleanWorktreeRequired": True,
                "enabled": True,
            }

        dual_b = {"primary": "primary_rsi_buddy", "auxiliary": "auxiliary_rsi_buddy"}
        templates = [
            make_tpl("fast-heal-2h", "20 */2 * * *", "dual_host", 20, dual_b),
            make_tpl("daily-dw-and-slow-track", "50 3 * * *", "dual_host", 20, dual_b),
            make_tpl("weekly-mine-prune-bench", "30 4 * * 0", "dual_host", 20, dual_b),
            make_tpl("monthly-whole-skill-gate", "0 9 1 * *", "primary_only", 0, {"primary": "primary_rsi_buddy"}),
        ]
        compiled = _compile_validated_automations(templates, self.validator)
        expected = [
            ("fast-heal-2h::primary", "primary", "primary_rsi_buddy", "20 */2 * * *"),
            ("fast-heal-2h::auxiliary", "auxiliary", "auxiliary_rsi_buddy", "40 */2 * * *"),
            ("daily-dw-and-slow-track::primary", "primary", "primary_rsi_buddy", "50 3 * * *"),
            ("daily-dw-and-slow-track::auxiliary", "auxiliary", "auxiliary_rsi_buddy", "10 4 * * *"),
            ("weekly-mine-prune-bench::primary", "primary", "primary_rsi_buddy", "30 4 * * 0"),
            ("weekly-mine-prune-bench::auxiliary", "auxiliary", "auxiliary_rsi_buddy", "50 4 * * 0"),
            ("monthly-whole-skill-gate::primary", "primary", "primary_rsi_buddy", "0 9 1 * *"),
        ]
        self.assertEqual([(c["instanceId"], c["hostRole"], c["buddyRole"], c["cron"]) for c in compiled], expected)

        # P1 #9: Expand EVERY minute across a full 31-day month (including Sunday the 1st!) -> ZERO same-buddy collisions!
        start_dt = datetime(2026, 11, 1, 0, 0)  # Nov 1, 2026 is a Sunday -> worst-case overlap day!
        by_buddy: dict[str, list[dict]] = {}
        for inst in compiled:
            by_buddy.setdefault(inst["buddyRole"], []).append(inst)

        total_firings = 0
        for minute_offset in range(31 * 24 * 60):
            dt = start_dt + timedelta(minutes=minute_offset)
            for buddy, insts in by_buddy.items():
                fired = [inst["instanceId"] for inst in insts if _cron_matches(inst["cron"], dt)]
                total_firings += len(fired)
                self.assertLessEqual(
                    len(fired),
                    1,
                    f"Same-buddy cron collision for {buddy} at {dt.isoformat()}: {fired}",
                )
        self.assertGreater(total_firings, 700)

    def test_08_pinned_23_plus_1_release_manifest_zero_pii_and_g01(self) -> None:
        # G-01 on schema.sql
        for banned in ("aidash", "aidata", "raven", "gecko", "hermes", "multica", "drop table", "drop view"):
            self.assertNotIn(banned, self.sql_text.lower(), f"G-01 violation in schema.sql: {banned}")

        # Positive & non-false-positive verification of PII scanner
        for synthetic_sample, expected_tag in _SYNTHETIC_PII_CASES:
            self.assertIn(expected_tag, _scan_text_for_pii(synthetic_sample))
        self.assertEqual(
            _scan_text_for_pii("alice@example.com commit=a2e08ab586c0c962b19a74cec89781c8bd6f88fa"),
            [],
        )

        # Works identically on clean committed checkout OR dirty worktree (26 repo + 1 handoff = 27 files)!
        self.assertEqual(len(PHASE1_RELEASE_MANIFEST), 26)
        repo_paths = [REPO_ROOT / rel for rel in PHASE1_RELEASE_MANIFEST]
        for p in repo_paths:
            self.assertTrue(p.is_file(), f"Missing manifest file: {p}")

        handoff_override = os.environ.get("RSI_HANDOFF_SPEC_PATH")
        handoff_path = Path(handoff_override) if handoff_override else DEFAULT_HANDOFF_SPEC_PATH
        if handoff_override:
            self.assertTrue(handoff_path.is_file(), f"Missing handoff spec: {handoff_path}")
            all_targets = [*repo_paths, handoff_path]
            self.assertEqual(len(all_targets), 27)
        elif handoff_path.is_file():
            all_targets = [*repo_paths, handoff_path]
            self.assertEqual(len(all_targets), 27)
        else:
            all_targets = list(repo_paths)
            self.assertEqual(len(all_targets), 26)
        for path in all_targets:
            text = path.read_text(encoding="utf-8")
            if path.resolve() == Path(__file__).resolve():
                # Strip ONLY the 4 exact synthetic literals (NOT entire lines containing scanner function calls!)
                for synthetic_sample, _ in _SYNTHETIC_PII_CASES:
                    text = text.replace(synthetic_sample, "<SYNTHETIC_TEST_LITERAL>")
            hits = _scan_text_for_pii(text)
            self.assertEqual(hits, [], f"Zero-PII hit(s) in {path}: {hits}")

    def test_09_phase15_jev_taste_shadow_tuning_and_meta_rsi_contracts(self) -> None:
        # 1) Taste Rubric schema: universal vs product cross-locks + forbids one_off_context & hard_baseline!
        universal_taste = {
            "schemaVersion": "rsi-spec/v1",
            "rubricId": "arch-deep-modules",
            "displayName": "Deep Module Architecture Taste",
            "tasteScope": "universal_taste",
            "privacyTier": "public",
            "scopeId": "global_public",
            "domain": "architecture_code",
            "constraintTier": "soft_advisory",
            "principles": ["Prefer deep modules with small interfaces over thin pass-through wrappers."],
            "jevQuestions": [
                {
                    "questionId": "q-deep-module",
                    "type": "choice",
                    "prompt": "Does this change deepen an existing module or add a shallow pass-through?",
                    "criteria": "deep adds real behavior behind a small interface; shallow is a thin pass-through wrapper.",
                    "choices": ["deep", "shallow"],
                }
            ],
        }
        self.assertEqual(self.validator.validate(universal_taste, "rsi-taste-rubric.schema.json"), [])
        # Negative: universal_taste with non-global_public scopeId rejected
        self.assertTrue(self.validator.validate({**universal_taste, "scopeId": "repo-app"}, "rsi-taste-rubric.schema.json"))
        # Negative: product_taste with public/global_public rejected
        self.assertTrue(self.validator.validate({**universal_taste, "tasteScope": "product_taste"}, "rsi-taste-rubric.schema.json"))
        # Negative: taste rubric claiming hard_baseline rejected
        self.assertTrue(self.validator.validate({**universal_taste, "constraintTier": "hard_baseline"}, "rsi-taste-rubric.schema.json"))
        # Negative: one_off_context rejected from TasteRubric
        self.assertTrue(self.validator.validate({**universal_taste, "tasteScope": "one_off_context"}, "rsi-taste-rubric.schema.json"))
        # Negative: choice question missing choices array rejected
        bad_choice = {
            **universal_taste,
            "jevQuestions": [{"questionId": "q-1", "type": "choice", "prompt": "Pick", "criteria": "criteria"}],
        }
        self.assertTrue(self.validator.validate(bad_choice, "rsi-taste-rubric.schema.json"))

        # 2) Tuning Config schema validates externalized knobs and rejects out-of-range shadowMinDays
        tuning_cfg = {
            "schemaVersion": "rsi-spec/v1",
            "configId": "default-rsi-tuning",
            "defaultDisclosureLevel": "L0",
            "jevGreyZoneBounds": {"low": 0.30, "high": 0.70, "minMargin": 0.25},
            "slowTrackSampling": {"stratifiedTargetRate": 0.25, "randomBaselineRate": 0.10},
            "shadowPolicy": {
                "minShadowDays": 7,
                "maxShadowDays": 14,
                "minShadowSamples": 5,
                "minPrecision": 0.85,
                "maxFalsePositiveRate": 0.10,
                "demoteFalsePositiveRate": 0.20,
                "demoteZeroHitDays": 30,
            },
            "greyZoneCardBudget": {"maxCardsPerBatch": 5, "cadence": "weekly"},
            "modelTierRouting": {
                "L1_deterministic": {"enabled": True, "provider": "local_script", "fallbackTier": "none"},
                "L15_jev": {"enabled": True, "provider": "local_jev", "timeoutSeconds": 2, "fallbackTier": "L1_deterministic"},
                "L2_fast_semantic": {"enabled": True, "provider": "fast_tier", "reasoningLevel": "medium", "fallbackTier": "L3_frontier_review"},
                "L3_frontier_review": {"enabled": True, "provider": "frontier_tier", "reasoningLevel": "high", "fallbackTier": "none"},
            },
        }
        self.assertEqual(self.validator.validate(tuning_cfg, "rsi-tuning-config.schema.json"), [])
        self.assertEqual(_validate_tuning_semantics(tuning_cfg), [])
        # Negatives: shadowMinDays < 7, disabling L1_deterministic, inverted grey-zone bounds, fallback cycle, candidate work+universal_taste
        self.assertTrue(self.validator.validate({**tuning_cfg, "shadowPolicy": {**tuning_cfg["shadowPolicy"], "minShadowDays": 2}}, "rsi-tuning-config.schema.json"))
        self.assertTrue(
            self.validator.validate(
                {**tuning_cfg, "modelTierRouting": {**tuning_cfg["modelTierRouting"], "L1_deterministic": {"enabled": False, "provider": "local_script", "fallbackTier": "none"}}},
                "rsi-tuning-config.schema.json",
            )
        )
        self.assertIn("jev_grey_low_must_be_lt_high", _validate_tuning_semantics({**tuning_cfg, "jevGreyZoneBounds": {"low": 0.80, "high": 0.20, "minMargin": 0.25}}))
        self.assertIn("min_shadow_days_gt_max", _validate_tuning_semantics({**tuning_cfg, "shadowPolicy": {**tuning_cfg["shadowPolicy"], "minShadowDays": 21, "maxShadowDays": 14}}))
        self.assertIn("max_fp_gt_demote_fp", _validate_tuning_semantics({**tuning_cfg, "shadowPolicy": {**tuning_cfg["shadowPolicy"], "maxFalsePositiveRate": 0.20, "demoteFalsePositiveRate": 0.10}}))
        cyclic_routing = {
            **tuning_cfg["modelTierRouting"],
            "L15_jev": {"enabled": True, "provider": "local_jev", "fallbackTier": "L2_fast_semantic"},
            "L2_fast_semantic": {"enabled": True, "provider": "fast_tier", "fallbackTier": "L15_jev"},
        }
        self.assertTrue(any("fallback_cycle" in e for e in _validate_tuning_semantics({**tuning_cfg, "modelTierRouting": cyclic_routing})))
        bad_cand_taste = {
            "schemaVersion": "rsi-spec/v1",
            "candidateId": "cand-bad-taste",
            "originSource": "slow_semantic",
            "discoveryMethod": "semantic_dossier_miner",
            "privacyTier": "work",
            "scopeId": "work_primary",
            "targetKind": "private_work_skill",
            "targetRef": "job-skills/x/SKILL.md",
            "actionScope": "in_skill_autonomous",
            "requiresOwner": False,
            "imperativeRule": "When X occurs -> do Y.",
            "evidenceBundleId": None,
            "scorerResult": None,
            "ttlExpiresAt": "2027-01-10T00:00:00Z",
            "status": "discovered",
            "tasteScope": "universal_taste",
        }
        self.assertTrue(self.validator.validate(bad_cand_taste, "rsi-candidate.schema.json"))

        # 3) SQLite Meta-RSI views: ods_tuning_config, fact_jev_observation (no fake bundle), fact_candidate, fact_shadow_evaluation + ALL 7 P1 negatives
        now_ms = 1796947200000
        with tempfile.TemporaryDirectory() as td:
            db_path = self._create_file_db(Path(td))
            conn = _open_writer_connection(db_path)
            try:
                self._seed_base_dims(conn)
                conn.execute(
                    "INSERT INTO ods_tuning_config (config_row_id, config_id, min_shadow_days, max_shadow_days, min_shadow_samples, min_shadow_precision, max_shadow_fp_rate, demote_fp_rate, demote_zero_hit_days, updated_at_utc_ms) VALUES (1, 'default-rsi-tuning', 7, 14, 5, 0.85, 0.10, 0.20, 30, ?)",
                    (now_ms,),
                )
                # falcon_jev historical observation ingested into fact_jev_observation WITHOUT forging any EvidenceBundle!
                conn.execute(
                    "INSERT INTO ods_source_generation (device_id, source_kind, agent_host, source_natural_key, first_line_sha256, file_inode_token, generation_token, pointer_uri, last_known_size_bytes, first_seen_utc_ms, retention_status, first_batch_id) VALUES ('dev-primary', 'falcon_jev', NULL, 'falcon.sqlite', ?, 'inode-fj', 'gen-1', 'file://synthetic/falcon.sqlite', 4096, ?, 'available', 'b-1')",
                    ("a" * 64, now_ms),
                )
                fj_gen_id = conn.execute("SELECT generation_id FROM ods_source_generation WHERE source_kind='falcon_jev'").fetchone()[0]
                ext_fp = "e" * 64
                conn.execute(
                    "INSERT INTO fact_jev_observation (device_id, jev_request_id, question_id, source_name, skill_slug, privacy_tier, scope_id, jev_fingerprint_sha256, question_type, result_label, confidence, margin, jev_band, owner_review_status, latency_ms, occurred_at_utc_ms, ingested_at_utc_ms, event_date_cst, source_generation_id, ingest_batch_id) VALUES ('dev-primary', 'ext-req-1', 'q-1', 'my-designer', 'my-designer', 'public', 'global_public', ?, 'choice', 'universal_taste', 0.51, 0.02, 'grey_zone', 'unreviewed', 320, ?, ?, '2026-12-11', ?, 'b-1')",
                    (ext_fp, now_ms - 500, now_ms, fj_gen_id),
                )

                conn.execute(
                    "INSERT INTO ods_source_generation (device_id, source_kind, agent_host, source_natural_key, first_line_sha256, file_inode_token, generation_token, pointer_uri, last_known_size_bytes, first_seen_utc_ms, retention_status, first_batch_id) VALUES ('dev-primary', 'pi_session', 'pi', 's-sh', ?, 'inode-sh', 'gen-1', 'file://synthetic/s-sh.jsonl', 1024, ?, 'available', 'b-1')",
                    ("b" * 64, now_ms),
                )
                sh_gen_id = conn.execute("SELECT generation_id FROM ods_source_generation WHERE source_natural_key='s-sh'").fetchone()[0]
                conn.execute(
                    "INSERT INTO fact_session (device_id, agent_host, external_session_id, privacy_tier, scope_id, model_harness_sk, started_at_utc_ms, ended_at_utc_ms, ingested_at_utc_ms, updated_at_utc_ms, event_date_cst, source_generation_id, byte_offset_start, byte_offset_end, excerpt_sha256, ingest_batch_id) VALUES ('dev-primary', 'pi', 'sess-sh-1', 'public', 'global_public', 1, ?, ?, ?, ?, '2026-12-11', ?, 0, 100, ?, 'b-1')",
                    (now_ms - 1000, now_ms, now_ms, now_ms, sh_gen_id, "c" * 64),
                )
                sess_sk = conn.execute("SELECT session_sk FROM fact_session WHERE external_session_id='sess-sh-1'").fetchone()[0]
                conn.execute(
                    "INSERT INTO dim_rule (rule_id, skill_slug, rule_kind, privacy_tier, scope_id, active_flag, introduced_at_utc_ms, updated_at_utc_ms) VALUES ('rule-shadow-1', 'code-review', 'checklist', 'public', 'global_public', 1, ?, ?)",
                    (now_ms - 40 * 86400000, now_ms),
                )

                # Negative (P1 #4): NULL candidate_id rejected; borrowing another candidate's outcome_id rejected!
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute(
                        "INSERT INTO fact_candidate (candidate_id, origin_source, discovery_method, skill_slug, privacy_tier, scope_id, target_kind, action_scope, requires_owner, status, discovered_at_utc_ms, event_date_cst, ingest_batch_id) VALUES (NULL, 'fast_sql', 'deterministic_sql', 'code-review', 'public', 'global_public', 'public_skill', 'in_skill_autonomous', 0, 'discovered', ?, '2026-12-11', 'b-1')",
                        (now_ms,),
                    )
                conn.execute(
                    "INSERT INTO fact_evolution_outcome (outcome_id, candidate_id, origin_source, skill_slug, privacy_tier, scope_id, target_kind, action_scope, requires_owner, evaluation_state, deployment_state, min_verification_samples, observed_samples, fixed_commit_sha, auto_merge_blocked_by_trial, evidence_bundle_id, event_date_cst, observed_at_utc_ms, ingest_batch_id, updated_at_utc_ms) VALUES ('out-cand-b', 'cand-b-owner', 'fast_sql', 'code-review', 'public', 'global_public', 'public_skill', 'in_skill_autonomous', 0, 'confirmed', 'unchanged', 5, 0, NULL, 1, 'bundle-pub-ok', '2026-12-11', ?, 'b-1', ?)",
                    (now_ms, now_ms),
                )
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute(
                        "INSERT INTO fact_candidate (candidate_id, origin_source, discovery_method, skill_slug, privacy_tier, scope_id, target_kind, action_scope, requires_owner, status, evidence_bundle_id, outcome_id, discovered_at_utc_ms, event_date_cst, ingest_batch_id) VALUES ('cand-a-thief', 'fast_sql', 'deterministic_sql', 'code-review', 'public', 'global_public', 'public_skill', 'in_skill_autonomous', 0, 'promoted_to_outcome', 'bundle-pub-ok', 'out-cand-b', ?, '2026-12-11', 'b-1')",
                        (now_ms,),
                    )

                # Seed 2 candidates: cand-m1 approved at T1 (now_ms-100) AND promoted later at T2 (now_ms+9000) -> T1 replay MUST see accepted=1, promoted=0!
                conn.execute(
                    "INSERT INTO fact_evolution_outcome (outcome_id, candidate_id, origin_source, skill_slug, privacy_tier, scope_id, target_kind, action_scope, requires_owner, evaluation_state, deployment_state, min_verification_samples, observed_samples, fixed_commit_sha, auto_merge_blocked_by_trial, evidence_bundle_id, event_date_cst, observed_at_utc_ms, ingest_batch_id, updated_at_utc_ms) VALUES ('out-cand-m1', 'cand-m1', 'slow_semantic', 'code-review', 'public', 'global_public', 'public_skill', 'in_skill_autonomous', 0, 'observed', 'unchanged', 5, 0, NULL, 1, 'bundle-pub-ok', '2026-12-11', ?, 'b-1', ?)",
                    (now_ms + 9000, now_ms + 9000),
                )
                conn.execute(
                    "INSERT INTO fact_candidate (candidate_id, origin_source, discovery_method, skill_slug, privacy_tier, scope_id, target_kind, action_scope, requires_owner, taste_scope, constraint_tier, status, owner_decision, evidence_bundle_id, outcome_id, duration_ms, cost_usd, token_count, discovered_at_utc_ms, owner_decided_at_utc_ms, promoted_at_utc_ms, event_date_cst, ingest_batch_id) VALUES ('cand-m1', 'slow_semantic', 'semantic_dossier_miner', 'code-review', 'public', 'global_public', 'public_skill', 'in_skill_autonomous', 0, 'universal_taste', 'soft_advisory', 'promoted_to_outcome', 'approved', 'bundle-pub-ok', 'out-cand-m1', 1200, 0.02, 1500, ?, ?, ?, '2026-12-11', 'b-1')",
                    (now_ms - 200, now_ms - 100, now_ms + 9000),
                )
                conn.execute(
                    "INSERT INTO fact_candidate (candidate_id, origin_source, discovery_method, skill_slug, privacy_tier, scope_id, target_kind, action_scope, requires_owner, taste_scope, constraint_tier, status, owner_decision, evidence_bundle_id, duration_ms, cost_usd, token_count, discovered_at_utc_ms, owner_decided_at_utc_ms, event_date_cst, ingest_batch_id) VALUES ('cand-m2', 'fast_sql', 'deterministic_sql', 'code-review', 'public', 'global_public', 'public_skill', 'in_skill_autonomous', 0, NULL, 'soft_advisory', 'rejected', 'rejected', 'bundle-pub-ok', 300, 0.0, 0, ?, ?, '2026-12-11', 'b-1')",
                    (now_ms - 200, now_ms - 100),
                )

                # Seed 3 RSI L1.5 Jev grey-zone judgements:
                # 1 unreviewed before as_of, 1 confirmed (owner_agreed=1 -> MUST dequeue!), 1 future sub-day (> as_of_utc_ms -> excluded by as_of replay!)
                fp = "f" * 64
                conn.execute(
                    "INSERT INTO dwd_evidence_bundle (evidence_bundle_id, eval_kind, privacy_tier, scope_id, zero_pii_verified, evidence_complete, scorable, raw_pointer_count, bundle_sha256, assembled_at_utc_ms, ingest_batch_id, source_session_sk) VALUES ('bundle-pub-sess', 'skill_edit_review', 'public', 'global_public', 1, 1, 1, 1, ?, ?, 'b-1', ?)",
                    ("b" * 64, now_ms - 300, sess_sk),
                )
                conn.execute(
                    "INSERT INTO fact_scorer_judgement (scorer_slug, judgement_natural_id, skill_slug, privacy_tier, scope_id, session_sk, device_id, judge_model_harness_sk, judge_tier, verdict, label, score, passed, evidence_complete, evidence_bundle_id, jev_request_id, jev_fingerprint_sha256, jev_confidence, jev_margin, jev_band, owner_review_status, latency_ms, cost_usd, token_count, occurred_at_utc_ms, ingested_at_utc_ms, event_date_cst, ingest_batch_id) VALUES ('taste-router', 'jev-j-1', 'code-review', 'public', 'global_public', ?, 'dev-primary', 1, 'L15_jev', 'scored', 'universal_taste', 0.52, 0, 1, 'bundle-pub-sess', 'jev-req-1', ?, 0.52, 0.04, 'grey_zone', 'unreviewed', 450, 0.001, 200, ?, ?, '2026-12-11', 'b-1')",
                    (sess_sk, fp, now_ms - 300, now_ms - 300),
                )
                conn.execute(
                    "INSERT INTO fact_scorer_judgement (scorer_slug, judgement_natural_id, skill_slug, privacy_tier, scope_id, session_sk, device_id, judge_model_harness_sk, judge_tier, verdict, label, score, passed, evidence_complete, evidence_bundle_id, jev_request_id, jev_fingerprint_sha256, jev_confidence, jev_margin, jev_band, owner_review_status, owner_agreed, owner_reviewed_at_utc_ms, latency_ms, cost_usd, token_count, occurred_at_utc_ms, ingested_at_utc_ms, event_date_cst, ingest_batch_id) VALUES ('taste-router', 'jev-j-2', 'code-review', 'public', 'global_public', ?, 'dev-primary', 1, 'L15_jev', 'scored', 'universal_taste', 0.52, 0, 1, 'bundle-pub-sess', 'jev-req-2', ?, 0.52, 0.04, 'grey_zone', 'confirmed', 1, ?, 450, 0.001, 200, ?, ?, '2026-12-11', 'b-1')",
                    (sess_sk, fp, now_ms - 50, now_ms - 200, now_ms - 200),
                )
                # Future same-day judgement (occurred_at_utc_ms > clock as_of_utc_ms) MUST be excluded!
                conn.execute(
                    "INSERT INTO fact_scorer_judgement (scorer_slug, judgement_natural_id, skill_slug, privacy_tier, scope_id, session_sk, device_id, judge_model_harness_sk, judge_tier, verdict, label, score, passed, evidence_complete, evidence_bundle_id, jev_request_id, jev_fingerprint_sha256, jev_confidence, jev_margin, jev_band, owner_review_status, latency_ms, cost_usd, token_count, occurred_at_utc_ms, ingested_at_utc_ms, event_date_cst, ingest_batch_id) VALUES ('taste-router', 'jev-j-future', 'code-review', 'public', 'global_public', ?, 'dev-primary', 1, 'L15_jev', 'scored', 'universal_taste', 0.52, 0, 1, 'bundle-pub-sess', 'jev-req-future', ?, 0.52, 0.04, 'grey_zone', 'unreviewed', 450, 0.001, 200, ?, ?, '2026-12-11', 'b-1')",
                    (sess_sk, fp, now_ms + 5000, now_ms + 5000),
                )

                # Negative (P1 #1): discovered candidate with non-null promoted_at_utc_ms rejected; UPDATE AND INSERT OR REPLACE overwriting milestone rejected!
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute(
                        "INSERT INTO fact_candidate (candidate_id, origin_source, discovery_method, skill_slug, privacy_tier, scope_id, target_kind, action_scope, requires_owner, status, promoted_at_utc_ms, discovered_at_utc_ms, event_date_cst, ingest_batch_id) VALUES ('cand-bad-ts', 'fast_sql', 'deterministic_sql', 'code-review', 'public', 'global_public', 'public_skill', 'in_skill_autonomous', 0, 'discovered', ?, ?, '2026-12-11', 'b-1')",
                        (now_ms, now_ms - 100),
                    )
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute("UPDATE fact_candidate SET owner_decided_at_utc_ms = ? WHERE candidate_id = 'cand-m1'", (now_ms + 50000,))
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute(
                        "INSERT OR REPLACE INTO fact_candidate (candidate_id, origin_source, discovery_method, skill_slug, privacy_tier, scope_id, target_kind, action_scope, requires_owner, taste_scope, constraint_tier, status, owner_decision, evidence_bundle_id, outcome_id, duration_ms, cost_usd, token_count, discovered_at_utc_ms, owner_decided_at_utc_ms, promoted_at_utc_ms, event_date_cst, ingest_batch_id) VALUES ('cand-m1', 'slow_semantic', 'semantic_dossier_miner', 'code-review', 'public', 'global_public', 'public_skill', 'in_skill_autonomous', 0, 'universal_taste', 'soft_advisory', 'promoted_to_outcome', 'approved', 'bundle-pub-ok', 'out-cand-m1', 1200, 0.02, 1500, ?, ?, ?, '2026-12-11', 'b-1')",
                        (now_ms - 200, now_ms + 50000, now_ms + 9000),
                    )

                # Also verify REPLACE on a milestone-less discovered candidate (to rewrite discovered_at_utc_ms) is blocked!
                conn.execute(
                    "INSERT INTO fact_candidate (candidate_id, origin_source, discovery_method, skill_slug, privacy_tier, scope_id, target_kind, action_scope, requires_owner, status, discovered_at_utc_ms, event_date_cst, ingest_batch_id) VALUES ('cand-disc-only', 'fast_sql', 'deterministic_sql', 'code-review', 'public', 'global_public', 'public_skill', 'in_skill_autonomous', 0, 'discovered', ?, '2026-12-11', 'b-1')",
                    (now_ms - 500,),
                )
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute(
                        "INSERT OR REPLACE INTO fact_candidate (candidate_id, origin_source, discovery_method, skill_slug, privacy_tier, scope_id, target_kind, action_scope, requires_owner, status, discovered_at_utc_ms, event_date_cst, ingest_batch_id) VALUES ('cand-disc-only', 'fast_sql', 'deterministic_sql', 'code-review', 'public', 'global_public', 'public_skill', 'in_skill_autonomous', 0, 'discovered', ?, '2026-12-11', 'b-1')",
                        (now_ms + 500,),
                    )

                # Initialize monotonic ods_sealed_watermark at now_ms - 1000 before ingesting b-1 labels
                conn.execute("INSERT INTO ods_sealed_watermark (watermark_id, sealed_utc_ms, updated_at_utc_ms) VALUES (1, ?, ?)", (now_ms - 1000, now_ms - 1000))

                # Negative (P1 #3): pre-trial sample (occurred_at_utc_ms < trial.started_at_utc_ms) rejected immediately!
                rv_sha = "1" * 64
                as_of = date(2026, 12, 11)
                conn.execute(
                    "INSERT INTO dim_shadow_trial (trial_id, rule_id, rule_version_sha256, privacy_tier, scope_id, started_at_utc_ms, ingest_batch_id) VALUES ('trial-1', 'rule-shadow-1', ?, 'public', 'global_public', ?, 'b-1')",
                    (rv_sha, now_ms - 6 * 86400000 - 2000),
                )
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute(
                        "INSERT INTO fact_shadow_evaluation (shadow_eval_natural_id, rule_id, rule_version_sha256, trial_id, privacy_tier, scope_id, session_sk, would_block, occurred_at_utc_ms, event_date_cst, ingest_batch_id) VALUES ('sh-pretrial', 'rule-shadow-1', ?, 'trial-1', 'public', 'global_public', ?, 1, ?, '2026-12-01', 'b-1')",
                        (rv_sha, sess_sk, now_ms - 10 * 86400000),
                    )
                conn.execute(
                    "INSERT INTO fact_shadow_evaluation (shadow_eval_natural_id, rule_id, rule_version_sha256, trial_id, privacy_tier, scope_id, session_sk, would_block, occurred_at_utc_ms, event_date_cst, ingest_batch_id) VALUES ('sh-nonblock', 'rule-shadow-1', ?, 'trial-1', 'public', 'global_public', ?, 0, ?, '2026-12-11', 'b-1')",
                    (rv_sha, sess_sk, now_ms - 100),
                )
                nb_sk = conn.execute("SELECT shadow_eval_sk FROM fact_shadow_evaluation WHERE shadow_eval_natural_id='sh-nonblock'").fetchone()[0]
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute(
                        "INSERT INTO fact_shadow_label_event (shadow_eval_sk, label_seq, confirmed_true_positive, confirmed_false_positive, missed_signal_flagged, recorded_at_utc_ms, ingest_batch_id) VALUES (?, 1, 1, 0, 0, ?, 'b-1')",
                        (nb_sk, now_ms - 50),
                    )
                # Insert 7 days chronologically (delta=6 down to 0) with monotonic commit recorded_at_utc_ms > clock(now_ms-1000)
                for idx_chrono, delta in enumerate(range(6, -1, -1)):
                    dstr = (as_of - timedelta(days=delta)).isoformat()
                    ts = now_ms - delta * 86400000 - 1000
                    rec_ts = now_ms - 900 + idx_chrono * 10
                    conn.execute(
                        "INSERT INTO fact_shadow_evaluation (shadow_eval_natural_id, rule_id, rule_version_sha256, trial_id, privacy_tier, scope_id, session_sk, would_block, occurred_at_utc_ms, event_date_cst, ingest_batch_id) VALUES (?, 'rule-shadow-1', ?, 'trial-1', 'public', 'global_public', ?, 1, ?, ?, 'b-1')",
                        (f"sh-{delta}", rv_sha, sess_sk, ts, dstr),
                    )
                    ev_sk = conn.execute("SELECT shadow_eval_sk FROM fact_shadow_evaluation WHERE shadow_eval_natural_id=?", (f"sh-{delta}",)).fetchone()[0]
                    conn.execute(
                        "INSERT INTO fact_shadow_label_event (shadow_eval_sk, label_seq, confirmed_true_positive, confirmed_false_positive, missed_signal_flagged, recorded_at_utc_ms, ingest_batch_id) VALUES (?, 1, 1, 0, 0, ?, 'b-1')",
                        (ev_sk, rec_ts),
                    )
                sh0_sk = conn.execute("SELECT shadow_eval_sk FROM fact_shadow_evaluation WHERE shadow_eval_natural_id='sh-0'").fetchone()[0]
                # Negative (P1 #2a): satisfies batch start (now_ms-1000) & > clock(now_ms-1000), yet BELOW global log high-water mark (now_ms-840) -> MUST fail!
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute(
                        "INSERT INTO fact_shadow_label_event (shadow_eval_sk, label_seq, confirmed_true_positive, confirmed_false_positive, missed_signal_flagged, recorded_at_utc_ms, ingest_batch_id) VALUES (?, 2, 0, 1, 0, ?, 'b-1')",
                        (sh0_sk, now_ms - 880),
                    )
                # Seal monotonic ods_sealed_watermark to now_ms -> rewinding ods_sealed_watermark MUST fail!
                # And rewinding query cursor ods_warehouse_clock does NOT permit backfilling b-1 at now_ms-50!
                conn.execute("UPDATE ods_sealed_watermark SET sealed_utc_ms = ?, updated_at_utc_ms = ? WHERE watermark_id = 1", (now_ms, now_ms))
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute("UPDATE ods_sealed_watermark SET sealed_utc_ms = ? WHERE watermark_id = 1", (now_ms - 1000,))
                conn.execute("UPDATE ods_warehouse_clock SET as_of_utc_ms = ? WHERE clock_id = 1", (now_ms - 1000,))
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute(
                        "INSERT INTO fact_shadow_label_event (shadow_eval_sk, label_seq, confirmed_true_positive, confirmed_false_positive, missed_signal_flagged, recorded_at_utc_ms, ingest_batch_id) VALUES (?, 2, 0, 1, 0, ?, 'b-1')",
                        (sh0_sk, now_ms - 50),
                    )
                conn.execute("UPDATE ods_warehouse_clock SET as_of_utc_ms = ? WHERE clock_id = 1", (now_ms,))

                # Negative: non-existent batch under defer_foreign_keys=ON fails IMMEDIATELY in BEFORE INSERT trigger!
                conn.execute("PRAGMA defer_foreign_keys = ON;")
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute(
                        "INSERT INTO fact_shadow_label_event (shadow_eval_sk, label_seq, confirmed_true_positive, confirmed_false_positive, missed_signal_flagged, recorded_at_utc_ms, ingest_batch_id) VALUES (?, 2, 0, 1, 0, ?, 'b-nonexistent')",
                        (sh0_sk, now_ms + 100),
                    )
                conn.execute("PRAGMA defer_foreign_keys = OFF;")
                # Append a FUTURE relabel in later batch b-future at now_ms + 9000 -> succeeds and MUST NOT alter replay at sealed clock=now_ms!
                conn.execute(
                    "INSERT INTO ods_ingest_batch (batch_id, device_id, collector_name, collector_version, started_at_utc_ms, finished_at_utc_ms, status) VALUES ('b-future', 'dev-primary', 'shadow_labeler', '1.0.0', ?, ?, 'committed')",
                    (now_ms + 8000, now_ms + 9500),
                )
                # Batch start immutability: UPDATE started_at_utc_ms, DELETE, and INSERT OR REPLACE all fail!
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute("UPDATE ods_ingest_batch SET started_at_utc_ms = ? WHERE batch_id = 'b-future'", (now_ms + 50,))
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute("DELETE FROM ods_ingest_batch WHERE batch_id = 'b-future'")
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute(
                        "INSERT OR REPLACE INTO ods_ingest_batch (batch_id, device_id, collector_name, collector_version, started_at_utc_ms, finished_at_utc_ms, status) VALUES ('b-future', 'dev-primary', 'shadow_labeler', '1.0.0', ?, ?, 'committed')",
                        (now_ms + 50, now_ms + 9500),
                    )
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute(
                        "INSERT INTO fact_shadow_label_event (shadow_eval_sk, label_seq, confirmed_true_positive, confirmed_false_positive, missed_signal_flagged, recorded_at_utc_ms, ingest_batch_id) VALUES (?, 2, 0, 1, 0, ?, 'b-future')",
                        (sh0_sk, now_ms + 100),
                    )
                conn.execute(
                    "INSERT INTO fact_shadow_label_event (shadow_eval_sk, label_seq, confirmed_true_positive, confirmed_false_positive, missed_signal_flagged, recorded_at_utc_ms, ingest_batch_id) VALUES (?, 2, 0, 1, 0, ?, 'b-future')",
                    (sh0_sk, now_ms + 9000),
                )
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute("UPDATE fact_shadow_evaluation SET would_block = 0 WHERE shadow_eval_sk = ?", (sh0_sk,))
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute("UPDATE dim_shadow_trial SET started_at_utc_ms = ? WHERE trial_id = 'trial-1'", (now_ms,))

                # Verify future outcome event at T2 does NOT pollute T1 replay in v_ads_rsi_meta_health!
                conn.execute(
                    "INSERT INTO fact_outcome_event (event_id, outcome_id, event_seq, actor, from_evaluation_state, to_evaluation_state, from_deployment_state, to_deployment_state, evidence_bundle_id, occurred_at_utc_ms, ingested_at_utc_ms, ingest_batch_id) VALUES ('evt-future-deploy', 'out-cand-b', 1, 'rsi_delivery', NULL, 'awaiting_exposure', NULL, 'deployed', 'bundle-pub-ok', ?, ?, 'b-1')",
                    (now_ms + 9000, now_ms + 9000),
                )

                conn.execute("PRAGMA defer_foreign_keys = ON;")
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute("UPDATE fact_session SET privacy_tier='work', scope_id='work_primary' WHERE session_sk=?", (sess_sk,))
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute("UPDATE fact_shadow_evaluation SET rowid = 77777 WHERE shadow_eval_natural_id='sh-0'")
                conn.execute("PRAGMA defer_foreign_keys = OFF;")

                # Verify Meta-RSI Health: 3 total candidates (cand-m1, cand-m2, cand-disc-only); cand-m1 approved at T1 + promoted at T2 -> accepted=1, promoted=0!
                mh = conn.execute("SELECT * FROM v_ads_rsi_meta_health WHERE privacy_tier='public'").fetchone()
                self.assertEqual(mh["total_candidates"], 3)
                self.assertEqual(mh["accepted_candidates"], 1)
                self.assertEqual(mh["promoted_candidates"], 0)
                self.assertAlmostEqual(mh["candidate_acceptance_rate"], 0.5)
                self.assertEqual(mh["ever_deployed_outcomes"], 0)
                self.assertEqual(mh["jev_judgements"], 3)
                self.assertEqual(mh["grey_zone_judgements"], 3)
                self.assertLessEqual(mh["grey_zone_escalation_rate"], 1.0)
                self.assertEqual(mh["owner_reviewed_judgements"], 1)
                self.assertAlmostEqual(mh["owner_judge_agreement_rate"], 1.0)

                # Verify Grey-Zone Queue: contains 1 RSI unreviewed (confirmed jev-j-2 dequeued, future excluded) + 1 external Falcon
                gz = {r["record_origin"]: dict(r) for r in conn.execute("SELECT * FROM v_ads_jev_grey_zone_queue WHERE privacy_tier='public'").fetchall()}
                self.assertEqual(set(gz.keys()), {"rsi_scorer_judgement", "external_falcon_jev"})
                self.assertEqual(gz["rsi_scorer_judgement"]["recurrence_count"], 1)
                self.assertEqual(gz["rsi_scorer_judgement"]["latest_jev_request_id"], "jev-req-1")
                self.assertEqual(gz["external_falcon_jev"]["recurrence_count"], 1)
                self.assertIsNone(gz["external_falcon_jev"]["latest_evidence_bundle_id"])

                # Negative (P1 #5): confirmed with owner_agreed=NULL MUST fail IS 1 CHECK!
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute(
                        "INSERT INTO fact_scorer_judgement (scorer_slug, judgement_natural_id, skill_slug, privacy_tier, scope_id, session_sk, device_id, judge_model_harness_sk, judge_tier, verdict, label, score, passed, evidence_complete, evidence_bundle_id, jev_request_id, jev_fingerprint_sha256, jev_confidence, jev_margin, jev_band, owner_review_status, owner_agreed, owner_reviewed_at_utc_ms, latency_ms, cost_usd, token_count, occurred_at_utc_ms, ingested_at_utc_ms, event_date_cst, ingest_batch_id) VALUES ('taste-router', 'jev-bad-null-agree', 'code-review', 'public', 'global_public', ?, 'dev-primary', 1, 'L15_jev', 'scored', 'universal_taste', 0.52, 0, 1, 'bundle-pub-sess', 'jev-req-null', ?, 0.52, 0.04, 'grey_zone', 'confirmed', NULL, ?, 450, 0.001, 200, ?, ?, '2026-12-11', 'b-1')",
                        (sess_sk, fp, now_ms - 50, now_ms - 200, now_ms - 200),
                    )
                # Negative (P1 #6): cross-tier fact_skill_exposure INSERT under defer_foreign_keys=ON MUST fail immediately!
                conn.execute(
                    "INSERT INTO fact_session (device_id, agent_host, external_session_id, privacy_tier, scope_id, model_harness_sk, started_at_utc_ms, ended_at_utc_ms, ingested_at_utc_ms, updated_at_utc_ms, event_date_cst, source_generation_id, byte_offset_start, byte_offset_end, excerpt_sha256, ingest_batch_id) VALUES ('dev-primary', 'pi', 'sess-sh-work', 'work', 'work_primary', 1, ?, ?, ?, ?, '2026-12-11', ?, 0, 100, ?, 'b-1')",
                    (now_ms - 1000, now_ms, now_ms, now_ms, sh_gen_id, "d" * 64),
                )
                work_sess_sk = conn.execute("SELECT session_sk FROM fact_session WHERE external_session_id='sess-sh-work'").fetchone()[0]
                conn.execute("PRAGMA defer_foreign_keys = ON;")
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute(
                        "INSERT INTO fact_skill_exposure (session_sk, device_id, agent_host, exposure_natural_id, skill_slug, privacy_tier, scope_id, skill_version_sk, version_resolution_status, model_harness_sk, exposure_kind, occurred_at_utc_ms, ingested_at_utc_ms, event_date_cst, source_generation_id, byte_offset_start, byte_offset_end, excerpt_sha256, ingest_batch_id) VALUES (?, 'dev-primary', 'pi', 'exp-cross-defer', 'code-review', 'public', 'global_public', NULL, 'unknown_historical', 1, 'skill_md', ?, ?, '2026-12-11', ?, 0, 50, ?, 'b-1')",
                        (work_sess_sk, now_ms, now_ms, sh_gen_id, "e" * 64),
                    )
                conn.execute("PRAGMA defer_foreign_keys = OFF;")

                # Verify Shadow Readiness: future FP relabel ignored at as_of=now_ms -> promote_ready!
                sr = conn.execute("SELECT * FROM v_ads_shadow_rule_readiness WHERE rule_id='rule-shadow-1' AND trial_id='trial-1'").fetchone()
                self.assertEqual((sr["shadow_status"], sr["tp_count"], sr["fp_count"]), ("promote_ready", 7, 0))

                # Isolate max_shadow_days expiry on a ZERO-observation 10-day-old trial: changing ONLY max_shadow_days flips keep_shadow -> demote_candidate!
                conn.execute(
                    "INSERT INTO dim_shadow_trial (trial_id, rule_id, rule_version_sha256, privacy_tier, scope_id, started_at_utc_ms, ingest_batch_id) VALUES ('trial-empty-10d', 'rule-shadow-1', ?, 'public', 'global_public', ?, 'b-1')",
                    (rv_sha, now_ms - 9 * 86400000),
                )
                sr_10_keep = conn.execute("SELECT shadow_status, elapsed_calendar_days FROM v_ads_shadow_rule_readiness WHERE trial_id='trial-empty-10d'").fetchone()
                self.assertEqual((sr_10_keep["shadow_status"], sr_10_keep["elapsed_calendar_days"]), ("keep_shadow", 10))
                conn.execute("UPDATE ods_tuning_config SET max_shadow_days = 10 WHERE config_row_id = 1")
                sr_10_exp = conn.execute("SELECT shadow_status FROM v_ads_shadow_rule_readiness WHERE trial_id='trial-empty-10d'").fetchone()
                self.assertEqual(sr_10_exp["shadow_status"], "demote_candidate")

                # Verify late day-11 sample AFTER max_shadow_days=10 cannot rescue a trial that had ONLY 6 distinct days inside [day 1..10]!
                # (6 days inside + 1 day outside = 7 distinct days total -> removing upper bound would falsely return promote_ready!)
                conn.execute(
                    "INSERT INTO ods_ingest_batch (batch_id, device_id, collector_name, collector_version, started_at_utc_ms, finished_at_utc_ms, status) VALUES ('b-late', 'dev-primary', 'shadow_labeler', '1.0.0', ?, ?, 'committed')",
                    (now_ms - 500, now_ms - 100),
                )
                conn.execute(
                    "INSERT INTO dim_shadow_trial (trial_id, rule_id, rule_version_sha256, privacy_tier, scope_id, started_at_utc_ms, ingest_batch_id) VALUES ('trial-late-rescue', 'rule-shadow-1', ?, 'public', 'global_public', ?, 'b-1')",
                    (rv_sha, now_ms - 10 * 86400000 - 1000),  # started 10 days ago -> day 1..10 is [as_of-10d .. as_of-1d]; as_of is day 11 (outside!)
                )
                # 6 distinct days inside window (offsets 10, 9, 8, 7, 6, 5 days ago) + 1 day outside window (offset 0 = day 11)
                for l_idx, day_offset in enumerate((10, 9, 8, 7, 6, 5, 0)):
                    dstr = (as_of - timedelta(days=day_offset)).isoformat()
                    ts = now_ms - day_offset * 86400000 - 500
                    conn.execute(
                        "INSERT INTO fact_shadow_evaluation (shadow_eval_natural_id, rule_id, rule_version_sha256, trial_id, privacy_tier, scope_id, session_sk, would_block, occurred_at_utc_ms, event_date_cst, ingest_batch_id) VALUES (?, 'rule-shadow-1', ?, 'trial-late-rescue', 'public', 'global_public', ?, 1, ?, ?, 'b-1')",
                        (f"sh-late-{l_idx}", rv_sha, sess_sk, ts, dstr),
                    )
                    ev_sk = conn.execute("SELECT shadow_eval_sk FROM fact_shadow_evaluation WHERE shadow_eval_natural_id=?", (f"sh-late-{l_idx}",)).fetchone()[0]
                    # Use a fresh clock-monotonic recorded_at_utc_ms (note: b-future already had now_ms+9000, so test late-rescue using clock=now_ms+20000)
                    conn.execute(
                        "INSERT INTO fact_shadow_label_event (shadow_eval_sk, label_seq, confirmed_true_positive, confirmed_false_positive, missed_signal_flagged, recorded_at_utc_ms, ingest_batch_id) VALUES (?, 1, 1, 0, 0, ?, 'b-future')",
                        (ev_sk, now_ms + 9100 + l_idx),
                    )
                conn.execute("UPDATE ods_warehouse_clock SET as_of_utc_ms = ? WHERE clock_id = 1", (now_ms + 20000,))
                sr_late = conn.execute("SELECT shadow_status, shadow_days, tp_count FROM v_ads_shadow_rule_readiness WHERE trial_id='trial-late-rescue'").fetchone()
                # Total lifetime has 7 distinct days & 7 TPs, yet graduation window [day 1..10] had only 6 days -> MUST be demote_candidate!
                self.assertEqual((sr_late["shadow_status"], sr_late["shadow_days"], sr_late["tp_count"]), ("demote_candidate", 7, 7))
                conn.execute("UPDATE ods_warehouse_clock SET as_of_utc_ms = ? WHERE clock_id = 1", (now_ms,))

                # Verify rolling 30-day zero-hit demotion OVERRIDES 7 older historical TPs from 35..41 days ago!
                conn.execute("UPDATE ods_tuning_config SET min_shadow_days = 7, max_shadow_days = 30, min_shadow_samples = 5, demote_zero_hit_days = 30 WHERE config_row_id = 1")
                conn.execute(
                    "INSERT INTO dim_shadow_trial (trial_id, rule_id, rule_version_sha256, privacy_tier, scope_id, started_at_utc_ms, ingest_batch_id) VALUES ('trial-stale', 'rule-shadow-1', ?, 'public', 'global_public', ?, 'b-1')",
                    (rv_sha, now_ms - 41 * 86400000 - 1000),
                )
                for old_idx in range(7):
                    old_d = 35 + old_idx
                    old_ts = now_ms - old_d * 86400000
                    conn.execute(
                        "INSERT INTO fact_shadow_evaluation (shadow_eval_natural_id, rule_id, rule_version_sha256, trial_id, privacy_tier, scope_id, session_sk, would_block, occurred_at_utc_ms, event_date_cst, ingest_batch_id) VALUES (?, 'rule-shadow-1', ?, 'trial-stale', 'public', 'global_public', ?, 1, ?, ?, 'b-1')",
                        (f"sh-old-tp-{old_idx}", rv_sha, sess_sk, old_ts, (as_of - timedelta(days=old_d)).isoformat()),
                    )
                    ev_sk = conn.execute("SELECT shadow_eval_sk FROM fact_shadow_evaluation WHERE shadow_eval_natural_id=?", (f"sh-old-tp-{old_idx}",)).fetchone()[0]
                    conn.execute(
                        "INSERT INTO fact_shadow_label_event (shadow_eval_sk, label_seq, confirmed_true_positive, confirmed_false_positive, missed_signal_flagged, recorded_at_utc_ms, ingest_batch_id) VALUES (?, 1, 1, 0, 0, ?, 'b-future')",
                        (ev_sk, now_ms + 9200 + old_idx),
                    )
                for delta in range(30):
                    dstr = (as_of - timedelta(days=delta)).isoformat()
                    conn.execute(
                        "INSERT INTO fact_shadow_evaluation (shadow_eval_natural_id, rule_id, rule_version_sha256, trial_id, privacy_tier, scope_id, session_sk, would_block, occurred_at_utc_ms, event_date_cst, ingest_batch_id) VALUES (?, 'rule-shadow-1', ?, 'trial-stale', 'public', 'global_public', ?, 0, ?, ?, 'b-1')",
                        (f"sh-zero-{delta}", rv_sha, sess_sk, now_ms - delta * 86400000 - 1000, dstr),
                    )
                conn.execute("UPDATE ods_warehouse_clock SET as_of_utc_ms = ? WHERE clock_id = 1", (now_ms + 20000,))
                sr_stale = conn.execute("SELECT shadow_status, tp_count, rolling_tp_count, rolling_observed_days FROM v_ads_shadow_rule_readiness WHERE rule_id='rule-shadow-1' AND trial_id='trial-stale'").fetchone()
                self.assertEqual((sr_stale["shadow_status"], sr_stale["tp_count"], sr_stale["rolling_tp_count"], sr_stale["rolling_observed_days"]), ("demote_candidate", 7, 0, 30))

                # Fail-closed when ods_tuning_config row is absent -> 0 rows promoted
                conn.execute("DELETE FROM ods_tuning_config WHERE config_row_id = 1")
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM v_ads_shadow_rule_readiness").fetchone()[0], 0)
            finally:
                conn.close()


if __name__ == "__main__":
    unittest.main()
