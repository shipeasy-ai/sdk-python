"""Server-side i18n parity with sdk-ruby 4.9.1 / sdk-ts 9.7.0 (shipeasy ops #743 /
#744 / #740): t() with CLDR plurals + ICU blocks, the strings-blob fetch + cache,
i18n_locale, the locale-bound formatters, and the inline-data / head tags.

The plural vectors are ported verbatim from sdk-ruby's i18n_plurals_spec.rb and
the formatter expectations from sdk-ts's i18n-format.test.ts.
"""

import datetime as dt
import io
import json
import logging
import urllib.error

import pytest

import shipeasy
from shipeasy import Engine, I18nFormat
from shipeasy import _i18n as client_mod
from shipeasy import _i18n_format as fmt_mod
from shipeasy import _i18n_message as msg
from shipeasy import _i18n_plurals as plurals


@pytest.fixture(autouse=True)
def _clean_global():
    shipeasy.reset_global()
    yield
    shipeasy.reset_global()


def _engine(**opts):
    base = dict(
        api_key="sdk_server_x",
        client_key="sdk_client_abc",
        profile="en:prod",
        is_network_enabled=True,
        disable_telemetry=True,
        disable_internal_error_reporting=True,
    )
    base.update(opts)
    return Engine(**base)


def _stub_labels(engine, locale, strings):
    blob = {"strings": strings}
    if locale is not None:
        blob["locale"] = locale
    engine._features["i18n"]._fetch_labels = lambda profile: blob  # type: ignore[method-assign]
    return blob


RU = {
    "q.count.one": "{{count}} вопрос",
    "q.count.few": "{{count}} вопроса",
    "q.count.many": "{{count}} вопросов",
    "q.count.other": "{{count}} вопроса",
}


# ---- plurals (sdk-ruby i18n_plurals_spec.rb vectors) -------------------------


def test_picks_the_russian_one_few_many_form_by_count():
    e = _engine()
    _stub_labels(e, "ru", RU)
    assert e.t("q.count", count=1) == "1 вопрос"
    assert e.t("q.count", count=3) == "3 вопроса"
    assert e.t("q.count", {"count": 5}) == "5 вопросов"
    assert e.t("q.count", count=11) == "11 вопросов"
    assert e.t("q.count", count=21) == "21 вопрос"
    assert e.t("q.count", count=1.5) == "1.5 вопроса"


def test_falls_back_to_key_other_then_bare_key_ignores_non_numeric_count():
    e = _engine()
    _stub_labels(e, "en", {"a.other": "{{count}} things", "b": "{{count}} b"})
    assert e.t("a", count=1) == "1 things"
    assert e.t("b", count=2) == "2 b"
    assert e.t("b", count="2") == "2 b"
    # bool is an int subclass in Python, but not a count; it prints the way
    # every other Shipeasy renderer prints it
    assert e.t("b", count=True) == "true b"


def test_expands_icu_plural_blocks_with_the_locale_rule():
    e = _engine()
    _stub_labels(e, "ru", {
        "q": "У вас {count, plural, =0 {нет вопросов} one {# вопрос} few {# вопроса} many {# вопросов} other {# вопроса}}",
    })
    assert e.t("q", count=0) == "У вас нет вопросов"
    assert e.t("q", count=2) == "У вас 2 вопроса"
    assert e.t("q", count=25) == "У вас 25 вопросов"


def test_leaves_malformed_blocks_and_missing_variables_verbatim():
    assert msg.format_message("{n, plural, one {x}", {"n": 1}, "en") == "{n, plural, one {x}"
    assert msg.format_message("{n, plural, one {x} other {y}}", {}, "en") == "{n, plural, one {x} other {y}}"
    assert (
        msg.format_message(
            "{n, plural, one {a {m, plural, one {# m} other {# ms}}} other {# n}}", {"n": 1, "m": 3}, "en"
        )
        == "a 3 ms"
    )


