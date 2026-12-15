"""i18n message formatting: the ICU subset (``{name}``, number, date, plural,
selectordinal, select) every Shipeasy renderer implements identically.

The golden vectors (``tests/fixtures/i18n-message-vectors.json``) are copied
byte-for-byte from the shipeasy monorepo's
``packages/core/src/i18n/__fixtures__/message-vectors.json`` — the same file
sdk-ts and the CDN loader run. Never edit the copy; if a vector fails, this
renderer has drifted from the browser.

Their expectations are real CLDR output (``1 234 567,5`` with U+00A0 in
Russian, ``5.3.2026`` in German), which this SDK takes from Babel — the
``[i18n]`` extra CI installs. Without Babel the formatters render a
locale-neutral fallback by design, so the vectors need it.
"""

import datetime as dt
import json
import os

import pytest

import shipeasy
from shipeasy import Engine
from shipeasy import _i18n_message as msg
from shipeasy import _i18n_plurals as plurals

_FIXTURE_PATH = os.path.join(os.path.dirname(__file__), "fixtures", "i18n-message-vectors.json")

with open(_FIXTURE_PATH, encoding="utf-8") as _f:
    VECTORS = json.load(_f)["cases"]


def test_vector_count():
    assert len(VECTORS) == 64


@pytest.mark.parametrize("case", VECTORS, ids=[c["name"] for c in VECTORS])
def test_golden_vector(case):
    pytest.importorskip("babel")
    assert msg.format_message(case["message"], case["vars"], case["locale"]) == case["expected"]


# ---- unit edges beyond the vectors ------------------------------------------


def test_message_locale():
    assert msg.message_locale("ru:prod") == "ru"
    assert msg.message_locale("pt-BR:staging") == "pt-BR"
    assert msg.message_locale("not a locale!!") == "en"
    assert msg.message_locale(None) == "en"
    assert msg.message_locale("marketing") == "en"


def test_js_string_spells_values_like_javascript():
    assert msg.js_string(True) == "true"
    assert msg.js_string(3.0) == "3"
    assert msg.js_string(1.5) == "1.5"
    assert msg.js_string(1e-7) == "1e-7"
    assert msg.js_string(0.00001) == "0.00001"
    assert msg.js_string(1e16) == "10000000000000000"
    assert msg.js_string(1e21) == "1e+21"
    assert msg.js_string("x") == "x"


def test_ordinal_rules():
    o = plurals.ordinal_category
    assert [o("en", n) for n in (1, 2, 3, 4, 11, 12, 13, 21, 22, 23, 101)] == [
        "one", "two", "few", "other", "other", "other", "other", "one", "two", "few", "one",
    ]
    assert o("fr", 1) == "one" and o("fr", 2) == "other"
    assert o("sv", 2) == "one" and o("sv", 12) == "other"
    assert o("it", 8) == "many" and o("it", 9) == "other"
    assert o("ca", 3) == "one" and o("ca", 2) == "two" and o("ca", 4) == "few"
    assert o("hu", 5) == "one"
    assert o("uk", 3) == "few" and o("uk", 13) == "other"
    assert o("be", 2) == "few" and o("be", 12) == "other"
    assert o("ru", 1) == "other" and o("de", 1) == "other" and o("ja", 1) == "other"
    assert o("en", 1.5) == "other"
    # every cardinal-table language has an ordinal rule
    assert set(plurals.RULES) <= set(plurals.ORDINAL_RULES)


def test_number_styles_round_half_away_from_zero_like_intl():
    pytest.importorskip("babel")
    assert msg.format_message("{n, number, integer}", {"n": 1234.5}, "en") == "1,235"
    assert msg.format_message("{n, number, integer}", {"n": 2.5}, "en") == "3"
    assert msg.format_message("{p, number, percent}", {"p": 0.245}, "en") == "25%"
    assert msg.format_message("{p, number, percent}", {"p": 0.25}, "de") == "25 %"


def test_dates_accept_datetime_date_epoch_ms_and_iso():
    pytest.importorskip("babel")
    noon = dt.datetime(2026, 3, 5, 12, tzinfo=dt.timezone.utc)
    for d in (noon, dt.date(2026, 3, 5), int(noon.timestamp() * 1000), "2026-03-05T12:00:00Z"):
        assert msg.format_message("{d, date}", {"d": d}, "de") == "5.3.2026", d
    assert msg.format_message("{d, date, long}", {"d": noon}, "en") == "March 5, 2026"
    assert msg.format_message("{d, time}", {"d": noon}, "en") == "12:00 PM" or msg.format_message(
        "{d, time}", {"d": noon}, "en"
    ) == "12:00 PM"
    assert msg.format_message("{d, date}", {"d": True}, "en") == "{d, date}"


