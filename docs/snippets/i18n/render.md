Render translated copy during SSR with the package-level `t()` and the
locale-bound formatters. Assumes `configure()` ran at startup (with
`client_key=` and `profile=`) — see Installation.

### Translate a key

```python
import shipeasy

# key                           the i18n key to render
# fallback=None                 text rendered (same variables + plurals) when the key is
#                               missing or the profile can't be fetched; None -> the key
#                               (a mapping here is taken as the variables)
# variables=None                mapping of placeholder values (or pass them as keywords)
# profile=None                  locale profile (default: the configured profile, else "en:prod")
# Never raises.
label = shipeasy.t("checkout.cta", "Buy now", profile="{{PROFILE}}")
```

### Plurals

```python
import shipeasy

# A numeric count picks key.one / key.few / key.many / key.other (CLDR rules for
# the profile's locale), then key; ICU {count, plural, ...} blocks also expand.
label = shipeasy.t("cart.count", count=3, profile="{{PROFILE}}")
```

### ICU messages

```python
import shipeasy

# Values and fallbacks are ICU messages: {name}, {n, number[, integer|percent]},
# {d, date|time[, short|medium|long|full]} (datetime, date, epoch ms or ISO string),
# {n, plural, ...}, {n, selectordinal, ...}, {g, select, ... other {...}}.
# A missing variable leaves its argument verbatim.
reply = shipeasy.t("reply", "{gender, select, female {She} other {They}} replied", gender=gender)
rank = shipeasy.t("rank", "{n, selectordinal, one {#st} two {#nd} few {#rd} other {#th}}", n=rank)
due = shipeasy.t("due", "Due {d, date}", d=task.due_at, profile="{{PROFILE}}")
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
