# More homepage apps

Every `*.json` file here (a JSON list, in name order) is merged into `../apps.json` by `key`:
a new key adds an app (a card on the home page and an entry in the sidebar), an existing key
changes only the fields given, and `{"key": "web", "hidden": true}` removes one. See
[Customising: the homepage](../../../docs/customising.md#homepage-apps) for every field.