def test_odd_inputs_never_raise():
    cases = [
        ("{n, plural, offset:x one {a} other {b}}", {"n": 1}),
        ("{n, plural, offset: other {#}}", {"n": 2}),  # Number("") is 0
        ("{n, select}", {"n": 1}),
        ("{n, plural}", {"n": 1}),
        ("{" * 2000 + "}" * 2000, {}),
        ("{n, number}", {"n": float("nan")}),
        ("{n, number}", {"n": "1_000"}),
        ("{d, date}", {"d": 1e300}),
        ("{n}", {"n": object()}),
    ]
    for m, v in cases:
        assert isinstance(msg.format_message(m, v, "en"), str)
    assert msg.format_message("{n, plural, offset: other {#}}", {"n": 2}, "en") == "2"
    assert msg.format_message("{n, plural, offset:x one {a} other {b}}", {"n": 1}, "en") == (
        "{n, plural, offset:x one {a} other {b}}"
    )
    assert msg.format_message("{n, number}", {"n": "1_000"}, "en") == "{n, number}"
    assert msg.format_message("x{n, plural, =0 {} other {#}}y", {"n": 0}, "en") == "xy"
    assert msg.format_message(None, {}, "en") == "None"


def test_non_mapping_variables_are_missing():
    class Boom(dict):
        def get(self, *_a):
            raise RuntimeError("boom")

    assert msg.format_message("Hi {name}", Boom(), "en") == "Hi {name}"


# ---- the public t() path -----------------------------------------------------


@pytest.fixture(autouse=True)
def _clean_global():
    shipeasy.reset_global()
    yield
    shipeasy.reset_global()


def _engine():
    return Engine(
        api_key="sdk_server_x",
        client_key="sdk_client_abc",
        profile="en:prod",
        is_network_enabled=True,
        disable_telemetry=True,
        disable_internal_error_reporting=True,
    )


def _configure(locale, strings):
    shipeasy.configure(
        "sdk_server_x", init=False, client_key="sdk_client_abc", profile="de:prod",
        is_network_enabled=True, disable_telemetry=True, disable_internal_error_reporting=True,
    )
    blob = {"locale": locale, "strings": strings}
    shipeasy.get_global_engine()._features["i18n"]._fetch_labels = lambda profile: blob


def test_t_renders_select_and_date_from_a_published_value():
    pytest.importorskip("babel")
    _configure("de", {
        "due": "{who, select, team {Fällig} other {Deine Aufgabe ist fällig}} am {d, date}",
    })
    noon = dt.datetime(2026, 3, 5, 12, tzinfo=dt.timezone.utc)
    assert shipeasy.t("due", "x", who="me", d=noon) == "Deine Aufgabe ist fällig am 5.3.2026"
    assert shipeasy.t("due", "x", {"who": "team", "d": "2026-03-05T12:00:00Z"}) == "Fällig am 5.3.2026"


def test_t_renders_icu_in_a_fallback():
    _configure("en", {})
    assert shipeasy.t("rank", "{n, selectordinal, one {#st} two {#nd} few {#rd} other {#th}}", n=23) == "23rd"
    assert shipeasy.t("reply", "{g, select, female {She} other {They}} replied", g="female") == "She replied"


def test_t_missing_variable_stays_verbatim_and_values_are_not_parsed():
    _configure("en", {"hi": "Hi {{name}} and {other}"})
    assert shipeasy.t("hi") == "Hi {{name}} and {other}"
    assert shipeasy.t("hi", name="{other}", other="Bo") == "Hi {other} and Bo"


def test_t_suffix_keys_still_pick_the_form_then_format_it():
    pytest.importorskip("babel")
    e = _engine()
    e._features["i18n"]._fetch_labels = lambda profile: {
        "locale": "de",
        "strings": {"files.one": "# Datei", "files.other": "{count, number} Dateien"},
    }
    assert e.t("files", count=1200) == "1.200 Dateien"
    assert e.t("files", count=1) == "# Datei"  # `#` is text outside a plural
