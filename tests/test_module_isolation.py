"""Isolation is tested, not assumed (sdk-design rule 8).

Each case runs in a FRESH interpreter (subprocess): import core + one module
entry, configure with that module, exercise reads of EVERY module (so the
missing-module paths run too), then report ``sys.modules``. The other modules'
code — and the third-party deps only they need — must be absent.
"""

import json
import os
import subprocess
import sys
import textwrap

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# The code that belongs to each module: its entry, its private implementation
# files, and the third-party packages only it imports.
MODULE_CODE = {
    "flags": {"shipeasy.flags", "shipeasy._flags"},
    "experiments": {
        "shipeasy.experiments",
        "shipeasy._experiments",
        "shipeasy._exp_eval",
        "shipeasy._sticky",
    },
    "events": {"shipeasy.events", "shipeasy._events"},
    "errors": {"shipeasy.errors", "shipeasy._see"},
    "i18n": {
        "shipeasy.i18n",
        "shipeasy._i18n",
        "shipeasy._i18n_format",
        "shipeasy._i18n_message",
        "shipeasy._i18n_plurals",
        "babel",
    },
    "bug_reports": {"shipeasy.bug_reports", "shipeasy.admin", "pydantic", "urllib3"},
}
# The rules evaluator is shared by flags and experiments only.
SHARED_RULES = {"shipeasy._rules", "shipeasy._hash"}
# Never loaded by a modular integration: the full entry and the legacy shim.
BARREL = {"shipeasy._barrel", "shipeasy._eval"}
# Never loaded by any SDK module.
OPTIONAL_INTEGRATIONS = {"shipeasy.openfeature", "openfeature", "shipeasy.django", "django"}

ALL_MODULE_CODE = set().union(*MODULE_CODE.values())

PROBE = textwrap.dedent(
    """
    import json, sys
    {imports}

    configure({configure_args}, init=False, is_network_enabled=False)
    c = Client({{"user_id": "u1"}})
    # Touch every module's read surface: the configured one answers, the rest
    # take the missing-module path — neither may import another module.
    c.get_flag("g"); c.get_flag_detail("g"); c.get_config("cfg"); c.get_killswitch("ks")
    c.universe("u").assign().get("p", 1)
    c.track("evt")
    eng = get_global_engine()
    eng.see(ValueError("x")).causes_the("a").to("b")
    eng.t("k", "fallback"); eng.i18n_script_tag(); eng.i18n_head_tags()
    bootstrap_script_tag({{"user_id": "u1"}}); devtools_script_tag("p", client_key="k")
    print(json.dumps({{
        "modules": list(eng.modules),
        "loaded": sorted(n for n in sys.modules
                         if n == "shipeasy" or n.startswith("shipeasy.")
                         or n.split(".")[0] in {{"babel", "pydantic", "urllib3", "openfeature", "django"}}),
    }}))
    """
)

CORE_IMPORT = (
    "from shipeasy.core import configure, Client, get_global_engine, "
    "bootstrap_script_tag, devtools_script_tag"
)


def _run(imports: str, configure_args: str) -> dict:
    code = PROBE.format(imports=imports, configure_args=configure_args)
    env = dict(os.environ, PYTHONPATH=ROOT + os.pathsep + os.environ.get("PYTHONPATH", ""))
    env.pop("SHIPEASY_ENV", None)
    out = subprocess.run(
        [sys.executable, "-c", code],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    ).stdout
    return json.loads(out.strip().splitlines()[-1])


def _top(name: str) -> str:
    return name if name.startswith("shipeasy") else name.split(".")[0]


def _loaded(result: dict) -> set:
    names = set(result["loaded"])
    # A package counts as loaded when it or any submodule is in sys.modules.
    return names | {_top(n) for n in names}


@pytest.mark.parametrize("module", sorted(MODULE_CODE))
def test_core_plus_one_module_loads_nothing_else(module):
    result = _run(
        f"{CORE_IMPORT}\nfrom shipeasy import {module}",
        f"api_key='srv_key', modules=[{module}]",
    )
    assert result["modules"] == [module]
    loaded = _loaded(result)

    own = MODULE_CODE[module]
    # Third-party deps of the module itself are optional extras — not asserted.
    own_sdk_code = {n for n in own if n.startswith("shipeasy")}
    assert own_sdk_code - {"shipeasy.admin"} <= loaded, "the module's own code must load"

    foreign = (ALL_MODULE_CODE - own) | BARREL | OPTIONAL_INTEGRATIONS
    if module not in ("flags", "experiments"):
        foreign |= SHARED_RULES
    leaked = sorted(foreign & loaded)
    assert leaked == [], f"core + {module} loaded foreign code: {leaked}"


def test_core_alone_loads_no_module():
    result = _run(CORE_IMPORT, "api_key='srv_key', modules=[]")
    assert result["modules"] == []
    leaked = sorted((ALL_MODULE_CODE | SHARED_RULES | BARREL | OPTIONAL_INTEGRATIONS) & _loaded(result))
    assert leaked == []


def test_import_style_submodule_attribute_does_not_load_the_barrel():
    # `import shipeasy.core` + `shipeasy.flags` attribute access, names as strings.
    result = _run(
        "import shipeasy.core\n"
        "from shipeasy.core import configure, Client, get_global_engine, "
        "bootstrap_script_tag, devtools_script_tag\n"
        "assert shipeasy.flags.SHIPEASY_MODULE == 'flags'",
        "api_key='srv_key', modules=['flags']",
    )
    assert result["modules"] == ["flags"]
    assert not (BARREL & _loaded(result))
    assert "shipeasy.errors" not in _loaded(result)


def test_full_entry_loads_and_starts_every_module():
    result = _run(
        "import shipeasy\n"
        "from shipeasy import configure, Client, get_global_engine, "
        "bootstrap_script_tag, devtools_script_tag",
        "api_key='srv_key'",
    )
    assert result["modules"] == [
        "errors",
        "i18n",
        "experiments",
        "flags",
        "bug_reports",
        "events",
    ]
    loaded = _loaded(result)
    for module, code in MODULE_CODE.items():
        sdk_code = {n for n in code if n.startswith("shipeasy")} - {"shipeasy.admin"}
        assert sdk_code <= loaded, f"full entry did not load {module}"
    # The Admin client (bug_reports' dependency) still loads only on first use.
    assert "shipeasy.admin" not in loaded
