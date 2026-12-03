from __future__ import annotations

import json
from typing import Any, Iterable


def bounded_json(payload: dict[str, Any], *, max_bytes: int = 15_500, full: bool = False, keep: Iterable[str] = ()) -> str:
    if full:
        return json.dumps(payload, ensure_ascii=False)
    compact = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    if len(compact.encode("utf-8")) <= max(1_024, int(max_bytes)):
        return compact
    fallback = {"ok": bool(payload.get("ok", False)), "_truncated": True}
    for key in keep:
        if key in payload:
            fallback[key] = payload.get(key)
    return json.dumps(fallback, ensure_ascii=False, separators=(",", ":"))
