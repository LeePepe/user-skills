"""Fail-closed visual screenshot auditing for the my-designer gate."""
from __future__ import annotations

import base64
import binascii
import json
import os
import struct
import sys
import urllib.error
import urllib.request
import zlib
from pathlib import Path
from typing import Any, Iterable, Mapping

from design_evidence import _decode_png


VISION_AUDIT_SCHEMA = "my-designer/vision-audit-v1"
ZERO_SCORE_VETO_SIGNATURES = (
    "blank_screen",
    "target_screen_not_opened",
    "system_permission_alert_occlusion",
    "safe_area_text_clipping",
)
_VETO_SIGNATURE_ALIASES = {
    "blank_viewport_center_collapse": "blank_screen",
    "wrong_target_screen": "target_screen_not_opened",
    "target_screen_not_reached": "target_screen_not_opened",
    "system_permission_occlusion": "system_permission_alert_occlusion",
    "permission_alert_occlusion": "system_permission_alert_occlusion",
    "safe_area_edge_clipping": "safe_area_text_clipping",
}
_ALLOWED_PLATFORMS = {"desktop", "mobile", "web"}
_ALLOWED_PROVIDERS = {"auto", "openai", "magpie"}
_ALLOWED_SEVERITIES = {"P0", "P1", "P2"}
_ALLOWED_CATEGORIES = {"alignment", "overlap", "clipping", "proportion", "ghosting", *ZERO_SCORE_VETO_SIGNATURES}
_ALLOWED_RESPONSE_KEYS = {"pass", "defects", "score", "zero_score_vetoes", "failure_signatures"}
_MAGPIE_ENDPOINT = "http://127.0.0.1:3425/v1/chat/completions"


def _error_result(image: str, *errors: str) -> dict[str, Any]:
    return {"image": image, "valid": False, "pass": False, "score": 0, "defects": [], "errors": list(errors)}


def _non_empty(value: Any) -> bool:
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (list, dict, tuple, set)):
        return bool(value)
    return value is not None


def _normalize_veto_token(raw: Any) -> str | None:
    if not isinstance(raw, str):
        return None
    token = raw.strip().lower()
    token = _VETO_SIGNATURE_ALIASES.get(token, token)
    return token if token in ZERO_SCORE_VETO_SIGNATURES else None


def aggregate_worst_of_platforms(platform_scores: dict[str, int | float]) -> dict[str, Any]:
    """Compute Worst-of-Platforms score (`overall_score = min(platform_scores)`), never arithmetic mean."""
    if not platform_scores:
        raise ValueError("platform_scores must be non-empty")
    normalized = {str(k): int(round(float(v))) for k, v in platform_scores.items()}
    worst_platform = min(normalized, key=lambda key: normalized[key])
    overall_score = normalized[worst_platform]
    return {
        "aggregation": "worst_of_platforms",
        "overall_score": overall_score,
        "worst_platform": worst_platform,
        "platform_scores": normalized,
        "pass": overall_score > 0 and all(score >= 70 for score in normalized.values()),
    }


