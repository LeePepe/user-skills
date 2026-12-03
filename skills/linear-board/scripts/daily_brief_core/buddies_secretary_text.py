from __future__ import annotations

from . import buddies_secretary_text_base as _base
from . import buddies_secretary_text_humanize as _human

for _m in (_base, _human):
    for _n, _v in vars(_m).items():
        if not _n.startswith("__"):
            globals()[_n] = _v

__all__ = [name for name in globals() if not name.startswith("__")]
