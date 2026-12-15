"""The full ``import shipeasy`` surface — every module loaded.

``shipeasy/__init__.py`` resolves its public names from here on first access
(lazily, so ``import shipeasy.flags`` does not drag every module in). Loading
this file imports core and all six modules; ``shipeasy.configure`` here starts
every module unless ``modules=`` says otherwise — the behaviour from before
modules existed.
"""

from __future__ import annotations

# Every module entry registers itself on import.
from . import bug_reports, errors, events, experiments, flags, i18n  # noqa: F401
from ._assignment import Assignment
from ._client import (
    AttributesFn,
    Client,
    Engine,
    bootstrap_script_tag,
    clear_overrides,
    configure,
    configure_for_offline,
    configure_for_testing,
    devtools_script_tag,
    get_global_engine,
    on_change,
    reset_global,
)
from ._detail import (
    CLIENT_NOT_READY,
    DEFAULT,
    FLAG_NOT_FOUND,
    OFF,
    OVERRIDE,
    RULE_MATCH,
    FlagDetail,
)
from ._env import is_production_env
from ._exp_eval import ExperimentResult
from ._hash import murmur3
from ._request_overrides import request_overrides
from ._sticky import InMemoryStickyStore, StickyBucketStore, StickyEntry
from .errors import (
    Violation,
    add_extras,
    clear_extras,
    control_flow_exception,
    see,
    see_violation,
    set_default_client,
)
from .experiments import override_experiment
from .flags import override_config, override_flag
from .i18n import (
    I18nFormat,
    i18n_format,
    i18n_head_tags,
    i18n_inline_data,
    i18n_locale,
    i18n_script_tag,
    t,
)
from .middleware import AnonIdASGIMiddleware, AnonIdMiddleware
