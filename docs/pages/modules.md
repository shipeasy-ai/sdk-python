# Modules — load only what you use

The package is one small core plus six modules. Import the core entry and the
modules you use, list them in the one `configure()` call, and nothing else is
imported or fetched — no flag evaluator in an errors-only app, no `/sdk/flags`
request when you only report errors, no Babel unless you format with i18n.

```python
import os

from shipeasy.core import configure, Client
from shipeasy import flags, errors          # the modules this app uses

configure(
    api_key=os.environ["SHIPEASY_SERVER_KEY"],   # server key — never a browser
    modules=[flags, errors],                     # the modules to start
)
```

Reads do not change: `Client(user)` and the package-level helpers work exactly
as on the full `import shipeasy` entry. `modules` takes the module entries
(`from shipeasy import flags`) or their names (`modules=["flags", "errors"]`,
which imports them for you).

## The six modules

| Module | Import | Covers | Fetches |
| --- | --- | --- | --- |
| flags | `shipeasy.flags` | `get_flag`, `get_flag_detail`, `get_config`, `get_killswitch`, `override_flag` / `override_config` | `/sdk/flags` |
| experiments | `shipeasy.experiments` | `universe(name).assign()`, exposures, `override_experiment`, sticky bucketing (`InMemoryStickyStore`, `StickyBucketStore`) | `/sdk/experiments` and `/sdk/flags` (targeting and holdout gates) |
| events | `shipeasy.events` | `track()` | nothing (`/collect` when you track) |
| errors | `shipeasy.errors` | `see` / `see_violation` / `control_flow_exception`, `add_extras` / `clear_extras` | nothing (`/collect` when you report) |
| i18n | `shipeasy.i18n` | `t`, `i18n_locale`, `i18n_format`, `i18n_inline_data`, `i18n_head_tags`, `i18n_script_tag` | the profile's strings, on first render |
| bug_reports | `shipeasy.bug_reports` | `create_bug` / `create_feature_request` — public intake onto your ops queue with the client key | nothing (`/ops/bug` when you file) |

Each module's package-level helpers live in its import, e.g.
`from shipeasy.errors import see` and `from shipeasy.i18n import t`.

**Core** (`shipeasy.core`) is what every module builds on: `configure()` and its
`configure_for_testing()` / `configure_for_offline()` siblings, `Client(user)`,
the `attributes` transform and anonymous id (with `AnonIdMiddleware` /
`AnonIdASGIMiddleware`), logging, usage telemetry, the network switch, the
`/collect` transport, `on_change`, `clear_overrides`, `request_overrides`, and
the `bootstrap_script_tag` / `devtools_script_tag` SSR helpers. It holds no
feature logic.

`experiments` evaluates targeting and holdout gates with the same internal
evaluator as `flags`, so it fetches the flags blob too — but it never imports
the flags module, and `Client.get_flag` still needs `shipeasy.flags`.

## `modules=`

| You call | `modules` omitted means |
| --- | --- |
| `shipeasy.configure` (the full entry) | every module — the behaviour before modules existed |
| `shipeasy.core.configure` | none: list what you use (the SDK warns once at configure, naming the module entries you imported) |
| `configure_for_testing` / `configure_for_offline` | every module whose entry you imported (all six under `import shipeasy`) |

`modules=[]` is taken as deliberate and stays quiet. An entry that is not a
module is dropped with a warning. Only listed modules fetch, poll and answer:
an app with only `errors` and `events` makes no fetch and runs no poll thread.

### Calling a module you did not configure

Reads never raise. The call logs **one** warning per module and API, naming the
module to import and add to `modules=`, and returns the same default as a client
that has not fetched yet:

| Call | Without its module |
| --- | --- |
| `get_flag(name, default=False)` | `default` |
| `get_flag_detail(name)` | `FlagDetail(value=False, reason="CLIENT_NOT_READY")` |
| `get_config(name, default=None)` | `default` |
| `get_killswitch(name)` | `False` |
| `universe(name).assign()` | a not-enrolled `Assignment` (`get` returns your fallback) |
| `track(...)` | `None`, nothing sent |
| `see(e)...` / `see_violation(...)` | a chain that accepts the whole sentence and sends nothing |
| `t(key, fallback)` | `fallback`, else the key |
| `i18n_script_tag()` / `i18n_inline_data()` / `i18n_head_tags()` | `""` |
| `bug_reports.create_bug(...)` | `None`, nothing filed |

