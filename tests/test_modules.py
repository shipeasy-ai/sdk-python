"""The modular SDK: configure(modules=[...]), missing-module defaults, network
scoping and the full-entry default. Import isolation (what a module entry does
NOT load) is proven in a fresh interpreter by test_module_isolation.py."""

import json
import logging

import pytest

import shipeasy
from shipeasy import _modules, bug_reports, core, errors, events, experiments, flags, i18n
from shipeasy._client import Engine
from shipeasy._detail import CLIENT_NOT_READY


@pytest.fixture(autouse=True)
def _fresh():
    shipeasy.reset_global()
    yield
    shipeasy.reset_global()


def _warnings(caplog):
    return [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]


# ---- configure takes the list ----


def test_full_entry_configure_defaults_to_every_module():
    engine = shipeasy.configure("srv_key", init=False)
    assert engine.modules == _modules.NAMES


def test_full_entry_configure_can_narrow():
    engine = shipeasy.configure("srv_key", init=False, modules=[flags])
    assert engine.modules == ("flags",)


def test_core_configure_starts_only_the_listed_modules():
    engine = core.configure("srv_key", init=False, modules=[flags, errors])
    assert engine.modules == ("errors", "flags")  # canonical order
    assert engine.module_enabled(flags) and engine.module_enabled("errors")
    assert not engine.module_enabled(experiments)


def test_modules_accepts_names_and_normalizes():
    engine = core.configure("srv_key", init=False, modules=["flags", "Bug-Reports", events])
    assert engine.modules == ("flags", "bug_reports", "events")


def test_unknown_module_entry_is_dropped_with_a_warning(caplog):
    with caplog.at_level(logging.WARNING, logger="shipeasy"):
        engine = core.configure("srv_key", init=False, modules=[flags, "nope", 42])
    assert engine.modules == ("flags",)
    msgs = _warnings(caplog)
    assert any("'nope' is not a Shipeasy module" in m for m in msgs)
    assert any("42 is not a Shipeasy module" in m for m in msgs)


def test_core_configure_without_a_list_starts_nothing_and_warns_once(caplog):
    with caplog.at_level(logging.WARNING, logger="shipeasy"):
        engine = core.configure("srv_key", init=False)
    assert engine.modules == ()
    msgs = [m for m in _warnings(caplog) if "no modules= list" in m]
    assert len(msgs) == 1
    # Names the module entries already imported.
    assert "shipeasy.flags" in msgs[0]


def test_core_configure_with_an_empty_list_is_quiet(caplog):
    with caplog.at_level(logging.WARNING, logger="shipeasy"):
        engine = core.configure("srv_key", init=False, modules=[])
    assert engine.modules == ()
    assert _warnings(caplog) == []


def test_direct_engine_starts_every_module():
    assert Engine.for_testing().modules == _modules.NAMES


def test_configure_for_testing_defaults_to_imported_modules_and_takes_a_list():
    # Every entry is imported in this process, so the default is all six.
    assert core.configure_for_testing().modules == _modules.NAMES
    assert core.configure_for_testing(modules=[experiments]).modules == ("experiments",)
    engine = core.configure_for_offline(snapshot={"flags": {}}, modules=["flags"])
    assert engine.modules == ("flags",)


# ---- a missing module never raises: one warning, the not-ready default ----


def test_missing_flags_module_returns_defaults(caplog):
    core.configure_for_testing(modules=[errors])
    c = core.Client({"user_id": "u1"})
    with caplog.at_level(logging.WARNING, logger="shipeasy"):
        assert c.get_flag("g") is False
        assert c.get_flag("g", default=True) is True
        assert c.get_config("cfg", default={"a": 1}) == {"a": 1}
        assert c.get_killswitch("ks") is False
        d = c.get_flag_detail("g")
    assert d.value is False and d.reason == CLIENT_NOT_READY
    msgs = _warnings(caplog)
    assert any("Client.get_flag needs the flags module" in m for m in msgs)
    assert any("import shipeasy.flags" in m for m in msgs)