def validate_vision_response(payload: Any) -> tuple[bool, list[str], dict[str, Any] | None]:
    """Validate one provider response without allowing malformed data or zero-score vetoes to pass."""
    errors: list[str] = []
    if not isinstance(payload, dict):
        return False, ["response must be a JSON object"], None
    keys = set(payload)
    if not {"pass", "defects"}.issubset(keys) or not keys.issubset(_ALLOWED_RESPONSE_KEYS):
        errors.append("response must contain exactly pass and defects (plus optional score and zero_score_vetoes)")
    if type(payload.get("pass")) is not bool:
        errors.append("response.pass must be a strict boolean")
    if type(payload.get("defects")) is not list:
        errors.append("response.defects must be a strict list")
    raw_score = payload.get("score")
    if raw_score is not None and (isinstance(raw_score, bool) or not isinstance(raw_score, (int, float)) or not (0 <= float(raw_score) <= 100)):
        errors.append("response.score must be a number in [0, 100]")
    vetoes: list[str] = []
    for veto_key in ("zero_score_vetoes", "failure_signatures"):
        if veto_key in payload:
            raw_list = payload.get(veto_key)
            if type(raw_list) is not list:
                errors.append(f"response.{veto_key} must be a strict list")
            else:
                for idx, item in enumerate(raw_list, 1):
                    canon = _normalize_veto_token(item)
                    if canon is None:
                        errors.append(f"response.{veto_key}[{idx}] must be one of {', '.join(ZERO_SCORE_VETO_SIGNATURES)}")
                    elif canon not in vetoes:
                        vetoes.append(canon)
    if errors:
        return False, errors, None

    defects: list[dict[str, Any]] = []
    for index, defect in enumerate(payload["defects"], 1):
        if not isinstance(defect, dict):
            errors.append(f"defects[{index}] must be an object")
            continue
        severity = defect.get("severity")
        raw_cat = defect.get("category")
        canon_veto = _normalize_veto_token(raw_cat) or _normalize_veto_token(defect.get("signature"))
        category = canon_veto or raw_cat
        description = defect.get("description")
        evidence = defect.get("evidence")
        if severity not in _ALLOWED_SEVERITIES:
            errors.append(f"defects[{index}].severity must be one of P0, P1, P2")
        if category not in _ALLOWED_CATEGORIES:
            errors.append(
                f"defects[{index}].category must be one of alignment, overlap, clipping, proportion, ghosting, "
                + ", ".join(ZERO_SCORE_VETO_SIGNATURES)
            )
        if not isinstance(description, str) or not description.strip():
            errors.append(f"defects[{index}].description must be non-empty")
        if not _non_empty(evidence):
            errors.append(f"defects[{index}].evidence must be present and non-empty")
        item = dict(defect)
        if canon_veto:
            item["category"] = canon_veto
            item["severity"] = "P0"
            if canon_veto not in vetoes:
                vetoes.append(canon_veto)
        defects.append(item)

    if errors:
        return False, errors, None
    for sig in vetoes:
        if not any(d.get("category") == sig for d in defects):
            defects.append({
                "severity": "P0",
                "category": sig,
                "description": f"Zero-score veto signature triggered: {sig}",
                "evidence": f"zero_score_vetoes:{sig}",
            })
    has_blocking = any(d.get("severity") in {"P0", "P1"} for d in defects)
    effective_pass = bool(payload["pass"]) and not vetoes and not has_blocking
    if vetoes:
        score = 0
    elif raw_score is not None:
        score = 0 if (payload["pass"] is False and float(raw_score) == 0) else int(round(float(raw_score)))
    else:
        score = 100 if effective_pass else (0 if any(d.get("severity") == "P0" for d in defects) else 40)
    normalized: dict[str, Any] = {"pass": effective_pass, "defects": defects}
    if raw_score is not None or vetoes:
        normalized["score"] = score
    if vetoes:
        normalized["zero_score_vetoes"] = vetoes
    return True, [], normalized


def discover_pngs(directories: Iterable[str] = (), images: Iterable[str] = ()) -> tuple[list[Path], list[str]]:
    """Return deterministic PNG inputs and fail-closed input errors."""
    found: list[Path] = []
    errors: list[str] = []
    seen: set[Path] = set()
    for raw in directories:
        path = Path(raw).expanduser()
        if not path.is_dir():
            errors.append(f"directory not found: {path}")
            continue
        for candidate in sorted(path.rglob("*")):
            if candidate.is_file() and candidate.suffix.lower() == ".png":
                identity = candidate.absolute()
                if identity not in seen:
                    seen.add(identity)
                    found.append(candidate)
    for raw in images:
        path = Path(raw).expanduser()
        if path.suffix.lower() != ".png":
            errors.append(f"image is not a PNG: {path}")
        elif not path.is_file():
            errors.append(f"image not found: {path}")
        else:
            identity = path.absolute()
            if identity not in seen:
                seen.add(identity)
                found.append(path)
    return sorted(found, key=lambda item: str(item)), errors