def test_covers_other_locale_families():
    c = plurals.category
    assert c("pl", 22) == "few"
    assert c("pl", 25) == "many"
    assert c("cs", 3) == "few"
    assert c("fr", 0) == "one"
    assert c("ar", 2) == "two"
    assert c("ja", 1) == "other"
    assert c("xx-unknown", 1) == "one"
    assert c("ru:prod", 5) == "many"


def test_empty_branch_is_a_real_choice():
    assert msg.format_message("x{n, plural, =0 {} other {#}}y", {"n": 0}, "en") == "xy"


# ---- t() ---------------------------------------------------------------------


def test_t_interpolates_and_missing_key_returns_key():
    e = _engine()
    _stub_labels(e, None, {"cart.count": "{{count}} items", "hi": "Hi {{name}}"})
    assert e.t("cart.count", {"count": 3}) == "3 items"
    assert e.t("hi", {"name": "Sam"}) == "Hi Sam"
    assert e.t("hi", name="Sam") == "Hi Sam"
    assert e.t("missing.key") == "missing.key"


def test_t_returns_key_when_blob_unavailable():
    e = _engine()
    e._features["i18n"]._fetch_labels = lambda profile: None
    assert e.t("checkout.cta", name="Sam") == "checkout.cta"


def test_t_in_test_mode_returns_key_verbatim_without_fetching():
    shipeasy.configure_for_testing(client_key="sdk_client_abc")
    engine = shipeasy.get_global_engine()

    def boom(profile):  # pragma: no cover - must not be called
        raise AssertionError("fetched in test mode")

    engine._features["i18n"]._fetch_labels = boom
    assert shipeasy.t("checkout.cta", {"name": "Sam"}) == "checkout.cta"
    assert shipeasy.i18n_inline_data() == ""


def test_t_uses_profile_language_for_plurals_when_blob_has_no_locale():
    e = _engine()
    _stub_labels(e, None, RU)
    assert e.t("q.count", count=5, profile="ru:prod") == "5 вопросов"


# ---- fallback (sdk-ts i18n.t(key, fallback, vars) / sdk-ruby Shipeasy::I18n.t) --


def test_missing_key_renders_fallback_with_variables_and_plurals():
    e = _engine()
    _stub_labels(e, "ru", dict(RU, **{"hi": "Привет, {{name}}"}))
    assert e.t("hi", "Hello, {{name}}", name="Sam") == "Привет, Sam"
    assert e.t("missing", "Hello, {{name}}", name="Sam") == "Hello, Sam"
    assert e.t("missing", "Hello, {{name}}", {"name": "Sam"}) == "Hello, Sam"
    assert (
        e.t("missing", "{count, plural, one {# вопрос} few {# вопроса} many {# вопросов} other {# вопроса}}", count=5)
        == "5 вопросов"
    )
    # found plural form still wins over the fallback
    assert e.t("q.count", "{{count}} questions", count=21) == "21 вопрос"
    assert e.t("missing") == "missing"


def test_unfetchable_profile_renders_fallback():
    e = _engine()
    e._features["i18n"]._fetch_labels = lambda profile: None
    assert e.t("email.subject", "Welcome, {{name}}", name="Sam") == "Welcome, Sam"
    assert e.t("q", "{count, plural, one {# item} other {# items}}", count=1, profile="ru:prod") == "1 item"
    assert e.t("email.subject") == "email.subject"


def test_mapping_in_fallback_position_is_the_variables():
    e = _engine()
    _stub_labels(e, "en", {"cart.count": "{{count}} items"})
    assert e.t("cart.count", {"count": 2}) == "2 items"
    assert e.t("cart.count", {"count": 2}, {"count": 3}) == "3 items"  # explicit variables win
    assert e.t("cart.count", {"count": 2}, count=4) == "4 items"
    assert e.t("cart.count", variables={"count": 5}) == "5 items"


