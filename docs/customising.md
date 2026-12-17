# Customising (downstream sites)

A **site repository** is your organisation's own repository for its platform. It includes this
repository as a git submodule and holds only what is specific to the site:

- settings and secrets (through its deploy workflows);
- branding;
- extra apps, hooks and compose overlays;
- its own tests.

Nothing in this repository needs editing. A site file at the same path replaces the platform's
file.

## Layout

```text
my-site/
├── prefect-swarm-data-platform/   # this repository, a submodule pinned to a release tag
├── env/site/                      # site-wide settings (all optional)
│   ├── shared.env
│   ├── platform.env
│   ├── shared.variables.env
│   └── platform.variables.env
├── deploy/envs/<env>/             # per-environment settings (secrets written by your workflows)
│   ├── shared.env
│   ├── platform.env
│   └── apps/<app>.env
├── apps/<app>/app.env             # your pipelines (see Deploying your flows)
├── hooks/*.sh                     # optional hook scripts (see Hooks)
├── config/...                     # added or replaced config files: themes, homepage apps, Files projects
├── docker-compose.site.yml        # optional compose overlay (EXTRA_COMPOSE_FILES)
├── deploy/scripts/*.sh            # optional extra work scripts (e.g. wrappers of install-app.sh)
└── .github/workflows/             # your deploy workflows (see examples/github-actions)
```

```bash
git submodule add https://github.com/ImperialCollegeLondon/prefect-swarm-data-platform.git
git -C prefect-swarm-data-platform checkout v0.1.0
OVERLAY_DIR=. prefect-swarm-data-platform/deploy/deploy.sh ...   # deploy with the site on top
```

`deploy.sh` builds the bundle in two steps:

1. It copies the platform's files (`start.sh`, `stop.sh`, `keycloak.sh`, `lib`, `env`, `config`,
   `apps`, `hooks`, `docker-compose*.yml`, `deploy/scripts` and the one `deploy/envs/<env>`).
2. It copies the same paths from `OVERLAY_DIR` on top.

The merge is **per file**: a site's file replaces the platform's file at that path, and every
other file is kept. Avoid replacing the platform's scripts. Use the settings, hooks and overlays
below instead, so upgrades stay a submodule bump.

## Settings files

Every script loads settings with `lib/env.sh` in one of three **scopes**:

