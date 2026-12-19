"""Cohesive domain modules for the personal M2 router."""
from __future__ import annotations

from . import _imports as _imports
from . import constants_and_paths as _constants_and_paths
from . import apply_engine as _apply_engine
from . import cleanup_and_eviction as _cleanup_and_eviction
from . import cli as _cli
from . import dispatch_apply as _dispatch_apply
from . import domain_map as _domain_map
from . import herdr_discovery as _herdr_discovery
from . import hub_format as _hub_format
from . import issue_watch as _issue_watch
from . import jev_and_intent as _jev_and_intent
from . import linear_sync as _linear_sync
from . import output_budget as _output_budget
from . import permission_guard as _permission_guard
from . import plan_builder as _plan_builder
from . import quota_protection as _quota_protection
from . import safety_paths as _safety_paths
from . import session_context as _session_context
from . import cindy_bridge as _cindy_bridge
from . import yaml_subset as _yaml_subset
from . import pr_merge_and_sync as _pr_merge_and_sync
from . import surface_config as _surface_config
from . import orca_bridge as _orca_bridge
from . import tier_and_reuse as _tier_and_reuse
from . import watchdog as _watchdog
from . import rollup_state as _rollup_state
from . import m2_store as _m2_store
from . import library_and_pow as _library_and_pow
from . import reactions as _reactions
from . import space_tidy as _space_tidy
from . import v2_commands as _v2_commands

_MODULES = [
    _constants_and_paths, _yaml_subset, _pr_merge_and_sync, _surface_config, _session_context, _quota_protection, _herdr_discovery,
    _domain_map, _jev_and_intent, _cleanup_and_eviction, _cindy_bridge, _orca_bridge, _tier_and_reuse, _plan_builder,
    _apply_engine, _rollup_state, _hub_format, _linear_sync, _output_budget, _dispatch_apply, _safety_paths,
    _permission_guard, _issue_watch, _watchdog,
    _m2_store, _library_and_pow, _reactions, _space_tidy, _v2_commands,
    _cli,
]
_SYMBOLS = {}
for _module in _MODULES:
    for _name, _value in vars(_module).items():
        if not _name.startswith("__"):
            _SYMBOLS[_name] = _value
for _module in _MODULES:
    _module.__dict__.update(_SYMBOLS)
globals().update(_SYMBOLS)
_ORIGINAL_SYMBOLS = dict(_SYMBOLS)
__all__ = [name for name in globals() if not name.startswith("__")]
