# Hooks

A site puts its hook scripts here (`hooks/<point>.sh`, from its overlay). Each one runs only if
it exists, sourced in a subshell with `set -e`. The points are `pre-start`, `post-start`,
`post-install-platform`, `keycloak`, `app-<app>-stage1` and `app-<app>-post-deploy`. See
[Customising: hooks](../docs/customising.md#hooks) for when each runs, as which user, and with
which settings.
