# Bug and feature reports

Send bug reports and feature requests from your app to your Shipeasy queue, and
say which customer a report is for with `scope`.

## Setup

Reports are sent with a public **client** key (`sdk_client_…`) that has the
`tickets:public_create` scope. Turn on **Settings → Ops → Public intake** for the
project first.

```bash
pip install "shipeasy[bug-reports]"
```

```python
import os
import shipeasy
from shipeasy import bug_reports

shipeasy.configure(
    api_key=os.environ["SHIPEASY_SERVER_KEY"],
    client_key=os.environ["SHIPEASY_CLIENT_KEY"],   # the PUBLIC client key
)
```

If you pass `modules=`, add `bug_reports` to the list. See [modules](modules.md).

## Report a bug

```python
bug_reports.create_bug(
    title="Checkout 500s on Safari",          # required
    steps_to_reproduce="Open the cart, tap the price row",
    priority="high",                          # optional
    tags=["ios", "checkout"],                 # optional, matched to existing tags
    user={"user_id": "u_1", "plan": "pro"},   # optional, records the flags they had on
)
```

## Request a feature

```python
bug_reports.create_feature_request(
    title="Dark mode",                        # required
    use_case="Reading at night",              # optional
)
```

Both return the created ticket and raise when the request fails. Pass
`client_key=` to either to use another key for one call. `bug_reports.intake()`
returns the underlying [Admin API client](admin-api.md) for the raw calls.

New tickets wait as `pending_approval` until someone on your team approves them.
A repeat of an open ticket's title is added to that ticket instead of filing a
new one.

## File it for one customer (`scope`)

When a request may only make sense for one of your customers, say who it is for.
It works on bugs and feature requests:

```python
bug_reports.create_feature_request(
    title="PO number on invoices",
    scope={"attr": "org_id", "value": str(org.id), "label": org.name},
)
```

| Field | Required | Meaning |
| --- | --- | --- |
| `value` | yes | The customer's id. A string: wrap a numeric id in `str()`. Up to 200 characters. |
| `attr` | no | The user attribute that holds that id. Defaults to `user_id`, one end user. |
| `label` | no | The name shown on the ticket, up to 80 characters. Defaults to the id. |

`attr` can be **any id field your app uses**: `user_id`, `org_id`, `workspace_id`
or your own. Use the same name you pass to the SDK when you read flags.

### What happens next

1. The ticket shows who it was filed for.
2. When an agent picks it up and the request looks specific to that customer, it
   asks your team who should get the change.
3. If someone answers **Only for Acme Inc**, Shipeasy creates a feature flag that
   is on for that customer and nobody else. The agent builds the change behind it.

Nothing is limited until a person picks that answer.

### Read the customer's flag

The flag matches on the field you filed with, so send that field with the user.
Do it here or in your `attributes` transform:

```python
client = shipeasy.Client({"user_id": user.id, "org_id": org.id})
```

Then check the flag like any other:

```python
if client.get_flag("customers/org_id__acme"):
    show_po_number()
```

- **Copy the key from the ticket.** It is `customers/<attr>__<value>` for simple
  ids. Ids with capitals or symbols get a short suffix.
- **One flag per customer.** Every change limited to the same customer shares it.
- **Until the flag exists, the read is `false`.** So is a user without the field.
