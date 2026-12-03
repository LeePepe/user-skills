from __future__ import annotations

from . import buddies_secretary_scope_phase1 as _p1
from . import buddies_secretary_scope_phase2 as _p2

for _m in (_p1, _p2):
    for _n, _v in vars(_m).items():
        if not _n.startswith("__"):
            globals()[_n] = _v

__all__ = [name for name in globals() if not name.startswith("__")]