def _is_png(path: Path, platform: str) -> tuple[bool, str | None]:
    """Validate the PNG stream, dimensions, and evidence boundary before sending it."""
    try:
        trusted_system_aliases = {Path("/var"), Path("/tmp")}
        if path.is_symlink() or any(parent.is_symlink() and parent not in trusted_system_aliases for parent in path.absolute().parents):
            return False, "symlinked PNG evidence is not allowed"
        data = path.read_bytes()
    except OSError as error:
        return False, f"cannot read PNG: {error}"
    signature = b"\x89PNG\r\n\x1a\n"
    if len(data) < 33 or data[:8] != signature:
        return False, "file is not a valid PNG"
    offset = 8
    ihdr: tuple[int, int, int, int, int, int, int] | None = None
    compressed = bytearray()
    saw_iend = False
    try:
        while offset + 12 <= len(data):
            length = struct.unpack_from(">I", data, offset)[0]
            chunk_type = data[offset + 4:offset + 8]
            chunk_start = offset + 8
            chunk_end = chunk_start + length
            if chunk_end + 4 > len(data):
                return False, "truncated PNG chunk"
            chunk = data[chunk_start:chunk_end]
            expected_crc = struct.unpack_from(">I", data, chunk_end)[0]
            if binascii.crc32(chunk_type + chunk) & 0xFFFFFFFF != expected_crc:
                return False, "PNG chunk checksum mismatch"
            if chunk_type == b"IHDR":
                if ihdr is not None or len(chunk) != 13:
                    return False, "invalid PNG IHDR"
                ihdr = struct.unpack(">IIBBBBB", chunk)
            elif chunk_type == b"IDAT":
                compressed.extend(chunk)
            elif chunk_type == b"IEND":
                saw_iend = True
                break
            offset = chunk_end + 4
    except (struct.error, ValueError):
        return False, "invalid PNG structure"
    if ihdr is None or not saw_iend or not compressed:
        return False, "incomplete PNG stream"
    width, height, bit_depth, color_type, compression, filtering, interlace = ihdr
    if width < 1 or height < 1 or bit_depth not in (8, 16) or color_type not in (0, 2, 4, 6) or (compression, filtering, interlace) != (0, 0, 0):
        return False, "unsupported PNG format"
    try:
        _decode_png(data)
    except (ValueError, OSError, struct.error, zlib.error) as error:
        return False, f"invalid PNG image data: {error}"
    bounds = {"mobile": (390, 844), "desktop": (1280, 800)}
    if platform in bounds:
        minimum_width, minimum_height = bounds[platform]
        if width < minimum_width or height < minimum_height:
            return False, f"screenshot is below {platform} viewport {minimum_width}x{minimum_height}"
    elif width < 390 or height < 844:
        return False, "screenshot is below supported viewport minimum"
    return True, None


def _prompt(platform: str) -> str:
    return (
        "Audit this UI screenshot for pixel-visible defects and the 4 Zero-Score Veto Signatures "
        "(blank_screen, target_screen_not_opened, system_permission_alert_occlusion, safe_area_text_clipping -> "
        "immediate score 0 and pass=false). Return JSON only with pass (boolean), defects (array), and optional "
        "score (0..100) + zero_score_vetoes (array). Each defect must contain severity (P0/P1/P2), category "
        "(alignment/overlap/clipping/proportion/ghosting or one of the 4 veto signatures), a non-empty description, "
        f"and concrete evidence. Platform: {platform}. P0/P1 are blocking; P2 is a warning."
    )


def _openai_endpoint() -> str | None:
    for name in ("VISION_AUDIT_ENDPOINT", "FOUNDRY_ENDPOINT"):
        endpoint = os.environ.get(name)
        if endpoint and endpoint.startswith("https://"):
            return endpoint
    return None


def _provider_config(provider: str) -> tuple[str, str, str | None, str | None]:
    provider = provider.lower()
    if provider not in _ALLOWED_PROVIDERS:
        raise ValueError(f"unsupported provider: {provider}")
    endpoint = _openai_endpoint()
    key = os.environ.get("VISION_AUDIT_API_KEY") or os.environ.get("FOUNDRY_API_KEY")
    if provider == "auto":
        if endpoint and key:
            return "openai", endpoint, key, os.environ.get("VISION_AUDIT_MODEL") or os.environ.get("FOUNDRY_MODEL")
        return "magpie", _MAGPIE_ENDPOINT, None, "magpie/group/reviewing"
    if provider == "openai":
        if not endpoint:
            raise ValueError("openai provider requires an HTTPS VISION_AUDIT_ENDPOINT or FOUNDRY_ENDPOINT")
        if not key:
            raise ValueError("openai provider requires VISION_AUDIT_API_KEY or FOUNDRY_API_KEY")
        return "openai", endpoint, key, os.environ.get("VISION_AUDIT_MODEL") or os.environ.get("FOUNDRY_MODEL")
    return "magpie", _MAGPIE_ENDPOINT, None, "magpie/group/reviewing"


