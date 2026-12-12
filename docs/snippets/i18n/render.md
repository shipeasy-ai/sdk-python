Render translated copy during SSR with the package-level `t()` and the
locale-bound formatters. Assumes `configure()` ran at startup (with
`client_key=` and `profile=`) — see Installation.

### Translate a key

```python
import shipeasy

# key                           the i18n key to render
# variables=None                mapping of placeholder values (or pass them as keywords)
# profile=None                  locale profile (default: the configured profile, else "en:prod")
# Returns the key itself when the string is missing; never raises.
label = shipeasy.t("checkout.cta", profile="{{PROFILE}}")
```

### Plurals

```python
import shipeasy

# A numeric count picks key.one / key.few / key.many / key.other (CLDR rules for
# the profile's locale), then key; ICU {count, plural, ...} blocks also expand.
label = shipeasy.t("cart.count", count=3, profile="{{PROFILE}}")
```

### Format dates, numbers, money, lists

```python
import shipeasy

# Formatters bound to the profile's locale (pip install "shipeasy[i18n]" for
# locale data; without it they render a locale-neutral fallback). Never raise.
f = shipeasy.i18n_format("{{PROFILE}}")
f.date(created_at)            # format=None ("short"/"medium"/"long"/"full"/CLDR pattern), tz=None
f.time(created_at)            # hour + minute
f.number(1234.5)              # format=None (CLDR number pattern)
f.currency(10, "EUR")         # ISO 4217 code
f.list(["email", "SMS"])      # type="conjunction" | "disjunction" | "unit"
f.relative(created_at)        # unit picked from the distance to now=None (current time)
f.relative(-1, "day")         # amount + unit; numeric="auto" -> "yesterday"
```
