from __future__ import annotations

from . import buddies_secretary_text as _text
from . import buddies_secretary_scope as _scope
from . import buddies_secretary_jobs as _jobs
from . import buddies_secretary_radar as _radar
from . import buddies_secretary_rendering as _rendering
import sys

for _module in (_text, _scope, _jobs, _radar, _rendering):
    for _name, _value in vars(_module).items():
        if not _name.startswith("__"):
            globals()[_name] = _value

class _RenderingCallable:
    def __init__(self, attr: str):
        self._attr = attr
        self.__name__ = attr
        self.__qualname__ = attr
        self.__module__ = __name__
    def __call__(self, *args, **kwargs):
        facade = sys.modules.get(__name__)
        for key in ("_read_json", "_safe_url", "_summary", "_short", "_plain", "_link"):
            if facade is not None and hasattr(facade, key):
                _rendering.__dict__[key] = getattr(facade, key)
        return getattr(_rendering, self._attr)(*args, **kwargs)

collect_and_render_buddies_secretary = _RenderingCallable("collect_and_render_buddies_secretary")
build_secretary_markdown = _RenderingCallable("build_secretary_markdown")
publish_buddy_brief = _RenderingCallable("publish_buddy_brief")

__all__ = [name for name in globals() if not name.startswith("__")]