def test_fallback_in_test_mode_still_returns_key():
    shipeasy.configure_for_testing()
    assert shipeasy.t("email.subject", "Welcome, {{name}}", name="Sam") == "email.subject"


def test_module_level_t_passes_fallback(monkeypatch):
    shipeasy.configure(
        "sdk_server_x", init=False, client_key="sdk_client_abc",
        is_network_enabled=True, disable_telemetry=True, disable_internal_error_reporting=True,
    )
    shipeasy.get_global_engine()._features["i18n"]._fetch_labels = lambda p: None
    assert shipeasy.t("k", "Hi {{n}}", n=1) == "Hi 1"
    assert shipeasy.t("k", {"n": 1}) == "k"


def test_t_never_raises():
    e = _engine()
    e._features["i18n"]._fetch_labels = lambda profile: {"strings": "not a dict"}
    assert e.t("k") == "k"


def test_module_level_t_requires_configure():
    with pytest.raises(RuntimeError):
        shipeasy.t("k")


# ---- fetch + cache -----------------------------------------------------------


class _Resp(io.BytesIO):
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_fetch_wire_contract(monkeypatch):
    seen = []

    def fake_urlopen(req, timeout=None):
        seen.append(req)
        return _Resp(json.dumps({"locale": "ru", "strings": {"a": "б"}}).encode())

    monkeypatch.setattr(client_mod.urllib.request, "urlopen", fake_urlopen)
    e = _engine(cdn_base_url="https://cdn.example.test/")
    assert e.t("a", profile="ru:prod") == "б"
    req = seen[0]
    assert req.full_url == "https://cdn.example.test/sdk/i18n/strings?profile=ru%3Aprod"
    assert req.get_header("X-sdk-key") == "sdk_client_abc"
    assert req.get_header("Accept") == "application/json"


def test_fetch_falls_back_to_server_key_without_client_key(monkeypatch):
    seen = []

    def fake_urlopen(req, timeout=None):
        seen.append(req)
        return _Resp(b'{"strings": {}}')

    monkeypatch.setattr(client_mod.urllib.request, "urlopen", fake_urlopen)
    _engine(client_key=None).t("a")
    assert seen[0].get_header("X-sdk-key") == "sdk_server_x"


def test_cache_per_profile_with_ttl(monkeypatch):
    calls = []
    clock = [1000.0]
    monkeypatch.setattr(client_mod.time, "monotonic", lambda: clock[0])
    e = _engine(i18n_cache_ttl=60)

    def fetch(profile):
        calls.append(profile)
        return {"strings": {"k": f"{profile}#{len(calls)}"}}

    e._features["i18n"]._fetch_labels = fetch
    assert e.t("k") == "en:prod#1"
    assert e.t("k") == "en:prod#1"
    assert e.t("k", profile="ru:prod") == "ru:prod#2"
    clock[0] += 61
    assert e.t("k") == "en:prod#3"
    assert calls == ["en:prod", "ru:prod", "en:prod"]


