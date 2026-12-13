"""Fail-closed local conformance profile for open-factory-spec documents."""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
from pathlib import Path
import re
from typing import Any, Mapping, Sequence

from rsi_control.spec_models import NormalizedRepoRef, OpenFactoryExecutionProfile
from rsi_control.spec_validator import SpecValidator
from rsi_warehouse.store import SQLiteWALStore


class OpenFactoryProfileError(ValueError):
    """Raised when an Open-Factory document is invalid for local execution."""


_LOWER_SHA40_RE = re.compile(r"^[0-9a-f]{40}$")
_SHORTHAND_RE = re.compile(
    r"^(?P<forge>[^\s/:@]+):(?P<owner>[^\s/:@]+(?:/[^\s/:@]+)*)/"
    r"(?P<repo>[^\s/:@]+)@(?P<ref>[^\s]+)$"
)


@dataclass(frozen=True)
class OpenFactoryLocalProfile:
    """Local allowlist layered on the canonical W1-C execution profile."""

    validator: SpecValidator = field(init=False, repr=False)
    execution_profile: OpenFactoryExecutionProfile = field(
        default_factory=lambda: OpenFactoryExecutionProfile(
            allowed_runners=frozenset({"local", "local-worktree"}),
            allowed_workers=frozenset(),
            allowed_blueprint_stages=frozenset(),
            supported_scope_modes=frozenset({"task"}),
        )
    )

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "validator",
            SpecValidator(profile=self.execution_profile),
        )

    def validate_document(
        self,
        document: Mapping[str, Any],
        schema_name: str,
    ) -> Any:
        result = self.validator.validate_document(
            document,
            schema_name,
            profile=self.execution_profile,
        )
        if not result.ok:
            raise OpenFactoryProfileError("; ".join(result.messages))
        return result

    @property
    def profile(self) -> OpenFactoryExecutionProfile:
        """Compatibility accessor for callers using the W1-C profile name."""
        return self.execution_profile

    def validate_scorer(self, scorer: Mapping[str, Any]) -> Any:
        for field in ("secrets", "mcpServers"):
            if scorer.get(field):
                raise OpenFactoryProfileError(
                    f"Local scorers must not declare non-empty {field}; got closed local execution only"
                )
        canonical = dict(scorer)
        rubric_body = canonical.get("x-rubricBody")
        if rubric_body and canonical.get("prompt") == rubric_body:
            canonical.pop("prompt")
        return self.validate_document(canonical, "scorer.schema.json")

    validate_scorer_spec = validate_scorer

    def validate_benchmark_suite(self, suite: Mapping[str, Any]) -> Any:
        return self.validate_document(suite, "benchmark-suite.schema.json")

    validate_suite_spec = validate_benchmark_suite

    def validate_benchmark_task(self, task: Mapping[str, Any]) -> Any:
        return self.validate_document(task, "benchmark-task.schema.json")

    validate_task_spec = validate_benchmark_task

    def parse_repo_ref(self, entry: str | Mapping[str, Any]) -> NormalizedRepoRef:
        if isinstance(entry, str):
            match = _SHORTHAND_RE.fullmatch(entry)
            if match is None:
                raise OpenFactoryProfileError(f"Malformed startingRepoRef {entry!r}")
            raw = {
                "codeForge": match.group("forge"),
                "owner": match.group("owner"),
                "repo": match.group("repo"),
                "ref": match.group("ref"),
            }
        elif isinstance(entry, Mapping):
            raw = dict(entry)
        else:
            raise OpenFactoryProfileError(
                f"startingRepoRef must be shorthand text or an object, got {type(entry).__name__}"
            )
        required = ("codeForge", "owner", "repo", "ref")
        missing = [key for key in required if key not in raw]
        if missing:
            raise OpenFactoryProfileError(
                f"Structured startingRepoRef missing required fields: {', '.join(missing)}"
            )
        ref = raw["ref"]
        if not isinstance(ref, str) or not _LOWER_SHA40_RE.fullmatch(ref):
            raise OpenFactoryProfileError(
                "startingRepoRef commit must be an exact 40-character lowercase hex SHA; "
                f"got {ref!r}"
            )
        for key in ("codeForge", "owner", "repo"):
            value = raw[key]
            if not isinstance(value, str) or not value.strip():
                raise OpenFactoryProfileError(f"startingRepoRef.{key} must be non-empty text")
        return NormalizedRepoRef(
            code_forge=str(raw["codeForge"]),
            owner=str(raw["owner"]),
            repo=str(raw["repo"]),
            ref=ref,
        )

    def normalize_repo_refs(
        self,
        entries: Sequence[str | Mapping[str, Any]],
    ) -> tuple[NormalizedRepoRef, ...]:
        if not entries:
            raise OpenFactoryProfileError("startingRepoRefs must contain at least one pinned ref")
        return tuple(sorted((self.parse_repo_ref(item) for item in entries), key=lambda r: r.canonical_string))

    @staticmethod
    def repo_refs_fingerprint(refs: Sequence[NormalizedRepoRef]) -> str:
        canonical_lines = sorted(ref.canonical_string for ref in refs)
        return hashlib.sha256("\n".join(canonical_lines).encode("utf-8")).hexdigest()

    def validate_task_and_repo_refs(
        self,
        task: Mapping[str, Any],
    ) -> tuple[tuple[NormalizedRepoRef, ...], str]:
        result = self.validate_benchmark_task(task)
        raw_refs = task.get("startingRepoRefs")
        if not isinstance(raw_refs, list):
            raise OpenFactoryProfileError("startingRepoRefs must be a JSON array")
        refs = self.normalize_repo_refs(raw_refs)
        if result.repo_refs_fingerprint_sha256 is not None and result.repo_refs_fingerprint_sha256 != self.repo_refs_fingerprint(refs):
            raise OpenFactoryProfileError("SpecValidator and local profile produced different repo ref fingerprints")
        return refs, self.repo_refs_fingerprint(refs)


