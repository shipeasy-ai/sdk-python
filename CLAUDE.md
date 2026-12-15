# CLAUDE.md — shipeasy Python SDK

Guidance for AI agents (and humans) working in this repository.

## What this is

`shipeasy` — the **server** SDK for [Shipeasy](https://shipeasy.ai): feature
flags, dynamic configs, kill switches, A/B experiments, metric tracking, `see()`
error reporting, and SSR/i18n helpers. Server-key only; never embed in a browser.
Source under `shipeasy/`, tests under `tests/` (run with `pytest`).

## The documented public surface (this is a contract)

Users are taught exactly **two** things, and the docs must never drift from them:

1. **`configure()`** — and its siblings `configure_for_testing()` /
   `configure_for_offline()` — for setup.
2. **`shipeasy.Client(user)`** — the cheap, user-bound handle for *all* reads
   (`get_flag` / `get_flag_detail` / `get_config` / `get_killswitch` /
   `track`, plus universe assignment via `universe(name).assign()`).

Plus the package-level helpers that let users avoid the heavyweight object:
`override_flag/override_config/override_experiment/clear_overrides`, `on_change`,
`i18n_script_tag`, `bootstrap_script_tag`, `devtools_script_tag`, the server-side
i18n helpers (`t`, `i18n_locale`, `i18n_format`, `i18n_inline_data`,
`i18n_head_tags`), and the `see()` family.

## Modules

The SDK is **modular** (cross-SDK rule, monorepo `.claude/skills/sdk-design`):
`shipeasy.core` + one entry per module (`shipeasy.flags`, `experiments`,
`events`, `errors`, `i18n`, `bug_reports`) and ONE `configure(...,
modules=[flags, errors])` call; `import shipeasy` stays the full barrel
(`shipeasy/__init__.py` resolves its names lazily from `_barrel.py`, so it must
never import a module eagerly). Core (`_client.py`, `_modules.py`,
`_see_core.py`, `_assignment.py`, `_detail.py`, `middleware.py`, …) holds no
feature logic: each module's engine half lives in its private file (`_flags`,
`_experiments`, `_events`, `_see`, `_i18n`; flags + experiments share
`_rules`), registered by its entry file, and `Engine` / `Client` delegate to it
by name. A new feature method goes in its module's file, never in core, and
its `Engine` / `Client` / package-level door returns the not-ready default when
the module is absent (test helpers raise). `tests/test_module_isolation.py`
proves isolation per module in a fresh interpreter — extend its `MODULE_CODE`
map when you add a module or a file.

**The `Engine` class is an internal detail. Do NOT document it.** It stays public
for advanced/back-compat use, but no page, snippet, skill, or the README should
tell a user to construct or call an `Engine`. New user-facing capability that
today only exists on the `Engine` should get a `configure`-style or package-level
affordance, then be documented through that.

## HARD RULE: change the SDK → update the docs in the SAME change

`docs/` is the published, user-facing source of truth (rendered at
<https://shipeasy-ai.github.io/sdk-python/> and ingested by the Shipeasy CLI/MCP
`docs` tooling and the central docs portal). If you change the SDK's **public API
or behaviour**, you MUST update the docs in the same commit:

- New/changed/removed public function, method, argument, default, or return shape
  → update the relevant `docs/pages/*.md`, the matching `docs/snippets/**`, and
  `docs/skill/SKILL.md`.
- New page / snippet / placeholder → also update `docs/manifest.json`.
- See [`docs/CLAUDE.md`](docs/CLAUDE.md) for the docs structure and conventions.

**`README.md` is generated — do not hand-edit it.** It is assembled from the
docs by `scripts/gen_readme.py` (install + quickstart pulled from the pages, a
documentation table, and the testing section). After editing `docs/`, run:

```bash
python scripts/gen_readme.py
```

CI (`.github/workflows/tests.yml`) re-runs it and fails if `README.md` is out of
date, so commit the regenerated file. A code change that lands without its doc
update is incomplete — when in doubt, grep `docs/` for the symbol you touched.

## Versioning & release

- Bump the version in **both** `pyproject.toml` and `shipeasy/_version.py`
  (kept in sync — the version is reported on every `see()` event), and add a
  `CHANGELOG.md` entry.
- Publishing is push-to-`main` via the upstream repo's CI (PyPI Trusted
  Publishing) — a version-bumped push to `main` is the release. Do not
  `pip publish` locally.

## Checks before you commit

- `pytest` (fast; the suite is hermetic — no network). CI runs it on Python
  3.9–3.13 via `.github/workflows/tests.yml`; the README shows the status badge.
- New public behaviour ships with a test.
- Docs updated per the hard rule above; `docs/manifest.json` stays valid JSON and
  every path it lists exists.
- `python scripts/gen_readme.py` and commit the result (CI checks it's in sync).