def test_missing_module_warns_once_per_module_and_api(caplog):
    core.configure_for_testing(modules=[errors])
    c = core.Client({"user_id": "u1"})
    with caplog.at_level(logging.WARNING, logger="shipeasy"):
        for _ in range(3):
            c.get_flag("g")
            c.get_config("cfg")
    msgs = _warnings(caplog)
    assert sum("Client.get_flag needs" in m for m in msgs) == 1
    assert sum("Client.get_config needs" in m for m in msgs) == 1


def test_missing_experiments_events_errors_i18n(caplog):
    core.configure_for_testing(modules=[flags])
    c = core.Client({"user_id": "u1"})
    with caplog.at_level(logging.WARNING, logger="shipeasy"):
        a = c.universe("checkout").assign()
        assert a.enrolled is False and a.get("color", "blue") == "blue"
        assert c.track("purchase") is None
        # see() hands back a chain that accepts the whole sentence, sends nothing.
        chain = shipeasy.see(ValueError("x")).causes_the("checkout").to("use cache", {"k": 1})
        assert chain is not None
        shipeasy.see_violation("bad").extras({"a": 1}).to("skip")
        assert shipeasy.t("k", "Hello") == "Hello"
        assert shipeasy.t("k") == "k"
        assert shipeasy.i18n_script_tag() == ""
        assert shipeasy.i18n_head_tags() == ""
        assert shipeasy.i18n_locale() == "en"
        assert shipeasy.i18n_format().locale == "en"
    msgs = " | ".join(_warnings(caplog))
    for module in ("experiments", "events", "errors", "i18n"):
        assert f"the {module} module, which is not configured" in msgs


def test_bootstrap_carries_only_started_modules():
    core.configure_for_offline(
        snapshot={
            "flags": {"gates": {"g": {"enabled": 1, "rolloutPct": 10000, "rules": []}}},
            "experiments": {"experiments": {}, "universes": {}},
        },
        modules=[flags],
    )
    payload = shipeasy.get_global_engine().evaluate({"user_id": "u1"})
    assert payload["flags"] == {"g": True}
    assert payload["experiments"] == {} and payload["universes"] == {}
    assert 'data-se-bootstrap' in core.bootstrap_script_tag({"user_id": "u1"})


# ---- test helpers fail loudly ----


def test_override_helpers_raise_without_their_module():
    core.configure_for_testing(modules=[errors])
    with pytest.raises(RuntimeError, match="needs the flags module"):
        flags.override_flag("g", True)
    with pytest.raises(RuntimeError, match="needs the flags module"):
        flags.override_config("c", 1)
    with pytest.raises(RuntimeError, match="needs the experiments module"):
        experiments.override_experiment("e", "treatment", {})
    with pytest.raises(RuntimeError, match="needs the flags module"):
        core.configure_for_testing(modules=[errors], flags={"g": True})
    # clear_overrides is core and never raises.
    core.clear_overrides()


def test_override_helpers_work_with_their_module():
    core.configure_for_testing(modules=[flags], flags={"g": True})
    assert core.Client({"user_id": "u"}).get_flag("g") is True
    flags.override_config("c", 7)
    assert core.Client({"user_id": "u"}).get_config("c") == 7
    core.clear_overrides()
    assert core.Client({"user_id": "u"}).get_flag("g") is False


# ---- only configured modules fetch ----


@pytest.fixture
def fetched(monkeypatch):
    paths = []

    def fake_get(self, path, etag):
        paths.append(path)
        return 200, {}, json.dumps({"gates": {}, "experiments": {}, "universes": {}}).encode()

    monkeypatch.setattr(Engine, "_http_get", fake_get)
    return paths


