# Changelog

## 0.34.0 (2026-12-30)

### Say which customer a report is for

- **Admin client:** `ErrorCode` gains `PUBLISHER_NOT_CONNECTED`, resynced from the admin API spec.
- **Admin client:** a public bug or feature request takes `scope`, the one user or account of
  yours it is for (`PublicTicketScope`: `attr`, `value`, `label`). Triage can then limit the
  change to them, behind a feature flag Shipeasy creates.
- `bug_reports.create_bug` / `create_feature_request` take it as a dict.

## 0.33.0 (2026-12-15)

### Modular SDK — import only the modules you use

The package is now one core plus six modules, each its own import:
`shipeasy.flags` (flags, configs, kill switches), `shipeasy.experiments`
(universes, `assign()`, exposures, sticky bucketing), `shipeasy.events`
(`track`), `shipeasy.errors` (the `see()` family, `add_extras`),
`shipeasy.i18n` (`t`, formatters, i18n tags) and `shipeasy.bug_reports` (public
bug / feature intake). `shipeasy.core` holds only shared infrastructure —
`configure` and its siblings, `Client(user)`, identity + anon-id middleware,
logging, telemetry, the network switch, the `/collect` transport, the SSR
bootstrap / devtools tags — and no feature logic.

```python
from shipeasy.core import configure, Client
from shipeasy import flags, errors

configure(api_key=os.environ["SHIPEASY_SERVER_KEY"], modules=[flags, errors])
```

- **One configure call, explicit list.** `modules=` takes module entries or
  their names. Only listed modules fetch, poll and answer: errors / events only
  makes no request and runs no poll thread; flags fetches `/sdk/flags`;
  experiments fetches both blobs (targeting and holdout gates) through the
  shared rules evaluator, never the flags module.
- **A missing module never raises.** A read logs one warning per module + API,
  naming the module to add, and returns the not-ready default. The test helpers
  (`override_flag`, `override_config`, `override_experiment`, and the seeds of
  `configure_for_testing`) raise instead.
- **`import shipeasy` is unchanged.** It stays the full barrel and
  `shipeasy.configure()` starts every module when `modules` is omitted. The
  package `__init__` now resolves those names lazily (PEP 562), so
  `import shipeasy.flags` loads core + flags only. `shipeasy.core.configure()`
  with no list starts nothing and warns once; the test / offline siblings
  default to every imported module.
- **`shipeasy.bug_reports`** wraps the public intake already in the Admin API
  client (`create_bug`, `create_feature_request`, `intake`) with the configured
  `client_key`. New `bug-reports` extra (same packages as `admin`); imported on
  the first call only.
- **Third-party deps stay with their module.** Babel is imported only by the
  i18n module; the Admin client's packages only by bug reports. The base install
  still has no required dependency.
- Django: `SHIPEASY["MODULES"] = ["flags", "errors"]` passes through.
- Internals: `Engine` delegates each feature to its module (`_flags`,
  `_experiments`, `_events`, `_see`, `_i18n`); `_eval` is split into `_rules`
  (shared), `_exp_eval` (experiments) and `_assignment` (core); the see() wire
  format, ambient extras and correlation token moved to core `_see_core`.
  `shipeasy._eval` and `shipeasy._see` keep re-exporting their old names.
- `tests/test_module_isolation.py` proves isolation per module in a fresh
  interpreter (`sys.modules`); `tests/test_modules.py` covers the list, defaults,
  warnings, test helpers and fetch scoping. New docs page: `modules`.

### Admin client: three new error codes

- **Admin client:** `ErrorCode` gains `GENERATOR_NOT_CONNECTED`, `GENERATOR_BALANCE`
  and `SPEND_LIMIT`, resynced from the admin API spec.

## 0.32.0 (2026-12-13)

### `t()` renders ICU select, selectordinal, number and date (sdk-ts 9.8.0 parity)

`t()` rendered `{{name}}` and ICU plural only, so copy migrated from
react-intl / FormatJS / Lingui showed raw `{gender, select, …}`. Values and
fallbacks now go through one formatter (`shipeasy/_i18n_message.py`, a port of
sdk-ts's `i18n-message.ts`) covering the ICU subset every Shipeasy renderer
shares:

- `{name}`, `{n, number}` (styles `integer`, `percent`), `{d, date}` /
  `{d, time}` (styles `short` / `medium` / `long` / `full`; a `datetime`,
  `date`, epoch milliseconds or ISO 8601 string), `{n, plural, …}` with
  `offset:k` and `=N`, `{n, selectordinal, …}` (new CLDR ordinal rule table next
  to the cardinal one) and `{g, select, …}`, nested. `#` is the innermost
  plural's number minus its offset, locale-formatted (`1,200` / `1.200`).
- Numbers and dates go through the existing `I18nFormat` (Babel with the
  `[i18n]` extra; locale-neutral without it). No new dependency.
- The old plural-only expansion (`_i18n_plurals.format_plural`) is gone; suffix
  keys (`key.one` / `key.few` / …) work as before.
- Behaviour changes, for parity with sdk-ts and the CDN loader: a `None`
  variable now leaves `{{name}}` verbatim instead of rendering an empty string;
  variable values are never re-parsed as messages; `True` / `3.0` print as
  `true` / `3`.

Golden vectors vendored byte-for-byte from the shipeasy monorepo
(`packages/core/src/i18n/__fixtures__/message-vectors.json` →
`tests/fixtures/i18n-message-vectors.json`) pin this renderer to sdk-ts and the
CDN loader; all 64 pass. The publish workflow now installs the `[i18n]` extra so
the release gate runs them.

## 0.31.0 (2026-12-12)

### Server-side i18n: `t()`, locale, formatters, head tags (shipeasy ops #743 / #744 / #740 parity)

The Python SDK now renders translated copy during SSR with the same surface as
sdk-ruby 4.9.1 and sdk-ts 9.7.0, through the package-level helpers (no separate
i18n init — the configured `client_key` / `profile` / `cdn_base_url` drive it):

- `shipeasy.t(key, fallback=None, variables=None, *, profile=None, **kw)` —
  same contract as sdk-ts `i18n.t(key, fallback, vars)` and sdk-ruby
  `Shipeasy::I18n.t`, usable anywhere (emails, jobs, scripts). It fetches the
  profile's published strings (`GET {cdn}/sdk/i18n/strings?profile=…`,
  `X-SDK-Key` = the client key, falling back to the server key), interpolates
  `{{var}}`, then expands ICU `{count, plural, =0 {…} one {# …} other {# …}}`
  blocks. A numeric `count` tries `key.<category>`, `key.other`, then `key`,
  using CLDR cardinal rules ported from sdk-ruby (same locales, unknown → English;
  no dependency). A missing key or an unfetchable profile renders `fallback`
  with the same variables and plural rules; with no fallback, the key. A
  mapping in the `fallback` position is taken as the variables, so
  `t("k", {"count": 2})` works. `configure_for_testing` → the key verbatim.
  Never raises.