def _content_from_chat_response(response: Any) -> Any:
    if isinstance(response, dict) and "pass" in response and "defects" in response:
        return response
    try:
        content = response["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        raise ValueError("provider response missing choices[0].message.content")
    if isinstance(content, list):
        content = "".join(str(item.get("text", "")) for item in content if isinstance(item, dict))
    if not isinstance(content, str):
        raise ValueError("provider message content must be JSON text")
    try:
        return json.loads(content)
    except json.JSONDecodeError as error:
        raise ValueError(f"provider message content is not valid JSON: {error.msg}") from error


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, response, code, msg, headers, new_url):
        return None


def _request_provider(path: Path, platform: str, provider: str) -> Any:
    kind, endpoint, key, model = _provider_config(provider)
    try:
        encoded = base64.b64encode(path.read_bytes()).decode("ascii")
    except OSError as error:
        raise ValueError(f"cannot read image: {error.strerror or error.__class__.__name__}") from error
    body = {
        "model": model or "gpt-4o",
        "messages": [
            {"role": "system", "content": "You are a strict visual QA auditor. Output JSON only."},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": _prompt(platform)},
                    {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{encoded}"}},
                ],
            },
        ],
        "temperature": 0,
        "response_format": {"type": "json_object"},
    }
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    request = urllib.request.Request(
        endpoint,
        data=json.dumps(body).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
    try:
        with opener.open(request, timeout=30) as response:
            raw = response.read()
        decoded = json.loads(raw.decode("utf-8"))
        return _content_from_chat_response(decoded)
    except urllib.error.HTTPError as error:
        raise ValueError(f"{kind} provider HTTP {error.code}") from error
    except urllib.error.URLError as error:
        raise ValueError(f"{kind} provider unavailable") from error
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError(f"{kind} provider returned invalid JSON") from error


def _load_mock(path: str) -> Any:
    try:
        return json.loads(Path(path).expanduser().read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError(f"mock response is not valid JSON: {error}") from error


def _mock_for_image(mock: Any, index: int, count: int, platform: str | None = None) -> Any:
    if isinstance(mock, dict) and platform and platform in mock and isinstance(mock[platform], (dict, list)):
        mock = mock[platform]
    if isinstance(mock, list):
        if len(mock) != count:
            return {"_error": f"mock response list length {len(mock)} does not match image count {count}"}
        return mock[index]
    return mock


def _write_receipt(path: str | None, payload: dict[str, Any]) -> None:
    if not path:
        return
    target = Path(path).expanduser()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _json_size(payload: dict[str, Any]) -> int:
    return len(json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8"))


def _is_blocking_result(result: Any) -> bool:
    if not isinstance(result, dict):
        return True
    if result.get("valid") is not True or result.get("pass") is False:
        return True
    return any(
        isinstance(defect, dict) and defect.get("severity") in {"P0", "P1"}
        for defect in result.get("defects", [])
    )


def _bounded_stdout_receipt(receipt: dict[str, Any], max_bytes: int = 16000) -> dict[str, Any]:
    """Keep the default terminal receipt bounded without changing the saved report."""
    if _json_size(receipt) <= max_bytes:
        return receipt
    results = receipt.get("results")
    if not isinstance(results, list):
        return receipt
    total = len(results)
    bounded = dict(receipt)
    bounded["truncated"] = True
    bounded["total_results_count"] = total
    bounded["omitted_results_count"] = total
    selected: list[int] = []

    def fits(indices: list[int]) -> bool:
        candidate = dict(bounded)
        candidate["results"] = [results[index] for index in sorted(indices)]
        candidate["omitted_results_count"] = total - len(indices)
        return _json_size(candidate) <= max_bytes

    # Blocking evidence is more useful than a long list of passing screenshots.
    for index in [i for i, item in enumerate(results) if _is_blocking_result(item)]:
        if fits(selected + [index]):
            selected.append(index)
    for index in [i for i in range(total) if i not in selected]:
        if fits(selected + [index]):
            selected.append(index)
    bounded["results"] = [results[index] for index in sorted(selected)]
    bounded["omitted_results_count"] = total - len(selected)
    return bounded


def _result_score(result: Mapping[str, Any]) -> int:
    if result.get("valid") is not True or result.get("zero_score_vetoes"):
        return 0
    if isinstance(result.get("score"), (int, float)) and not isinstance(result.get("score"), bool):
        return int(round(float(result["score"])))
    if result.get("pass") is False or any(
        isinstance(d, dict) and d.get("severity") == "P0" for d in result.get("defects", [])
    ):
        return 0
    if any(isinstance(d, dict) and d.get("severity") == "P1" for d in result.get("defects", [])):
        return 40
    return 100


def run_vision_audit(
    *,
    directories: Iterable[str] = (),
    images: Iterable[str] = (),
    platform: str = "mobile",
    platforms: Iterable[str] = (),
    platform_dirs: Iterable[str] = (),
    provider: str = "auto",
    mock_response: str | None = None,
) -> dict[str, Any]:
    """Audit PNGs and return the stable receipt consumed by downstream gates."""
    norm_plat = lambda p: {"ios": "mobile", "macos": "desktop", "ipados": "mobile"}.get(p.strip().lower(), p.strip().lower())
    explicit_pairs: list[tuple[str, str]] = []
    for raw_pair in platform_dirs:
        if "=" not in str(raw_pair):
            raise ValueError(f"invalid --platform-dir '{raw_pair}': expected <platform>=<dir>")
        p_raw, d_raw = str(raw_pair).split("=", 1)
        explicit_pairs.append((norm_plat(p_raw), d_raw.strip()))
    requested_platforms = [norm_plat(p) for chunk in platforms for p in str(chunk).split(",") if p.strip()]
    if explicit_pairs or len(requested_platforms) > 1:
        dir_map: dict[str, list[str]] = {}
        for p_key, d_val in explicit_pairs:
            if p_key not in _ALLOWED_PLATFORMS:
                raise ValueError(f"unsupported platform: {p_key}")
            dir_map.setdefault(p_key, []).append(d_val)
        for p_key in requested_platforms:
            if p_key not in _ALLOWED_PLATFORMS:
                raise ValueError(f"unsupported platform: {p_key}")
            if p_key not in dir_map:
                matched_dirs: list[str] = []
                for base in directories:
                    sub = Path(base).expanduser() / p_key
                    if sub.is_dir():
                        matched_dirs.append(str(sub))
                dir_map[p_key] = matched_dirs or list(directories)
        platform_receipts: dict[str, dict[str, Any]] = {}
        platform_scores: dict[str, int] = {}
        all_results: list[dict[str, Any]] = []
        all_errors: list[str] = []
        total_checked = 0
        total_blocking = 0
        for p_key, p_dirs in dir_map.items():
            sub_rec = run_vision_audit(
                directories=p_dirs,
                images=images if not p_dirs else (),
                platform=p_key,
                provider=provider,
                mock_response=mock_response,
            )
            platform_receipts[p_key] = sub_rec
            platform_scores[p_key] = int(sub_rec.get("overall_score", 0 if not sub_rec["pass"] else 100))
            total_checked += int(sub_rec.get("checked_count", 0))
            total_blocking += int(sub_rec.get("blocking_defect_count", 0))
            all_results.extend(sub_rec.get("results", []))
            all_errors.extend(sub_rec.get("errors", []))
        worst = aggregate_worst_of_platforms(platform_scores)
        passed = bool(total_checked) and not all_errors and all(r["pass"] is True for r in platform_receipts.values()) and worst["overall_score"] > 0
        multi_receipt: dict[str, Any] = {
            "schema": VISION_AUDIT_SCHEMA,
            "platform": "multi",
            "platforms": list(dir_map.keys()),
            "aggregation": "worst_of_platforms",
            "overall_score": worst["overall_score"],
            "worst_platform": worst["worst_platform"],
            "platform_scores": worst["platform_scores"],
            "checked_count": total_checked,
            "pass": passed,
            "blocking_defect_count": total_blocking,
            "results": all_results,
            "platform_receipts": platform_receipts,
        }
        if all_errors:
            multi_receipt["errors"] = all_errors
        return multi_receipt

    platform = norm_plat(requested_platforms[0] if requested_platforms else platform)
    if platform not in _ALLOWED_PLATFORMS:
        raise ValueError(f"unsupported platform: {platform}")
    paths, input_errors = discover_pngs(directories, images)
    results: list[dict[str, Any]] = []
    try:
        mock = _load_mock(mock_response) if mock_response else None
        if mock_response and isinstance(mock, dict) and "_error" in mock:
            raise ValueError(str(mock["_error"]))
    except ValueError as error:
        input_errors.append(str(error))
        mock = None

    provider_error: str | None = None
    if not mock_response:
        try:
            _provider_config(provider)
        except ValueError as error:
            provider_error = str(error)
            input_errors.append(provider_error)

    for index, path in enumerate(paths):
        valid_png, png_error = _is_png(path, platform)
        if not valid_png:
            results.append(_error_result(str(path), png_error or "file is not a valid PNG"))
            continue
        if input_errors and not mock_response and provider_error:
            results.append(_error_result(str(path), provider_error))
            continue
        try:
            response = _mock_for_image(mock, index, len(paths), platform=platform) if mock_response else _request_provider(path, platform, provider)
            if isinstance(response, dict) and "_error" in response:
                raise ValueError(str(response["_error"]))
            valid, errors, normalized = validate_vision_response(response)
            if not valid:
                results.append(_error_result(str(path), *errors))
            else:
                results.append({"image": str(path), "valid": True, **normalized})
        except (OSError, ValueError) as error:
            results.append(_error_result(str(path), str(error)))

    blocking = sum(
        1 if not result.get("valid") else sum(
            1 for defect in result.get("defects", [])
            if isinstance(defect, dict) and defect.get("severity") in {"P0", "P1"}
        )
        for result in results
    )
    if input_errors:
        blocking = max(1, blocking)
    vetoes_triggered = sorted({
        sig
        for result in results
        for sig in (result.get("zero_score_vetoes") or [])
        if isinstance(sig, str)
    })
    overall_score = 0 if (not paths or input_errors or vetoes_triggered) else min(_result_score(r) for r in results)
    passed = bool(paths) and not input_errors and not vetoes_triggered and overall_score > 0 and all(
        result.get("valid") is True
        and result.get("pass") is True
        and not any(defect.get("severity") in {"P0", "P1"} for defect in result.get("defects", []) if isinstance(defect, dict))
        for result in results
    )
    receipt: dict[str, Any] = {
        "schema": VISION_AUDIT_SCHEMA,
        "platform": platform,
        "checked_count": len(paths),
        "pass": passed,
        "overall_score": overall_score,
        "blocking_defect_count": blocking,
        "results": results,
    }
    if vetoes_triggered:
        receipt["zero_score_vetoes"] = vetoes_triggered
    if input_errors:
        receipt["errors"] = input_errors
    return receipt


def command_vision_audit(args: Any) -> int:
    try:
        receipt = run_vision_audit(
            directories=getattr(args, "directories", None) or (),
            images=getattr(args, "images", None) or (),
            platform=getattr(args, "platform", None) or "mobile",
            platforms=getattr(args, "platforms", None) or (),
            platform_dirs=getattr(args, "platform_dirs", None) or (),
            provider=getattr(args, "provider", None) or "auto",
            mock_response=getattr(args, "mock_response", None),
        )
    except ValueError as error:
        receipt = {
            "schema": VISION_AUDIT_SCHEMA,
            "platform": getattr(args, "platform", None) or "mobile",
            "checked_count": 0,
            "pass": False,
            "blocking_defect_count": 1,
            "results": [],
            "errors": [str(error)],
        }
    try:
        _write_receipt(getattr(args, "out", None), receipt)
    except OSError as error:
        receipt.setdefault("errors", []).append(f"cannot write receipt: {error}")
        receipt["pass"] = False
        receipt["blocking_defect_count"] = max(1, receipt.get("blocking_defect_count", 0))
    full = bool(getattr(args, "full", False) or getattr(args, "verbose", False) or getattr(args, "top_full", False))
    output = receipt if full else _bounded_stdout_receipt(receipt)
    print(json.dumps(output, ensure_ascii=False, indent=2))
    return 0 if receipt["pass"] is True else 1
