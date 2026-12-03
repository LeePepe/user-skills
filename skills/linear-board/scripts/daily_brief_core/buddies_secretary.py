from __future__ import annotations

from . import buddies_secretary_text as _text
from . import buddies_secretary_scope as _scope
from . import buddies_secretary_jobs as _jobs
from . import buddies_secretary_radar as _radar
from . import buddies_secretary_rendering as _rendering

for _module in (_text, _scope, _jobs, _radar, _rendering):
    for _name, _value in vars(_module).items():
        if not _name.startswith("__"):
            globals()[_name] = _value

def collect_and_render_buddies_secretary(*args, **kwargs):
    return _rendering.collect_and_render_buddies_secretary(*args, **kwargs)

def build_secretary_markdown(*args, **kwargs):
    return _rendering.build_secretary_markdown(*args, **kwargs)

def publish_buddy_brief(*args, **kwargs):
    return _rendering.publish_buddy_brief(*args, **kwargs)

__all__ = [name for name in globals() if not name.startswith("__")]
