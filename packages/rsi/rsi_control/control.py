"""Narrow RSI control facade over validation, gates, schedules, and worktrees."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Literal, Mapping, Sequence

from .gate_evaluator import GateDecision, GateEvaluator
from .scheduler_compiler import CompiledSchedulePlan, SchedulerCompiler
from .spec_models import SpecValidationIssue, SpecValidationResult
from .spec_validator import SpecValidator
from .worktree_manager import CleanWorktreeManager, CleanWorktreeReceipt


class RSIControl:
    """Deep-module facade; implementation details remain in canonical components."""

    def __init__(
        self,
        *,
        schemas_dir: str | Path | None = None,
        gates_path_or_doc: str | Path | Mapping[str, Any] | None = None,
        tuning_path_or_doc: str | Path | Mapping[str, Any] | None = None,
        validator: SpecValidator | None = None,
    ) -> None:
        self.validator = validator or SpecValidator(schemas_dir)
        self.gate_evaluator = GateEvaluator(
            gates_path_or_doc,
            tuning_path_or_doc=tuning_path_or_doc,
            validator=self.validator,
        )
        self.scheduler_compiler = SchedulerCompiler(validator=self.validator)

    def validate_spec(
        self,
        spec_path_or_doc: str | Path | Mapping[str, Any] | Sequence[Any],
        schema_name: str,
    ) -> SpecValidationResult:
        if isinstance(spec_path_or_doc, Mapping) or (
            isinstance(spec_path_or_doc, Sequence)
            and not isinstance(spec_path_or_doc, (str, bytes))
        ):
            document: Mapping[str, Any] | Sequence[Any] = spec_path_or_doc
        else:
            try:
                with Path(spec_path_or_doc).open("r", encoding="utf-8") as stream:
                    parsed = json.load(stream)
            except (OSError, json.JSONDecodeError) as exc:
                return SpecValidationResult(
                    ok=False,
                    schema_name=schema_name,
                    issues=(
                        SpecValidationIssue(
                            stage="syntax",
                            code="invalid_spec_document",
                            message=str(exc),
                            path="$",
                        ),
                    ),
                )
            if not (
                isinstance(parsed, Mapping)
                or (isinstance(parsed, Sequence) and not isinstance(parsed, (str, bytes)))
            ):
                return SpecValidationResult(
                    ok=False,
                    schema_name=schema_name,
                    issues=(
                        SpecValidationIssue(
                            stage="syntax",
                            code="invalid_spec_document",
                            message="spec document must be a JSON object or array",
                            path="$",
                        ),
                    ),
                )
            document = parsed
        if (
            schema_name == "rsi-automation.schema.json"
            and isinstance(document, Sequence)
            and not isinstance(document, (str, bytes))
        ):
            return self.validator.validate_automation_set(document)  # type: ignore[arg-type]
        return self.validator.validate_document(document, schema_name)

    def evaluate_gates(
        self,
        candidate: object,
        bundle: object,
        verdicts: object | None = None,
        **kwargs: Any,
    ) -> GateDecision:
        return self.gate_evaluator.evaluate(candidate, bundle, verdicts, **kwargs)

    def compile_schedules(
        self,
        templates: Sequence[Mapping[str, Any]],
        target_host: Literal["primary", "auxiliary", "all"] = "all",
        dry_run: bool = False,
    ) -> CompiledSchedulePlan:
        return self.scheduler_compiler.compile(templates, target_host, dry_run)

    def provision_worktree(
        self,
        repo_root: str | Path,
        target_dir: str | Path,
        ref_sha_40hex: str,
        *,
        worktree_root: str | Path | None = None,
        dry_run: bool = False,
    ) -> CleanWorktreeReceipt:
        return CleanWorktreeManager(worktree_root=worktree_root).provision(
            repo_root,
            ref_sha_40hex,
            target_dir,
            dry_run=dry_run,
        )