| Scope | Loaded by | Contains |
| --- | --- | --- |
| `platform` | `start.sh`, `stop.sh`, `keycloak.sh`, `install-platform.sh`, the pre-deploy backup | shared + platform settings (all the platform's secrets) |
| `app <name>` | `install-app.sh <name>`, that app's deploy container | shared + that one app's settings |
| `shared` | `deploy.sh` (for `PROJECT_NAME`) | shared settings only |

The files are sourced in this order, and later files win. Files marked `*` are optional:

```text
env/shared.env               env/site/shared.env*           deploy/envs/<env>/shared.env*
platform:  env/platform.env  env/site/platform.env*         deploy/envs/<env>/platform.env*
app:       apps/<app>/app.env                               deploy/envs/<env>/apps/<app>.env*
env/shared.variables.env     env/site/shared.variables.env*
platform:  env/platform.variables.env                       env/site/platform.variables.env*
app:       apps/<app>/app.variables.env*
```

- **`*.env` files hold settings.** The platform's files hold the defaults. `env/site/` holds what
  is true for your site in every environment, and `deploy/envs/<env>/` holds what differs per
  environment, including the secrets your workflow writes there.
- **`*.variables.env` files hold derived values** (`APP_DIR=${PLATFORM_SHARED_STORAGE_ON_HOST}/app`).
  They come last, so they see the final settings. Put a derived value of your own, such as one
  that uses a per-environment setting, in `env/site/*.variables.env`.
- **Shared settings reach every app's deploy container.** Never put a secret in a `shared*.env`
  file.

Files are bash, sourced with `allexport` on. Quote values with spaces, and use
`deploy/set_env_var.py` to write values from a workflow. To check what an environment resolves to:

```bash
bash -c 'source lib/env.sh && load_env . production platform && env | sort'   # in a bundle (BUNDLE_ONLY)
ENV_NAME=production START_TYPE=config ./start.sh                              # the merged stack
```

## Feature flags and compose overlays

`start.sh` deploys `docker-compose.yml` plus these files, in this order:

| File | Deployed when |
| --- | --- |
| `docker-compose.apikey.yml` | `APIKEY_AUTH_ENABLED=true`: the `apikey-auth` service and the `apikey` middleware |
| `docker-compose.files.yml` | `FILES_ENABLED=true`: Files (heliopuddle) |
| `docker-compose.db-port.yml` | `DB_PUBLISH_PORT` is set: Postgres published on that host port |
| each file in `EXTRA_COMPOSE_FILES` | always (space separated paths in the bundle); a missing file fails the deploy. Only `docker-compose*.yml` files at the top of your site (and the bundled folders: `config`, `env`, ...) are in the bundle, so keep compose overlays there |

An extra compose file can add services or change the platform's services, because Docker merges
the files in order. Its variables come from the platform scope. Some common uses:

```yaml
# docker-compose.site.yml (EXTRA_COMPOSE_FILES=docker-compose.site.yml)
services:
  heliopuddle:                     # mount a data store into Files
    volumes:
      - /data/store-a:/datastores/store-a:ro
  homepage:                        # a variable your homepage apps (apps.d) use
    environment:
      - MY_APP_URL=https://${PLATFORM_HOST_NAME}/my-app/
  my-app:                          # a service of your own, behind single sign-on
    image: example/my-app:1.0      # (every service joins the platform network, DOCKER_NETWORK)
    deploy:
      labels:
        - traefik.enable=true
        - traefik.swarm.network=${DOCKER_NETWORK}
        - traefik.http.routers.my-app.rule=Host(`${PLATFORM_HOST_NAME}`) && PathPrefix(`/my-app`)
        - traefik.http.routers.my-app.entrypoints=websecure
        - traefik.http.routers.my-app.middlewares=auth-headers-strip,sso
        - traefik.http.services.my-app.loadbalancer.server.port=8000
```

See [putting an app behind single sign-on](security.md#putting-another-app-behind-single-sign-on)
for the identity headers and role checks. Run `START_TYPE=config ./start.sh` to check the merged
result.

## Hooks

A hook is a bash file `hooks/<point>.sh` in your site. It runs only if it exists. Hooks are
sourced in a subshell with `set -e`, so they see every loaded setting and function, and a
failing command fails the deploy.

| Hook | Runs | As | Settings loaded |
| --- | --- | --- | --- |
| `post-install-platform` | in `install-platform.sh`, after the files are installed in `APP_DIR` and the platform folders exist, before the swarm labels, backup and start | root | platform |
| `pre-start` | in `start.sh`, after the certificate check and image pull, before `docker stack deploy`. When `install-platform.sh` has to start the database alone first (to restore it), `start.sh` runs twice, and so does this hook | `DEPLOY_USER` | platform |
| `post-start` | at the end of a full `start.sh`, after Keycloak, pgAdmin and the work pool are configured | `DEPLOY_USER` | platform |
| `keycloak` | inside `kc-admin.sh configure` (in a Keycloak container), after the platform's clients exist | root in the container | the `KEYCLOAK_PASSTHROUGH_VARS` and the platform's Keycloak settings |
| `app-<app>-stage1` | in `install-app.sh <app>` stage 1, after the users and data folders are created | root | app `<app>` |
| `app-<app>-post-deploy` | at the end of `install-app.sh <app>` stage 2, after the flows are registered | `DEPLOY_USER` | app `<app>` |

Typical uses are site data folders with special owners (`post-install-platform`), extra realm
clients (`keycloak`), and app-specific folders or permissions (`app-<app>-stage1`).

### The Keycloak hook

`hooks/keycloak.sh` is sourced inside `config/keycloak/kc-admin.sh`, so it can call every
function there:

- `kc ...` runs `kcadm.sh`, already logged in.
- `ensure_role_list "role-a,role-b"` creates missing realm roles.
- `ensure_client CLIENT_ID NAME SECRET [-s key=value ...]` finds or creates a confidential
  client (`SECRET` may be `""`) and applies your `kcadm` settings.
- `ensure_service_client CLIENT_ID ROLES [SECRET]` creates a service-account client (an API key)
  with realm roles. It prints a generated secret when none is given.

Its variables must be passed by name: list them in `KEYCLOAK_PASSTHROUGH_VARS`. A hook that
creates a pipeline's service account with a fixed secret looks like this:

```bash
# hooks/keycloak.sh   (platform settings: KEYCLOAK_PASSTHROUGH_VARS="MY_PIPELINE_CLIENT_ID MY_PIPELINE_CLIENT_SECRET")
ensure_role_list "hp-writer:myproject"
ensure_service_client "$MY_PIPELINE_CLIENT_ID" "prefect-user,hp-writer:myproject" "$MY_PIPELINE_CLIENT_SECRET"
```

The hook runs on every platform start, so it must be idempotent. The `ensure_*` functions are.
It is sourced straight into `kc-admin.sh`, which runs with `set -euo pipefail`: an unset
variable or a failing command stops the Keycloak configuration and fails the start. Do not
`exit` from it or change the shell options. Pass secrets to `kc` the way `ensure_client` does,
as JSON on stdin (`-f -`), not as `-s secret=...` arguments, which other users of the host can
see with `ps`.

## Homepage apps

The shell's sidebar and the home page's cards come from `config/homepage/apps.json`. To change
them, add JSON files to your site's `config/homepage/apps.d/`. Each file is a JSON list, and the
files are merged in name order by `key`:

- a new `key` adds an app;
- an existing `key` changes only the fields given;
- `{"key": "web", "hidden": true}` removes an app.

```json
[
  {"key": "my-app", "label": "My app", "tool": "Superset", "description": "Dashboards of the results.",
   "icon": "chart", "accent": "mint", "url": "{{MY_APP_URL}}", "role": "my-app-user", "order": 15},
  {"key": "files", "description": "Browse the files in our three data stores."}
]
```

| Field | Meaning |
| --- | --- |
| `key` | Required. Lower case letters, digits and `-`. The shell's URL for the app is `/app/<path>`. |
| `label`, `url` | Required. The name, and the app's address (same origin as the platform, so the shell can frame it). |
| `tool`, `description` | The card's subtitle and text. |
| `icon` | `pipelines`, `files`, `database`, `web`, `users`, `chart`, `book` or `app`, or the inner markup of a 24×24 stroke SVG. |
| `accent` | `flame`, `ion`, `violet`, `mint`, `rose`, `muted`, or any CSS colour. |
| `role` | A Keycloak realm role the user needs. Without it the app shows as locked. A trailing `*` matches every role with that prefix. |
| `order` | A number to sort by. The defaults are 0, 10, 20 ... in file order. |
| `enabled_if` | The name of a variable. The app is only shown when that variable is true (`1`/`true`/`yes`/`on`). |
| `hidden` | `true` removes the app. |
| `also` | More URL paths (space separated) that belong to this app in the shell, such as a sign-in page. |
| `alt` | `{"label", "url", "title"}`: a second link on the card, opened in a new tab. |
| `own_session` | The app keeps its own session (pgAdmin). The shell never reloads it when the platform sign-in is renewed. |
| `shell_popout` | Opening the app in a new tab opens it inside the shell. Use this for apps that redirect into the shell anyway (Prefect). |

Any string field may use `{{VARIABLE}}` placeholders. They are filled from the homepage
service's environment, so add your variables to it with a compose overlay (see above).

## Branding

| Setting | Where it shows |
| --- | --- |
| `PLATFORM_NAME` | The sidebar, pgAdmin's sign-in button, and the self-signed certificate's organisation |
| `PLATFORM_TITLE` | The browser tab |
| `HOMEPAGE_HEADING`, `HOMEPAGE_HEADING_HIGHLIGHT` | The home page heading (the second part highlighted) |
| `HOMEPAGE_FOOTER` | Small print at the foot of the home page (plain text, e.g. a photo credit) |
| `HOMEPAGE_BACKGROUND` | A JPEG behind the home page: a path inside `config/keycloak/themes` |
| `PLATFORM_VERSION` | The version at the foot of the home page (set it from your deploy workflow) |
| `KEYCLOAK_REALM_DISPLAY_NAME` | The sign-in page heading |
| `KEYCLOAK_LOGIN_THEME` | The sign-in page theme: a folder in `config/keycloak/themes` |
| `PGADMIN_SERVER_NAME` | The platform database's name in pgAdmin |

### A login theme

Copy `config/keycloak/themes/platform` into your site as
`config/keycloak/themes/<mytheme>`, change `login/resources/css/platform.css` (and its name in
`login/theme.properties`), and set `KEYCLOAK_LOGIN_THEME=<mytheme>`. The theme applies to your
realm and to the master realm. Add a background photo under `login/resources/img/`, and point
`HOMEPAGE_BACKGROUND` at the same file to use it on the home page too.

## Keycloak realm and roles

| Setting | Default | Meaning |
| --- | --- | --- |
| `KEYCLOAK_REALM` | `platform` | The realm holding the users, roles and clients. Changing it later starts a new, empty realm. |
| `KEYCLOAK_REALM_ROLES` | `prefect-user,pgadmin-user,platform-admin,keycloak-admin` | Roles that are always created |
| `PREFECT_REQUIRED_ROLE`, `PGADMIN_REQUIRED_ROLE`, `PROXY_REQUIRED_ROLE`, `KEYCLOAK_ADMIN_REQUIRED_ROLE`, `FILES_REQUIRED_ROLE` | | The role each app needs |

The platform admin (`PLATFORM_ADMIN_USER`) gets every one of these roles. Users and their roles
are managed in **User admin** (Keycloak's console for the realm). Use the Keycloak hook for
clients and roles that must exist in every environment.

## Files (heliopuddle)

`FILES_ENABLED=true` adds [heliopuddle](https://github.com/ImperialCollegeLondon/heliopuddle) at
`/files`: a catalogue of the files in your data stores. Its database is created and backed up
like the others. To use it for your data stores:

1. Add one project file per data store in your site's `config/heliopuddle/projects/<name>.yaml`.
   Without any, heliopuddle makes one default project.
2. Mount each data store in the `heliopuddle` service under a folder in
   `FILES_ALLOWED_LOCAL_ROOTS` (default `/datastores`), with a compose overlay.
3. Set `HELIOPUDDLE_RUN_AS` to the uid:gid that owns the files, if heliopuddle changes them.
4. Create missing data folders with `PLATFORM_DATA_FOLDERS` (`path:uid[:gid]`).
5. Grant people the `hp-*` roles in User admin. A role can be scoped to one project, as
   `hp-reader:<project>`.

## Data folders and users

| Setting | Created by | Owner |
| --- | --- | --- |
| `PLATFORM_DATA_FOLDERS` | `install-platform.sh` | the given `uid[:gid]` (existing folders are left alone) |
| `APP_DATA_FOLDERS` | `install-app.sh` stage 1 | the given owner, else `APP_RUN_USER`, else `DEPLOY_USER` |

## Names and the server

| Setting | Meaning |
| --- | --- |
| `PROJECT_NAME` | The stack's name, the prefix of every service, and the bundle directory `/tmp/deploy-<PROJECT_NAME>`, which the sudoers entry names |
| `DOCKER_NETWORK` | The overlay network of the services and of every flow run |
| `DEPLOY_USER`, `DEPLOY_UID` | The host user that runs the platform and the app deploys |
| `SWARM_JOB_PREFIX` | The prefix of the short-lived image pull and cleanup services |
| `REGISTRY`, `REGISTRY_USER` | Where app images are pulled from with `APP_PACKAGE_KEY` |
| `*_PATH` | The path of each app on `PLATFORM_HOST_NAME` |

!!! warning "Changing names on a running platform"
    `PROJECT_NAME`, `DOCKER_NETWORK`, `KEYCLOAK_REALM`, `SSO_COOKIE_NAME` and the database names
    identify things that already exist. Changing one creates a new, empty one next to the old.
    Set them once, before the first deploy.

## Extra checks and settings

- `EXTRA_SECRET_VARS_TO_CHECK`: your own secrets for `start.sh` to check. Their defaults are
  looked up in `env/site/platform.env`.
- `APP_DATABASES`: extra databases with owner roles. See
  [an app database](deploying-flows.md#an-app-database).
- `RESTORE_DATABASES`, `DBS_TO_BACKUP`: see [backups](deploying-the-platform.md#backups).

## Upgrading

1. Read the [Release notes]([https://github.com/ImperialCollegeLondon/prefect-swarm-data-platform/blob/main/CHANGELOG.md](https://github.com/ImperialCollegeLondon/prefect-swarm-data-platform/releases)).
2. Check out the new tag in the submodule and commit it.
3. Run your tests (the platform's suite against your overlay, plus your own; see
   [testing](testing.md)), then deploy to a test environment first.