- Strings blobs are cached in-process per profile for `i18n_cache_ttl` seconds
  (new `configure()` option, default 60). A failed fetch logs a warning and is
  retried after 5s; a failed re-fetch keeps serving the stale blob.
- `shipeasy.i18n_locale(profile=None)` — the blob's `locale`, else the profile's
  language (`ru` for `ru:prod`), else `en`.
- `shipeasy.i18n_format(profile=None)` → `I18nFormat` with `date`, `time`,
  `number`, `currency(value, code)`, `list(items)` and `relative(value | amount,
  unit, now=…)`, bound to that locale. Locale data comes from `babel` when
  installed (new `shipeasy[i18n]` extra); otherwise a locale-neutral rendering.
  Never raises — a bad date renders `"Invalid Date"`, like sdk-ts.
- `shipeasy.i18n_inline_data(profile=None)` — `<script id="i18n-data"
  type="application/json">` with the blob, escaped so `</script>` / `<!--` in a
  value cannot break out.
- `shipeasy.i18n_head_tags(profile=None, *, hide_until_ready=False)` — inline
  data + loader tag, both carrying the SAME profile (the sdk-ruby #740 bug).
- `i18n_script_tag(...)` takes `hide_until_ready=` (adds
  `data-hide-until-ready="true"`).

## 0.30.0 (2026-11-21)

### Overrides reach APIs on sibling subdomains (shipeasy ops #714)

The WSGI, ASGI and Django middleware also read the `X-Shipeasy-Overrides` request
header (cookie syntax: `se_ov=...; se_ov_dev=...`, sent by the browser SDK's
`getOverrideHeaders()`) for APIs that never see the host-only cookie. Per cookie
name the `Cookie` header wins and the header fills in when it is absent; the same
signature verification and `dev_overrides` + non-production guards apply.
`request_overrides(cookie_header, overrides_header=None)` takes the header as an
optional second argument.

## 0.29.0 (2026-11-21)

### Dev-only `se_ov_dev` URL override cookie (shipeasy ops #714)

Opt-in `configure(dev_overrides=True)` honors the unsigned dev-only
`se_ov_dev` cookie (base64url JSON `{gates,configs,exps}`) so `?se_gate_` URL
overrides reach server reads on a local/dev/test stack without DevTools sign-in.
Honored only when the option is on AND the process is non-production; in
production it is ignored with one warning and the cookie is not read.
Precedence: programmatic > signed `se_ov` > `se_ov_dev` > evaluation.

## 0.28.0 (2026-11-21)

### Signed DevTools overrides reach server-side reads (shipeasy ops #714)

A signed-in DevTools overlay mirrors its overrides (including `?se_gate_x=true`)
into a signed `se_ov` cookie. The WSGI (`AnonIdMiddleware`), ASGI
(`AnonIdASGIMiddleware`) and Django middleware now verify it once per request
and scope the result with a `ContextVar`; apps without the middleware use the new
`with shipeasy.request_overrides(cookie_header):`. `Client.get_flag` /
`get_flag_detail` (reason `OVERRIDE`), `get_killswitch`, `get_config` and
`universe().assign()` honor it, below programmatic `override_*` and above normal
evaluation. Fail-closed: requires the project override key served in `/sdk/flags`,
a valid signature, a matching key id and an unexpired cookie. Unsigned
`?se_gate_` URL params remain client-only.

## 0.27.0 (2026-11-19)

### see() reports carry the browser's request correlation token

The WSGI (`AnonIdMiddleware`), ASGI (`AnonIdASGIMiddleware`) and Django
(`shipeasy.django.middleware.AnonIdMiddleware`) middleware now read the
`X-SE-Correlation` header the browser SDK sends on every same-origin request,
and every `see()` fired while serving that request carries it as
`correlation_id`. Shipeasy joins on it to record the server exception as the
cause of the browser error it produced. Before this no Python report carried the
token, so a client error was never linked to the server exception behind it.
Malformed tokens are dropped; the token is cleared with the rest of the request
context (also when the handler raises).

## 0.26.0 (2026-11-08)

### Public tickets carry the reporter's identity (`user`)

`CreatePublicBugRequest` and `CreatePublicFeatureRequestRequest` take an optional
`user` — the same user attributes you pass the SDK to evaluate flags. Shipeasy
evaluates every flag, kill switch and running experiment for that user when the
ticket is filed and stores what they had on as `context.reporter`, which the
dashboard and the agent working the ticket read. `OpsItemContext` gains the
typed `reporter` block (`OpsReporterContext`, `OpsReporterFlag`,
`OpsReporterKillswitch`, `OpsReporterExperiment`). Additive; regenerated from the
SDK spec.

## 0.25.0 (2026-11-03)

- Admin API client: `list_ops_items` — list the ops queue, with the new `reporter`
  (filer's email, case-insensitive) and `closed_since` filters; every item now
  carries `closed_at`. Regenerated from the server-SDK spec, which gains
  `GET /api/admin/ops`.

- Package metadata: `Homepage` pointed at `https://shipeasy.dev`, a domain
  we do not own that does not resolve. It is `https://shipeasy.ai` now, with a
  `Documentation` link to `https://docs.shipeasy.ai`.

## 0.24.0 (2026-10-26)

### Public tickets accept `tags`

`create_public_bug` / `create_public_feature_request` bodies now validate their
`tags` field (at most 50 names, each 1–64 characters), and the edge worker now
honours it: each name is matched case-insensitively against the project's
existing tags — reused when it matches, created when it doesn't — and attached
to the filed ticket. Previously the field was accepted and silently dropped.

## 0.23.0 (2026-07-27)

### BREAKING: the optional Admin API client is now seven purpose-built operations

`admin/openapi.json` is no longer a copy of the full Shipeasy admin spec. It is
the dedicated **server-SDK contract** — 7 of 127 operations, 18 of 256 schemas —
hand-authored in the monorepo as `marketplace/openapi/spec/openapi-sdk.yaml` and
bundled to `openapi-sdk.json`. The vendored spec drops from ~912 KB to ~59 KB and
the generated client shrinks accordingly.

The client now exposes **three** resource groups instead of seventeen:
`flags`, `killswitch`, `ops`. Between them they carry three capabilities:

- **File a public ticket** — `create_public_bug`, `create_public_feature_request`
- **Toggle a kill switch** — `toggle_killswitch`
- **Manage a flag's whitelist** — `get_gate_whitelist`, `set_gate_whitelist`, `add_to_gate_whitelist`,
  `remove_from_gate_whitelist`

These are new, purpose-built endpoints, not the generic CRUD routes with a
narrower keep-set. Filing a bug no longer means setting a `type` discriminator on
a union body; flipping a kill switch no longer means reading it first and PUTting
the value back; managing a whitelist no longer means GETting a gate, splicing its
gatekeeper `stack`, and PATCHing the whole thing (a lost-update waiting to
happen). Each is one call.

Everything else — listing, generic CRUD, experiments, metrics, events, configs,
universes, attributes, i18n (keys/drafts/profiles), errors, alerts, connectors,
projects, api keys, ops comments — was removed. Those operations remain fully
available through the Shipeasy CLI and MCP, which consume the complete spec. The
base SDK (flag/config/experiment evaluation, `track`, `see()`) is **unaffected**:
it never used the admin client.

The two public ticket operations are **not** admin-API calls. They are served by
the Shipeasy edge worker (`api.shipeasy.ai`) and authenticate with a **client**
SDK key carrying the `tickets:public_create` scope — the credential a CLI, an
installer, or a browser bundle can safely embed. Items are filed as
`pending_approval` and dedupe by title against the open ticket already tracking
them. The generated client routes those two to the edge host on its own; supply
the client key with `AdminClient(..., client_key=...)` and it is sent as `X-SDK-Key`.

A monorepo pre-commit hook now blocks any commit that changes the admin spec
while this vendored copy is stale, so the two can no longer silently drift — the
condition that had let the vendored spec fall 41 operations behind.

### Docs: where `see()` extras go in the chain

`causes_the(subject)` and `.to(outcome)` are two halves of one sentence, so the
docs no longer teach `causes_the(x).extras({...}).to(y)` — wedging the debug
payload between the subject and the outcome splits the consequence in half and
is hard to read. That shape is now a documented hard ban.

`.to()` fires synchronously here, so a trailing `.extras()` after `.to()` is
still warned-and-ignored (it never raises into the `except` block) and its
extras are dropped. Pass them inline as `.to(outcome, extras)`, or buffer them
earlier with `add_extras` when the context already exists above the `except`.
Docs, snippet, skill and the `_see` module docstring updated to match.

Also corrects `SDK_VERSION` in `shipeasy/_version.py`, which still read
`0.21.0` after the 0.22.0 release — it is sent as `sdk_version` on every
`see()` event.

## 0.22.0 (2026-07-26)

### The SSR bootstrap tag loads `/sdk/runtime.js`

`bootstrapScriptTag` now points at `/sdk/runtime.js` instead of the retired
`/sdk/bootstrap.js`, and emits both marker attributes (`data-se-bootstrap` for
the npm client SDK, `data-se-boot` for the runtime). The `data-*` payload is
unchanged, so this is a drop-in — but the emitted markup differs, so snapshot
tests asserting the old `src` need updating.

`bootstrap.js` did two things beyond relaying attributes: minting the
`__se_anon_id` cookie and publishing `window.__SE_BOOTSTRAP`. The runtime now
does both, and additionally installs a working `window.shipeasy` from the SSR
payload — so an SSR page gets the vanilla-JS API for free, with one request
fewer than before.

**`/sdk/bootstrap.js` no longer exists.** Pages served by an older version of
this SDK will 404 on that tag and lose the anon cookie, so upgrade before the
next deploy.

## 0.21.0 (2026-07-26)

### feat: the SSR tag helpers take every argument from `configure()`, plus a devtools tag

- **`i18n_script_tag()` and `bootstrap_script_tag()` now take no required
  arguments.** Each falls back to what `configure()` set — `client_key` →
  `client_key`, `profile` / `i18n_profile` → `profile`, `base_url` →
  `cdn_base_url`, and `bootstrap_script_tag`'s `user` → an anonymous request.
  Every argument is still accepted and an explicit one wins, so a template says
  `shipeasy.i18n_script_tag()` instead of repeating configuration at each
  callsite.
- **New `shipeasy.devtools_script_tag()`** emits the hosted devtools overlay
  bundle (`se-devtools.js`) with `data-project-id` + `data-client-api-key`,
  `defer` by default. The overlay opens with **Shift+Alt+S** or on any page
  loaded with `?se=1`. Its arguments are optional the same way.
- **New `configure()` options** feeding those defaults: `client_key` (the PUBLIC
  client key), `profile`, `project_id`, `cdn_base_url`. `configure_for_testing`,
  `Engine.for_testing` and `Engine.from_snapshot` pass them through.
- A tag built with a missing key / project id still renders, and the SDK logs a
  warning naming the `configure()` option to fill in — once per option, not once
  per render.
- No behaviour change for existing callsites: an explicitly passed key/profile
  still wins, and the profile fallback is still `"en:prod"` when nothing is
  configured. Mirrors the Ruby SDK 3.7.0.

## 0.20.0 (2026-07-19)

### feat: carry the server-identified user on the SSR bootstrap tag (no anon→identified flip)

- **`bootstrap_script_tag(user)` now emits `data-user`** when `user` carries
  identified traits (`user_id` / `email` / targeting attrs — anything but
  `anonymous_id`). The browser SDK adopts that identity on first paint, so its
  flags are already this user's and a later `identify()` reconciles
  idempotently — no anon→identified flip. Anonymous requests (only
  `anonymous_id`, or no traits) emit no `data-user`, so the tag carries no PII
  when there is no identity to carry.
- Mirrors `@shipeasy/sdk` (TS) 7.9.0. See
  `experiment-platform/18-identity-bucketing.md` for the cross-SDK contract.

## 0.19.1 (2026-07-19)

### fix: honor the gatekeeper `stack` in local gate evaluation

- **`eval_gate` now evaluates a modern gate's ordered gatekeeper `stack`** when
  present, matching `@shipeasy/core`'s `evalGatekeeper` and the edge worker.
  Previously the SDK read only the flat `rules` + `rolloutPct` columns, which are
  a lossy approximation of a stack: a whitelist condition at 100% followed by a
  0% public rollout flattens to `rules:[…], rolloutPct:0`, which the flat path
  wrongly read as "matches whitelist AND in the 0% bucket" = never true. Whitelisted
  callers were incorrectly denied.
- Stack entries are tried top-to-bottom; the gate passes on the first `condition`
  whose rules match (`pass: "all"`/`"any"`) AND whose per-condition rollout bucket
  hits, or the first `rollout` whose bucket hits. A `condition` with no explicit
  `rolloutPct` defaults to 100%; a `rollout` to 0%. Supports per-entry `bucketBy`,
  `salt`, and time-based `ramp` (from→to over `[startAt, startAt+durationMs]`).
- **Stack-less gates keep exact legacy flat behaviour** — no change for older
  gates.

## 0.19.0 (2026-07-13)

### see(): inline extras on `.to`, ambient per-request extras, no ordering footgun

- **`.to(outcome, extras)`** — the terminal now takes the extras inline, e.g.
  `see(e).causes_the("checkout").to("use cached prices", {"order_id": oid})`.
  Equivalent to a final `.extras(...)`; folds under any earlier `.extras` (later
  wins). So there is no longer an order to remember.
- **A `.extras` chained AFTER `.to` no longer raises.** Previously `.to()`
  returned `None`, so a trailing `.extras(...)` raised `AttributeError` — inside
  your `except` block, the worst place. `.to` now returns the chain; a
  post-`.to` `.extras` is ignored with a warning (the report already shipped).
  Use `.to(outcome, extras)` or `shipeasy.add_extras` for late context.
- **`shipeasy.add_extras(...)` / `shipeasy.clear_extras()`** — an ambient
  per-request extras buffer. Call `shipeasy.add_extras(order_id=id, tenant=t)`
  (accepts a mapping and/or kwargs) from anywhere (any layer, not just the
  `except`) and every `see()` report that fires later in the same request merges
  it in. The buffer is backed by a **`ContextVar`** (concurrent requests and
  async tasks never bleed), attaches to *every* report in scope, and is cleared
  per request by the WSGI/ASGI/Django middleware (outside a request, call
  `shipeasy.clear_extras()` at the end of a unit of work). A chained `.extras` /
  `.to` extra overrides an ambient key of the same name; ambient extras are
  sanitized and private-attribute-stripped like any other.

## 0.18.0 (2026-07-08)

### Experiment exposure now fires on read (with a peek opt-out)

`universe(name).assign()` is now **side-effect free** — it no longer logs an
exposure. Instead an enrolled `Assignment` logs its single exposure **on read**:
the first time you read a param via `.get(field)`, i.e. at the point you actually
present the treatment. This stops assignments you look up but never surface from
counting as exposures.

- **`.get(field, fallback=None, *, exposure=True)`** gains an `exposure` keyword.
  Pass `exposure=False` to **peek** at a param without logging an exposure; the
  default read logs one (once) as before.
- Exposure is deduped per process **and** now durably per
  `(unit, experiment, group)` server-side, so the same unit re-reading across
  requests never double-counts. Still a no-op in test/offline mode.

Behaviour change: if you were relying on the mere `assign()` call to record an
exposure, add a real `.get(...)` at the decision point (or drop `exposure=False`
from a read you meant to count). Running experiments are unaffected — the
assignment/params returned by `assign()` and `.get()` are unchanged.

### Durable forced-but-gated ID & cohort overrides

The experiment resolver now honours durable **ID overrides** and **cohort/gate
overrides** carried in the experiments blob. A matched override pins the unit's
group **only if** the unit still passes the experiment's targeting and isn't held
out (forced *but still gated*); ID overrides take precedence over cohort
overrides. This is consumed transparently via the blob — no new user-facing SDK
API. Running experiments are byte-identical; the new resolution order rides
`hash_version: 3`.

## 0.17.1 (2026-07-08)

### Django scaffold pins network egress to production

`python manage.py shipeasy_install` now writes `"NETWORK_ENABLED": not DEBUG` into
the generated `SHIPEASY = {...}` settings block, and the Django AppConfig maps the
new `NETWORK_ENABLED` settings key to `configure(is_network_enabled=...)`. So a
freshly-scaffolded Django app is fully active in production and completely quiet
in dev/CI (where `DEBUG` is True) with no extra config. Set it to `True` to load
flags in development, or omit the key to let the SDK infer production itself.

## 0.17.0 (2026-07-08)

### Environment-derived network & telemetry (egress) defaults

The SDK is now **quiet by default outside production**. On a dev machine or in CI
it makes **no outbound request** — no blob fetch/poll, `track`, experiment
exposure, `see()` error report, or usage telemetry — unless it detects a
production environment or you opt in. This prevents an app that embeds the SDK
from phoning home from a developer's laptop or a test run.

- **New `is_production_env(configured_env=None)` helper** (exported from the
  package) mirrors the TypeScript SDK's `isProductionEnv`. Precedence: the native
  env var `SHIPEASY_ENV`, then `APP_ENV`, then `ENV`, then `PYTHON_ENV` — a value
  of `production`/`prod` (case-insensitive) ⇒ production, any other present value
  ⇒ not production; if none is set, fall back to the SDK's own `env` option (which
  itself defaults to `"prod"`, so a real production deploy stays on).
- **New `is_network_enabled` option** on `configure()` / `Engine(...)` — the
  master switch for *all* outbound traffic. Defaults ON in production and OFF
  everywhere else. When off, the SDK is **fully offline**: reads resolve against
  `override_*` values and in-code defaults, and nothing is sent. An explicit value
  always overrides the env-derived default.
- **`disable_telemetry` now defaults by environment too** (was always `False`).
  Usage telemetry is off outside production and forced off whenever
  `is_network_enabled` is `False`. Pass `disable_telemetry=False` to force it on.

**Behaviour change / how to restore the old behaviour.** Before 0.17.0 the SDK
fetched and reported in every environment. If you relied on live flags or
telemetry from a non-production process, either set the env var
`SHIPEASY_ENV=production` (or `APP_ENV`/`ENV`/`PYTHON_ENV`), or pass
`is_network_enabled=True` (and, for telemetry, `disable_telemetry=False`). A real
production deploy is unaffected — it stays on by default.

## 0.16.0 (2026-07-08)

### Breaking — experiments are now read by universe, not by name

The whole experiment read surface is replaced. A **universe is a mutual-exclusion
pool**: a unit is enrolled in **at most one** experiment in it, so you ask a
universe for an assignment instead of naming an experiment. `get_experiment`,
`log_exposure`, and `Client.log_exposure` are **removed** on both the `Engine`
and the bound `Client`.

```python
# Before (removed):
result = client.get_experiment("checkout_color", default_params={"button_color": "red"})
if result.in_experiment and result.params["button_color"] == "green":
    ...
client.log_exposure("checkout_color")

# After — bound Client (the documented surface):
a = client.universe("checkout").assign()          # no user arg; the user is bound
if a.get("button_color") == "green":
    ...

# After — Engine (advanced): pass the user explicitly:
a = engine.universe("checkout").assign(user)
```

- **`universe(name).assign()`** (bound `Client`) / **`universe(name).assign(user)`**
  (`Engine`) returns an `Assignment`:
  - `.name` — the experiment the unit landed in, or `None` when not enrolled.
  - `.group` — the assigned variant, or `None` when not enrolled.
  - `.enrolled` — `bool` (computed: `group is not None`).
  - `.get(field, fallback=None)` — resolves **variant override → universe default
    → fallback**. Works even when not enrolled (you get the universe default),
    because the universe now owns the param schema + defaults. No more
    `decode` / `default_params`.
- **Auto-exposure.** `assign()` logs a single exposure when the unit is enrolled
  (deduped per process). The manual `log_exposure` primitive is gone — reading
  *is* the exposure.
- **Mutual exclusion (pooled assignment), per-experiment holdout gates, reserved
  headroom, and universe-default⊕variant param merge** are now honoured by local
  eval, matching the edge. The `evaluate()` SSR bootstrap now carries a
  top-level `universes` defaults map and a `universe` field per experiment entry.

Migration: replace each `get_experiment("<exp>", default_params=...)` with
`universe("<the experiment's universe>").assign()` and read fields via
`.get("field", fallback)`; delete `log_exposure` calls (exposure is automatic on
an enrolled `assign()`). The `override_experiment` test seam still exists and
surfaces through `assign()` when the experiment is present in the loaded blob.

## 0.15.0 (2026-07-08)

### Added

- **SDK self-monitoring for internal errors.** When one of the SDK's last-resort
  guards swallows an internal failure — a bug on Shipeasy's side, not the
  caller's — it now also reports that error to Shipeasy's own project so we can
  track and fix SDK bugs across every app the SDK runs in. The guards are the
  fail-safe `try/except` wrappers around every runtime read on `Engine` and the
  bound `Client` (`get_flag` / `get_flag_detail` / `get_config` /
  `get_experiment` / `get_killswitch` / `track` / `log_exposure`), added in
  0.14.0. This is a dedicated, baked-in destination (a public client-key ingest
  credential), entirely separate from your `see()` reporting: internal errors
  never land in your project or Errors tab. The report carries only the error
  itself plus a stable, deduped consequence (subject = the guarded operation,
  e.g. `flags.get`) and is fire-and-forget — it can never slow down or break a
  read. On by default; opt out with `disable_internal_error_reporting=True` on
  `configure(api_key=...)` (or `Engine(...)`). Forced off in test/offline mode.

## 0.14.1 (2026-07-07)

### Fixed

- **Default API host now resolves.** The default `base_url` pointed at the
  unregistered domain `https://edge.shipeasy.dev`, so every `configure()`
  one-shot fetch and every `get_flag`/`get_config`/`get_experiment`/`track`/
  `see()` call failed with a DNS error unless `base_url` was set explicitly.
  Corrected to the real edge origin `https://api.shipeasy.ai` — the host the
  docs, CLI, and curl snippets already use. Explicit `base_url` overrides are
  unaffected.

## 0.14.0 (2026-07-07)

- **Runtime methods never raise into the caller.** Every runtime read/track/see
  method — `get_flag`, `get_flag_detail`, `get_config`, `get_experiment`,
  `get_killswitch`, `track`, `log_exposure`, and the `see()` chain — is now
  wrapped in a defensive guard on both `Engine` and the bound `Client`. On any
  unexpected internal error the SDK logs and returns the documented safe default
  (flags → your `default`, configs → `default`, experiments → a not-enrolled
  `control` result, kill switches → `False`, track/exposure → no-op) instead of
  propagating. Setup/lifecycle calls (`Client()` before `configure()`,
  `configure_for_offline` with no source, `Engine.from_file` on a bad path/JSON,
  the user `attributes` transform) still raise loudly — that's boot-time
  misconfiguration and must stay visible.
- **New `log_level` option.** `configure(..., log_level="warn")` (and the
  `configure_for_testing` / `configure_for_offline` siblings, and
  `Engine(..., log_level=...)`) tunes the SDK's own internal diagnostics — one of
  `"silent" | "error" | "warn" | "info" | "debug"` (ordered
  `silent < error < warn < info < debug`; a message at level L shows iff the
  configured level is >= L). Default `"warn"`; an unknown value is ignored. All
  internal diagnostic logging now routes through a small leveled logger and is
  gated by this option. Logging never raises.

## 0.13.1

- **Admin API client regenerated from the canonical OpenAPI spec (2.0.0).** The
  0.13.0 client was generated from a stale 1.0.0 subset; this regenerates it from
  the full spec, adding the connectors, errors, keys, drafts, profiles and
  api-keys endpoints. `AdminClient` resource groups now track the spec tags:
  `flags`, `configs`, `killswitch`, `experiments`, `universes`, `attributes`,
  `metrics`, `events`, `ops`, `alerts`, `projects`, `profiles`, `keys`, `drafts`,
  `errors`, `connectors`, `api_keys` (renamed from `gates`/`killswitches`/
  `alert_rules`, plus the new groups).

## 0.13.0 (2026-06-28)

- **Optional Admin API client** — a new opt-in `shipeasy.admin` subpackage for
  *administering* resources (create gates, start experiments, manage configs/
  killswitches/universes/metrics/events, …) from server code. It is a raw client
  **generated from the Shipeasy OpenAPI spec** (1:1 with the REST API — id-based,
  basis-points, snake_case; no name->id or percent->bp ergonomics, which stay in
  the CLI/MCP).
  - Off by default: the base SDK never imports it. Opt in with
    `pip install "shipeasy[admin]"` (pulls `urllib3`/`pydantic`/`python-dateutil`).
  - `from shipeasy.admin import AdminClient` — a thin auth/scoping wrapper:
    `AdminClient(api_key=..., project_id=...)` then `admin.gates.list_gates()`,
    `admin.experiments.create_experiment(...)`, etc. (resource groups: gates,
    configs, killswitches, experiments, universes, metrics, events, alert_rules,
    attributes, projects, ops, i18n).
  - Regenerate after a contract change: refresh `admin/openapi.json` then run
    `bash scripts/gen_admin.sh` (only `shipeasy/admin/generated/` is rewritten;
    the `AdminClient` shim is preserved). Generator pinned via `openapitools.json`.

## 0.12.0 (2026-06-28)

- **Django integration** — a new `shipeasy.django` app + a
  `python manage.py shipeasy_install` management command, the Django-native
  equivalent of the Rails install generator.
  - Add `"shipeasy.django"` to `INSTALLED_APPS` and the app's
    `ShipeasyConfig.ready()` reads a `SHIPEASY` settings dict and calls
    `configure()` once at boot (keys: `SERVER_KEY` required, `ATTRIBUTES`
    (dotted import path or callable), `ENV`, `DISABLE_TELEMETRY`,
    `PRIVATE_ATTRIBUTES`, `BASE_URL`, `POLL` (default `False`)). Missing
    `SERVER_KEY` warns and no-ops.
  - `shipeasy.django.middleware.AnonIdMiddleware` — a Django-style middleware
    (add to `MIDDLEWARE`) that mints/reads the shared `__se_anon_id` cookie,
    reusing the cross-SDK anon-id helpers.
  - `python manage.py shipeasy_install` idempotently patches the settings file
    (adds the app to `INSTALLED_APPS`, the middleware to `MIDDLEWARE`, and a
    `SHIPEASY = {...}` block) and appends `SHIPEASY_SERVER_KEY=` to an existing
    `.env` / `.env.example`. Anchored edits with a safe print-to-paste fallback;
    flags `--settings-file`, `--force`, `--no-env`.
  - Django is a dev/optional dependency only (a `django` extra) — the base SDK
    never imports Django, and `shipeasy.django` imports it lazily.

## 0.11.0 (2026-06-27)

- New package-level on-the-spot override helpers `override_flag()`,
  `override_config()`, `override_experiment()` and `clear_overrides()` for
  flipping values mid-test on top of `configure_for_testing` /
  `configure_for_offline`.
- New **`shipeasy-skill`** console command — `shipeasy-skill install` copies the
  bundled agent skill (`SKILL.md`) into your project's skills directory
  (default `.claude/skills/shipeasy-python/`); `shipeasy-skill print` writes it
  to stdout. An explicit opt-in (Python packaging has no safe post-install hook).

## 0.10.0 (2026-06-27)

- Add `configure_for_testing()` and `configure_for_offline()` — drop-in siblings
  of `configure()` for unit tests and offline evaluation. Both take the same
  `attributes` transform (no api key needed) and accept `flags` / `configs` /
  `experiments` override args, then register the global engine so
  `shipeasy.Client(user)` reads against them. They **replace** any prior
  configuration so tests can reconfigure between cases.
- `configure()` gains a `poll=True` option to start the background poll
  internally (no need to call `init()` on a returned object).
- New package-level helpers `on_change()`, `i18n_script_tag()` and
  `bootstrap_script_tag()` delegate to the configured global engine, and
  `ShipeasyProvider()` now resolves it automatically — so the **`Engine` class is
  an internal detail**: the docs are written entirely around `configure()` +
  `shipeasy.Client(user)`. The `Engine` class and its methods remain available
  for advanced use (no breaking change).

## 0.9.0 (2026-06-27)

- Add `track()`/`log_exposure()` to the bound `Client` (experiments are now
  end-to-end Client-only; the `Engine` forms remain for advanced use).

  ```python
  client = shipeasy.Client(user)
  exp = client.get_experiment("checkout_test", default_params={})
  client.log_exposure("checkout_test")   # at the decision point
  client.track("purchase", {"amount": 49})  # on conversion
  ```

  `Client.track(event_name, properties=None)` derives the unit from the bound
  attribute map (`user_id` else `anonymous_id`); `Client.log_exposure(
  experiment_name)` forwards the bound attributes. Both delegate to the
  corresponding `Engine` method.

## 0.8.0 (2026-06-25)

- **BREAKING — `Client` → `Engine` rename + new bound `Client(user)` +
  `configure()`.** The two-part front door, identical across all Shipeasy SDKs:

  ```python
  import shipeasy

  shipeasy.configure(
      api_key="srv_...",
      attributes=lambda u: {"user_id": u.id, "plan": u.plan},
  )

  flag = shipeasy.Client(user).get_flag("new_checkout")
  ```

  - The heavyweight class (owns the api key, HTTP, blob cache, poll timer,
    `init`/`init_once`, `override_*`, `track`, `see`, sticky, private attrs, the
    `for_testing`/`from_snapshot`/`from_file` factories) is **renamed `Client` →
    `Engine`**. Its public surface is otherwise unchanged. `see()`'s
    last-constructed default-client wiring now hooks off `Engine` construction
    (and therefore off `configure()`).
  - New module-level `configure(api_key, *, attributes=None, init=True,
    **engine_opts)` builds **one** `Engine` (first-config-wins), stores it as the
    package-global engine plus the `attributes` transform, and kicks off the
    one-shot fetch fire-and-forget (pass `init=False` to skip, then call
    `engine.init()` yourself for the background poll). `attributes` maps *your*
    user object to the Shipeasy attribute map; default = identity (the user IS
    the attribute map).
  - **`Client` is now the lightweight, user-bound handle.** `Client(user)` reads
    the global engine (raises `RuntimeError` if `configure()` wasn't called),
    runs the `attributes` transform + the existing anon-id merge once at
    construction, and exposes `get_flag(name, default=False)`,
    `get_flag_detail(name)`, `get_config(name, decode=None, default=None)`,
    `get_experiment(name, default_params, decode=None)`, and
    `get_killswitch(name, switch_key=None)` — all with **no user argument**. It
    owns no HTTP/cache/poll; every call forwards to the engine with the bound
    attrs.
  - New `Engine.get_killswitch(name, switch_key=None)` reads the kill switch
    signal from the flags blob (`switch_key` reports a named per-key override).
  - Exports: `Engine`, `Client`, `configure`, `get_global_engine`,
    `reset_global`, `AttributesFn`. The OpenFeature provider now wraps an
    `Engine`.
  - **Migration:** replace `Client(api_key=...)` with `Engine(api_key=...)`
    (and `Client.for_testing()`/`from_snapshot`/`from_file` with `Engine.*`), or
    adopt `configure()` + `Client(user)`.

## 0.7.0 (2026-06-20)

- **SSR bootstrap script-tag helpers.** New `Client.evaluate(user)`
  batch-evaluate (every gate/config/experiment → a `{"flags", "configs",
  "experiments", "killswitches"}` payload) plus `bootstrap_script_tag()` and
  `i18n_script_tag()`, which emit the cross-platform declarative `<script>` tags
  carrying the SSR payload as `data-*` attributes. The static `se-bootstrap.js`
  loader hydrates `window.__SE_BOOTSTRAP` and writes the `__se_anon_id` cookie so
  the browser buckets identically to the server. **No SDK key is embedded** in
  the bootstrap tag.

- **see() structured error reporting.** New `see()` API, mirroring the
  TypeScript SDK's `@shipeasy/sdk` grammar, for reporting handled exceptions
  with their product consequence into the Errors primitive. Available both as an
  instance method (`client.see(e).causes_the("checkout").to("use cached prices")
  .extras({...})`) and as package-level functions (`from shipeasy import see`)
  backed by the last-constructed client. Also `see_violation(name)` for
  non-exception problems and `control_flow_exception(e).because("because …")` to
  mark expected control flow (reports nothing). Dispatch is fire-and-forget to
  `/collect`; `.to(outcome)` is the terminal that sends. Events carry
  `sdk_version` (new), `env`, sanitized `extras` (≤20 keys, 200-char values),
  and are spam-guarded (30s dedup window, 25/process cap). Reporting never
  blocks or throws into caller code, and is a no-op in test/offline mode.

- **OpenFeature provider.** Added `shipeasy.openfeature.ShipeasyProvider`, an
  implementation of the OpenFeature python-server provider contract
  (`openfeature.provider.AbstractProvider`) that wraps a `Client`. Metadata name
  `"shipeasy"`. `resolve_boolean_details` evaluates the gate with a user built
  from the evaluation context (`targeting_key` → `user_id`, attributes → user
  attrs) and maps reasons RULE_MATCH→TARGETING_MATCH, DEFAULT→DEFAULT,
  OFF→DISABLED, OVERRIDE→STATIC, FLAG_NOT_FOUND→ERROR+FLAG_NOT_FOUND,
  CLIENT_NOT_READY→ERROR+PROVIDER_NOT_READY. `resolve_string/integer/float/
  object_details` route to `get_config(key)`: absent → default + DEFAULT,
  type mismatch → default + TYPE_MISMATCH, present → value + TARGETING_MATCH.
  `openfeature-sdk` is an OPTIONAL dependency — install the extra with
  `pip install shipeasy[openfeature]`; importing the base `shipeasy` package
  never requires it.
- **Private attributes.** New `private_attributes` client option (a list of
  attribute keys). Those keys are stripped from every outbound event
  `properties` bag in `track()` before POSTing to `/collect` (LD/Statsig
  `privateAttributes`). Evaluation runs locally, so private attrs still drive
  targeting — they just never leave the process on the telemetry path.
- **Manual exposure (server).** Added `log_exposure(user_or_user_id,
  experiment_name)` — accepts a bare `user_id` string (wrapped as `{"user_id":
  ...}`) or a full user dict. The server never auto-logs; this re-evaluates the
  experiment and, if the user is enrolled, POSTs a single `{type:"exposure",
  experiment, group, user_id, ts}` event to `/collect`. No-op when not enrolled
  or in test mode. Parity with the browser's auto-exposure.
- **Sticky bucketing (server).** Added a `StickyBucketStore` protocol
  (`get(unit) -> {exp: StickyEntry} | None`, `set(unit, exp, entry)`), a
  `StickyEntry = {"g": group, "s": salt8}` shape, an `InMemoryStickyStore`
  implementation, and a `sticky_store` client option (absent ⇒ deterministic).
  In experiment eval, after the holdout and before the allocation gate, a stored
  entry for `(unit, exp)` whose salt prefix still matches skips allocation and
  returns the stored group (so a shrinking allocation keeps an enrolled unit
  in). A fresh pick writes the entry; a salt-prefix mismatch or a vanished
  stored group re-buckets and overwrites. `unit` is the `bucketBy`-resolved
  identifier (`pick_identifier`). Mirrors the TypeScript reference (doc 20 §2).
- **Per-experiment `bucketBy`.** Experiment evaluation now honors an optional
  `bucketBy` attribute (e.g. `company_id`): when set and present on the user it
  becomes the bucketing unit for the holdout, allocation, AND group hashes, so a
  whole org buckets onto one variant together. Absent or unusable ⇒ falls back to
  `user_id`/`anonymous_id`, matching gate rollout. Mirrors the canonical
  `pickIdentifier` in `@shipeasy/core`; locked by the cross-language
  golden-vector fixture.
- **Default values on `get_flag`/`get_config`.** `get_flag(name, user,
  default=False)` returns `default` only when the flag *cannot* be evaluated
  (client not initialized, or the gate isn't in the blob) — never when it
  simply evaluates to False. `get_config(name, decode=None, default=None)`
  returns `default` when the key is absent or `decode` raises. Both additive
  and backward-compatible.
- **Flag evaluation detail.** Added `get_flag_detail(name, user) ->
  FlagDetail(value, reason)` and exported the reason constants
  `CLIENT_NOT_READY`, `FLAG_NOT_FOUND`, `OFF`, `OVERRIDE`, `RULE_MATCH`,
  `DEFAULT`. The reason is computed at the boundary without touching the
  canonical `eval_gate`; the "gate" telemetry beacon fires exactly once and
  never on an override. `get_flag` now delegates to `get_flag_detail`.
- **Change listeners.** Added `on_change(fn) -> unsubscribe` — the callback
  fires (in the poll thread) after a background fetch returns NEW data (a 200,
  not a 304). Listener errors are isolated; never fires in test/offline mode.
- **Offline data source.** Added `Client.from_file(path)` and
  `Client.from_snapshot(flags, experiments)` — a no-network client that runs
  real evaluation against a JSON snapshot (`{"flags": ..., "experiments":
  ...}`). Reuses the test-mode plumbing (telemetry off,
  `init()`/`init_once()`/`track()` no-op); `override_*` setters apply on top.
- **Local-override test utility.** Added `Client.for_testing()` — a no-network,
  immediately-usable client (no api_key, telemetry off, `init()`/`init_once()`/
  `track()` are no-ops). New override setters (also usable on a normal client):
  `override_flag`, `override_config`, `override_experiment`, and
  `clear_overrides`. An override always wins in `get_flag`/`get_config`/
  `get_experiment` (Statsig-style local overrides). See the README "Testing"
  section.

## 0.3.0

- **Anonymous bucketing (`__se_anon_id`).** Added `AnonIdMiddleware` (WSGI) and
  `AnonIdASGIMiddleware` (ASGI) — zero-dependency middleware that mints the
  shared `__se_anon_id` first-party cookie for any request without one and
  exposes it on the request (`environ["shipeasy.anon_id"]`). Gate/experiment
  evaluations now default to the cookie id as `anonymous_id` (via a `ContextVar`,
  so it works under threads and asyncio), so anonymous visitors bucket
  consistently across server renders and the browser with no per-call wiring.
  Implements the cross-SDK contract in `18-identity-bucketing.md`.
- **Eval fix (no-unit gate rule).** A request with no `user_id`/`anonymous_id`
  now resolves a fully-rolled (100%) gate as **on** instead of always off; a
  fractional gate is still off until a stable unit exists. Matches the
  TypeScript reference SDK. Targeting rules are still evaluated first.

## 0.2.0

- Per-evaluation usage telemetry (fire-and-forget, on by default).

## 0.1.0

- Initial release: feature flags, configs, experiments, metric tracking.