# Backwards-friendly concise name used by callers and architecture prose.
OpenFactoryProfile = OpenFactoryLocalProfile


def compute_repo_refs_fingerprint_sha256(
    entries: Sequence[str | Mapping[str, Any]],
    *,
    profile: OpenFactoryLocalProfile | None = None,
) -> str:
    """Normalize all repo refs and return their canonical deterministic fingerprint."""
    local = profile or OpenFactoryLocalProfile()
    refs = local.normalize_repo_refs(entries)
    return local.repo_refs_fingerprint(refs)


def parse_scorer_markdown(path: str | Path) -> dict[str, Any]:
    """Read a scorer.md JSON frontmatter block without accepting YAML extensions."""
    text = Path(path).read_text(encoding="utf-8")
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        raise OpenFactoryProfileError(f"Scorer markdown lacks frontmatter: {path}")
    try:
        closing = next(index for index in range(1, len(lines)) if lines[index].strip() == "---")
    except StopIteration as exc:
        raise OpenFactoryProfileError(f"Scorer markdown has unterminated frontmatter: {path}") from exc
    try:
        metadata = json.loads("\n".join(lines[1:closing]))
    except json.JSONDecodeError as exc:
        raise OpenFactoryProfileError(f"Invalid JSON scorer frontmatter in {path}: {exc.msg}") from exc
    if not isinstance(metadata, dict):
        raise OpenFactoryProfileError("Scorer frontmatter must be a JSON object")
    body = "\n".join(lines[closing + 1 :]).strip()
    if not body:
        raise OpenFactoryProfileError(f"Scorer markdown has no non-empty rubric body: {path}")
    metadata.setdefault("prompt", body)
    metadata["x-rubricBody"] = body
    return metadata


def load_and_validate_tuning_config(
    path: str | Path,
    store: SQLiteWALStore | None = None,
) -> dict[str, Any]:
    """Validate canonical tuning JSON and optionally sync it through the sole store seam."""
    try:
        document = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise OpenFactoryProfileError(f"Unable to load tuning config {path}: {exc}") from exc
    result = SpecValidator().validate_document(document, "rsi-tuning-config.schema.json")
    if not result.ok:
        raise OpenFactoryProfileError("; ".join(result.messages))
    if store is not None:
        store.sync_tuning_config(document)
    return document