Test helpers are the exception: `override_flag`, `override_config` and
`override_experiment` (and `configure_for_testing(flags=..., experiments=...)`)
**raise** `RuntimeError` when their module is not configured, because an
override that silently does nothing hides a broken test.

## Keep the full entry

`import shipeasy` still exposes every name, and `shipeasy.configure(...)` starts
every module when `modules` is omitted. Every existing integration keeps working
without a change:

```python
import shipeasy

shipeasy.configure(api_key=os.environ["SHIPEASY_SERVER_KEY"])  # every module
```

You can still narrow it: `shipeasy.configure(..., modules=[flags])` starts only
the listed modules. Names you read off the `shipeasy` package
(`shipeasy.Client`, `from shipeasy import see`) load every module's code on
first access, so a modular app imports from `shipeasy.core` and the module
entries instead. `import shipeasy.flags` on its own loads only core and flags.

## Django

The `shipeasy.django` app calls the full-entry `configure()`. Add a `MODULES`
key to start only some modules:

```python
SHIPEASY = {
    "SERVER_KEY": os.environ.get("SHIPEASY_SERVER_KEY"),
    "MODULES": ["flags", "errors"],   # omit for every module
}
```

## Third-party packages

- **`babel`** (the `i18n` extra) — imported only by the i18n module, for
  locale-aware dates and numbers. Without it the formatters render a
  locale-neutral fallback.
- **The Admin API client deps** (`pydantic`, `urllib3`, … — the `admin` extra,
  also spelled `shipeasy[bug-reports]`) — needed only by `bug_reports`, and
  imported on the first intake call, not at import.
- **`openfeature-sdk`** — only for the OpenFeature provider, which needs the
  flags module (and events for OpenFeature `track`). See
  [openfeature](openfeature.md).

The base package still has no required third-party dependencies.

## Bug and feature intake

`shipeasy.bug_reports` files onto your project's ops queue with the **client**
key (`sdk_client_…` with the `tickets:public_create` scope). It is a thin door
to the public intake in the [Admin API client](admin-api.md):

```python
# pip install "shipeasy[bug-reports]"
from shipeasy.core import configure
from shipeasy import bug_reports

configure(
    api_key=os.environ["SHIPEASY_SERVER_KEY"],
    client_key=os.environ["SHIPEASY_CLIENT_KEY"],   # the PUBLIC client key
    modules=[bug_reports],
)

bug_reports.create_bug(
    title="Checkout 500s on Safari",          # required
    steps_to_reproduce="Open the cart, tap the price row",
    priority="high",                          # optional
    tags=["ios", "checkout"],                 # optional — matched to existing tags
    user={"user_id": "u_1", "plan": "pro"},   # optional — snapshots what the reporter had on
)
bug_reports.create_feature_request(title="Dark mode", use_case="Reading at night")
```

When a report is for one of your customers only, name them with `scope`. Triage can
then limit the change to them, behind a feature flag Shipeasy creates:

```python
bug_reports.create_feature_request(
    title="PO number on invoices",
    scope={"attr": "org_id", "value": org.id, "label": org.name},
)
```

Both return the created ticket. `bug_reports.intake()` returns the underlying
`AdminClient` for the raw calls; pass `client_key=` to either to override the
configured key.

## Tests

`configure_for_testing(modules=[...])` and `configure_for_offline(modules=[...])`
take the same list. Omitted, they start every module whose entry you imported,
so a test seeds whatever the code under test reads:

```python
from shipeasy.core import configure_for_testing, Client
from shipeasy import flags

configure_for_testing(modules=[flags], flags={"new_checkout": True})
assert Client({"user_id": "u_1"}).get_flag("new_checkout") is True
```