def test_failed_refetch_keeps_stale_blob(monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(client_mod.time, "monotonic", lambda: clock[0])
    e = _engine(i18n_cache_ttl=60)
    e._features["i18n"]._fetch_labels = lambda p: {"strings": {"k": "v1"}}
    assert e.t("k") == "v1"
    clock[0] += 61
    e._features["i18n"]._fetch_labels = lambda p: None
    assert e.t("k") == "v1"


def test_fetch_failure_logs_warn_and_returns_none(monkeypatch, caplog):
    def fail(req, timeout=None):
        raise urllib.error.URLError("down")

    monkeypatch.setattr(client_mod.urllib.request, "urlopen", fail)
    e = _engine()
    with caplog.at_level(logging.WARNING, logger="shipeasy"):
        assert e.i18n_labels("ru:prod") is None
        assert e.t("k") == "k"
    assert any("failed to fetch labels" in r.getMessage() for r in caplog.records)


# ---- locale ------------------------------------------------------------------


def test_i18n_locale_prefers_blob_then_profile_then_en():
    e = _engine()
    _stub_labels(e, "pt-BR", {})
    assert e.i18n_locale("pt:prod") == "pt-BR"
    e2 = _engine()
    e2._features["i18n"]._fetch_labels = lambda p: None
    assert e2.i18n_locale("ru:prod") == "ru"
    assert e2.i18n_locale("marketing") == "en"
    assert e2.i18n_locale() == "en"


@pytest.mark.parametrize(
    "profile,expected",
    [
        ("ru:prod", "ru"),
        ("pt-BR:staging", "pt-BR"),
        ("zh-Hant:prod", "zh-Hant"),
        ("marketing", None),
        ("", None),
        (None, None),
    ],
)
def test_locale_from_profile(profile, expected):
    assert fmt_mod.locale_from_profile(profile) == expected


def test_module_level_locale_and_format():
    shipeasy.configure_for_testing(profile="ru:prod")
    assert shipeasy.i18n_locale() == "ru"
    assert shipeasy.i18n_format().locale == "ru"
    assert shipeasy.i18n_format("de:prod").locale == "de"


# ---- tags --------------------------------------------------------------------


def test_inline_data_escapes_script_breakout():
    e = _engine()
    _stub_labels(e, "en", {"evil": "</script><!-- &  "})
    tag = e.i18n_inline_data()
    assert tag.startswith('<script id="i18n-data" type="application/json">')
    assert tag.endswith("</script>")
    body = tag[len('<script id="i18n-data" type="application/json">') : -len("</script>")]
    assert "<" not in body and ">" not in body and "&" not in body and " " not in body
    assert json.loads(body)["strings"]["evil"] == "</script><!-- &  "


def test_inline_data_empty_without_blob():
    e = _engine()
    e._features["i18n"]._fetch_labels = lambda p: None
    assert e.i18n_inline_data() == ""


def test_script_tag_per_call_profile_and_hide_until_ready():
    e = _engine()
    tag = e.i18n_script_tag()
    assert tag.endswith("></script>") and "/>" not in tag
    assert 'data-profile="en:prod"' in tag
    assert 'data-profile="ru:prod"' in e.i18n_script_tag(profile="ru:prod")
    assert "data-hide-until-ready" not in tag
    assert 'data-hide-until-ready="true"' in e.i18n_script_tag(hide_until_ready=True)


def test_head_tags_carry_the_same_profile_on_both_halves():
    # shipeasy #740: inline data and loader must name the same profile, or the
    # loader swaps the inlined per-user language for the configured profile.
    e = _engine()
    fetched = []

    def fetch(profile):
        fetched.append(profile)
        return {"strings": {"greeting": "Привет"}}

    e._features["i18n"]._fetch_labels = fetch
    head = e.i18n_head_tags("ru:prod") + '\n<script src="/bootstrap.js"></script>'
    assert fetched == ["ru:prod"]
    assert 'data-profile="ru:prod"' in head
    assert 'data-profile="en:prod"' not in head
    assert "i18n-data" in head and "loader.js" in head
    assert head.count("<script") == head.count("</script>")
    assert "/>" not in head


def test_head_tags_default_profile_and_module_level():
    shipeasy.configure_for_testing(client_key="sdk_client_abc", profile="de:prod")
    head = shipeasy.i18n_head_tags(hide_until_ready=True)
    # test mode: no blob, so only the loader renders
    assert "i18n-data" not in head
    assert 'data-profile="de:prod"' in head
    assert 'data-hide-until-ready="true"' in head
    assert 'data-profile="fr:prod"' in shipeasy.i18n_script_tag(profile="fr:prod")


# ---- formatters (sdk-ts i18n-format.test.ts) ---------------------------------

D = dt.datetime(2026, 12, 11, 12, 0, 0, tzinfo=dt.timezone.utc)


class TestFormatBabel:
    @pytest.fixture(autouse=True)
    def _need_babel(self):
        pytest.importorskip("babel")

    def test_dates_and_times_in_locale(self):
        f = I18nFormat("ru")
        assert "декабря" in f.date(D, "full")
        assert f.date(D) == "11.12.2026"
        assert I18nFormat("en").date(D) == "12/11/2026"
        assert f.time(D) == "12:00"
        assert I18nFormat("en").time(D) == "12:00 PM" or I18nFormat("en").time(D) == "12:00 PM"
        # accepts epoch seconds and ISO strings too
        assert f.date(D.timestamp()) == f.date(D.isoformat()) == f.date("2026-12-11T12:00:00Z")

    def test_numbers_currency_lists(self):
        f = I18nFormat("ru")
        assert f.number(1234567.5) == "1\xa0234\xa0567,5"
        assert f.currency(10, "EUR") == "10,00\xa0€"
        assert I18nFormat("en").currency(10, "EUR") == "€10.00"
        assert f.list(["портале пациента", "email"]) == "портале пациента и email"
        assert f.list({"a": 1, "b": 2}, type="disjunction") == "a или b"

    def test_relative(self):
        f = I18nFormat("ru")
        now = D
        assert f.relative(now - dt.timedelta(days=31), now=now) == "в прошлом месяце"
        assert f.relative(now - dt.timedelta(days=3), now=now) == "3 дня назад"
        assert f.relative(now + dt.timedelta(hours=2), now=now) == "через 2 часа"
        assert f.relative(now, now=now) == "сейчас"
        assert f.relative(-1, "day") == "вчера"
        assert f.relative(-1, "day", numeric="always") == "1 день назад"
        assert I18nFormat("en").relative(-3, "days") == "3 days ago"

    def test_locale_change_and_bad_locale(self):
        assert I18nFormat("ru").list(["a", "b"]) == "a и b"
        assert I18nFormat("en").list(["a", "b"]) == "a and b"
        assert I18nFormat("not_a_locale!").number(1) == "1"
        assert I18nFormat("pt-BR").list(["a", "b"]) == "a e b"


class TestFormatFallback:
    @pytest.fixture(autouse=True)
    def _no_babel(self, monkeypatch):
        monkeypatch.setattr(fmt_mod, "_BabelLocale", None)

    def test_neutral_renderings(self):
        f = I18nFormat("ru")
        assert f.date(D) == "2026-12-11"
        assert f.time(D) == "12:00"
        assert f.number(1234567.5) == "1,234,567.5"
        assert f.number(3) == "3"
        assert f.currency(10, "eur") == "EUR 10.00"
        assert f.list(["a", "b", "c"]) == "a, b and c"
        assert f.list(["a", "b"], type="disjunction") == "a or b"
        assert f.relative(-1, "day") == "yesterday"
        assert f.relative(-1, "day", numeric="always") == "1 day ago"
        assert f.relative(D + dt.timedelta(hours=2), now=D) == "in 2 hours"
        assert f.relative(D, now=D) == "now"


@pytest.mark.parametrize("babel_on", [True, False])
def test_formatters_never_raise(monkeypatch, babel_on):
    if not babel_on:
        monkeypatch.setattr(fmt_mod, "_BabelLocale", None)
    f = I18nFormat("ru")
    assert f.date("not a date") == "Invalid Date"
    assert f.date(None) == "Invalid Date"
    assert f.date(float("nan")) == "Invalid Date"
    assert f.time(object()) == "Invalid Date"
    assert f.relative("not a date") == "Invalid Date"
    assert f.number("abc") == "NaN"
    assert f.currency("abc", "EUR") == "NaN"
    assert isinstance(f.currency(10, "NOT-A-CODE"), str)
    assert isinstance(f.currency(10, None), str)
    assert isinstance(f.list(5), str)
    assert isinstance(f.relative(1, "fortnight"), str)
    assert isinstance(f.date(D, tz="Not/AZone"), str)
    assert isinstance(I18nFormat("!!").date(D, "not a [pattern"), str)
