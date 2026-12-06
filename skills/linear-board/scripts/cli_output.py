from __future__ import annotations

import json
from typing import Any, Iterable


def _preview_val(val: Any, item_limit: int = 3, str_limit: int = 160) -> Any:
    if isinstance(val, str):
        return val if len(val) <= str_limit else val[: max(1, str_limit - 1)] + "…"
    if isinstance(val, list):
        return [_preview_val(item, max(1, item_limit - 1), str_limit) for item in val[:item_limit]]
    if isinstance(val, dict):
        return {str(k): _preview_val(v, max(1, item_limit - 1), str_limit) for k, v in list(val.items())[:8]}
    return val


def bounded_json(payload: dict[str, Any], *, max_bytes: int = 15_500, full: bool = False, keep: Iterable[str] = ()) -> str:
    if full:
        return json.dumps(payload, ensure_ascii=False)
    budget = max(1_024, int(max_bytes))
    compact = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    if len(compact.encode("utf-8")) <= budget:
        return compact
    keep_keys = tuple(dict.fromkeys(("ok", "schema", "mode", "date", *keep)))
    for item_limit, str_limit in ((5, 200), (3, 140), (2, 96), (1, 64)):
        candidate: dict[str, Any] = {
            "ok": bool(payload.get("ok", False)),
            "_truncated": True,
            "_hint": "Output exceeded budget; pass --full for complete payload or --limit N to narrow rows.",
        }
        for key in keep_keys:
            if key in payload:
                val = payload[key]
                candidate[key] = val if (key in keep and isinstance(val, str)) else _preview_val(val, item_limit=item_limit, str_limit=str_limit)
        for key, val in payload.items():
            if key in candidate:
                continue
            if isinstance(val, (bool, int, float)) or val is None:
                candidate[key] = val
            elif isinstance(val, list):
                candidate[f"{key}_total"] = len(val)
                candidate[key] = _preview_val(val, item_limit=item_limit, str_limit=str_limit)
            elif isinstance(val, dict):
                candidate[key] = _preview_val(val, item_limit=item_limit, str_limit=str_limit)
            elif isinstance(val, str):
                candidate[key] = _preview_val(val, item_limit=item_limit, str_limit=str_limit)
        encoded = json.dumps(candidate, ensure_ascii=False, separators=(",", ":"))
        if len(encoded.encode("utf-8")) <= budget:
            return encoded
    fallback: dict[str, Any] = {
        "ok": bool(payload.get("ok", False)),
        "_truncated": True,
        "_hint": "Output exceeded budget; pass --full for complete payload.",
    }
    for key in keep:
        if key in payload:
            fallback[key] = _preview_val(payload.get(key), item_limit=1, str_limit=80)
    return json.dumps(fallback, ensure_ascii=False, separators=(",", ":"))
