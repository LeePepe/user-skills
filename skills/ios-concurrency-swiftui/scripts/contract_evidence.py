"""Fail-closed shape checks for reproducible migration/view acceptance evidence.

These checks validate recorded evidence, not the truth of runtime measurements.
"""
from __future__ import annotations

from typing import Any


def verify_evidence(data: Any, command: str) -> list[str]:
    errors: list[str] = []
    if not isinstance(data, dict):
        return ["evidence must be a JSON object"]

    def text(value: Any, field: str) -> None:
        if not isinstance(value, str) or not value.strip() or value.strip().lower() in {"tbd", "todo", "n/a"}:
            errors.append(field + " must contain concrete evidence")

    def run(value: Any, field: str) -> None:
        if not isinstance(value, dict):
            errors.append(field + " must record command, exit and evidence")
            return
        text(value.get("command"), field + ".command")
        if type(value.get("exit")) is not int or value["exit"] != 0:
            errors.append(field + ".exit must be integer 0")
        text(value.get("evidence"), field + ".evidence")

    text(data.get("sdk_documentation"), "sdk_documentation")
    run(data.get("build"), "build")
    if command == "verify-swift62-migration":
        for phase in ("before", "after"):
            snapshot = data.get(phase)
            if not isinstance(snapshot, dict):
                errors.append(phase + " compile snapshot missing")
                continue
            for field in ("compiler", "sdk", "default_isolation"):
                text(snapshot.get(field), phase + "." + field)
            features = snapshot.get("upcoming_features")
            if not isinstance(features, list) or not all(isinstance(item, str) and item for item in features):
                errors.append(phase + ".upcoming_features must be a string array")
            run(snapshot.get("compile"), phase + ".compile")
        axes = ("ui_actor", "background_delivery", "cancellation", "data_race_diagnostics")
        matrix = data.get("matrix", {})
        for axis in axes:
            run(matrix.get(axis) if isinstance(matrix, dict) else None, "matrix." + axis)
        for field in ("reviewed_fixits", "responsiveness"):
            text(data.get(field), field)
    elif command == "verify-view-contract":
        planes = data.get("planes", {})
        for plane in ("task", "data", "ui"):
            row = planes.get(plane) if isinstance(planes, dict) else None
            if not isinstance(row, dict):
                errors.append("planes." + plane + " missing")
                continue
            for field in ("owner", "cancellation", "recovery"):
                text(row.get(field), "planes." + plane + "." + field)
        for field in ("admission_failure", "identity", "dependencies", "before_profile", "after_profile"):
            text(data.get(field), field)
    return errors