@pytest.mark.parametrize(
    "modules,expected",
    [
        ([errors], []),
        ([events, i18n, bug_reports], []),
        ([flags], ["/sdk/flags"]),
        ([experiments], ["/sdk/flags", "/sdk/experiments"]),
        ([flags, experiments], ["/sdk/flags", "/sdk/experiments"]),
        (None, ["/sdk/flags", "/sdk/experiments"]),
    ],
)
def test_only_started_modules_fetch(fetched, modules, expected):
    if modules is None:
        engine = shipeasy.configure("srv_key", init=False, is_network_enabled=True)
    else:
        engine = core.configure("srv_key", init=False, is_network_enabled=True, modules=modules)
    engine.init_once()
    assert fetched == expected
    assert engine._initialized


def test_errors_only_starts_no_poll_thread(fetched):
    engine = core.configure("srv_key", init=False, is_network_enabled=True, modules=[errors])
    engine.init()
    assert fetched == [] and engine._thread is None and engine._initialized


def test_flags_only_polls_only_flags(fetched):
    engine = core.configure("srv_key", init=False, is_network_enabled=True, modules=[flags])
    try:
        engine.init()
        assert engine._thread is not None
        assert engine._fetch_all() is True
        assert set(fetched) == {"/sdk/flags"}
    finally:
        engine.destroy()


# ---- module behaviour through the modular entry ----


def test_events_only_tracks(monkeypatch):
    sent = []
    monkeypatch.setattr(Engine, "_send_collect", lambda self, data: sent.append(json.loads(data)))
    core.configure("srv_key", init=False, is_network_enabled=True, modules=[events])
    core.Client({"user_id": "u1"}).track("purchase", {"amount": 3})
    assert sent[0]["events"][0]["event_name"] == "purchase"


def test_errors_only_reports(monkeypatch):
    sent = []
    monkeypatch.setattr(Engine, "_send_collect", lambda self, data: sent.append(json.loads(data)))
    core.configure("srv_key", init=False, is_network_enabled=True, modules=[errors])
    try:
        raise ValueError("boom")
    except ValueError as e:
        errors.see(e).causes_the("checkout").to("use cached prices")
    ev = sent[0]["events"][0]
    assert ev["type"] == "error" and ev["subject"] == "checkout"


def test_bug_reports_without_the_module_warns_and_returns_none(caplog):
    core.configure_for_testing(modules=[flags])
    with caplog.at_level(logging.WARNING, logger="shipeasy"):
        assert bug_reports.create_bug(title="x") is None
        assert bug_reports.create_feature_request(title="y") is None
    assert any("bug_reports.create_bug needs the bug_reports module" in m for m in _warnings(caplog))


def test_bug_reports_files_through_the_public_intake(monkeypatch):
    pytest.importorskip("pydantic")
    calls = []

    class FakeOps:
        def create_public_bug(self, req):
            calls.append(("bug", req))
            return "ok-bug"

        def create_public_feature_request(self, req):
            calls.append(("feature", req))
            return "ok-feature"

    class FakeAdmin:
        ops = FakeOps()

    monkeypatch.setattr(bug_reports, "intake", lambda client_key=None: FakeAdmin())
    core.configure_for_testing(modules=[bug_reports], client_key="sdk_client_x")
    assert bug_reports.create_bug(title="Checkout 500s", steps_to_reproduce="tap") == "ok-bug"
    scope = {"attr": "org_id", "value": "acme"}
    assert (
        bug_reports.create_feature_request(title="Dark mode", use_case="night", scope=scope)
        == "ok-feature"
    )
    assert calls[0][1].steps_to_reproduce == "tap"
    assert calls[1][1].use_case == "night"
    assert calls[1][1].to_dict()["scope"] == scope


def test_bug_reports_intake_uses_the_configured_client_key():
    pytest.importorskip("pydantic")
    core.configure_for_testing(modules=[bug_reports], client_key="sdk_client_x")
    client = bug_reports.intake()
    assert client.api_client.configuration.api_key["clientSdkKey"] == "sdk_client_x"
