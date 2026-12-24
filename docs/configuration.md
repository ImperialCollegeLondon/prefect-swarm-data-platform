# Configuration reference

This page lists every setting in the platform's settings files, with its default. Override a
setting in your site's `env/site/*.env`, or per environment in `deploy/envs/<env>/*.env` (see
[settings files](customising.md#settings-files)). Settings marked **secret** have an insecure
development default. `start.sh` refuses to use those defaults outside `dev` and `ci`.

## Shared settings (`env/shared.env`)

Every scope loads these, and every app's deploy container gets them. **Never put a secret here.**

| Setting | Default | Meaning |
| --- | --- | --- |
| `PROJECT_NAME` | `swarm-data-platform` | The stack name and the prefix of every service (`<PROJECT_NAME>_prefect`). It is also part of the bundle directory `/tmp/deploy-<PROJECT_NAME>`, which the deploy account's sudoers entry names. |
| `DOCKER_NETWORK` | `swarm-data-platform` | The overlay network every service and every flow run joins |
| `PLATFORM_HOST_NAME` | `platform.docker.localhost` | The one host name every app is served on, over HTTPS |
| `PREFECT_PATH` | `/pipelines` | Path of Data pipelines (Prefect). The API is at `<path>/api`. |
| `PGADMIN_PATH` | `/pgadmin` | Path of Database admin (pgAdmin) |
| `PROXY_PATH` | `/traefik` | Path of Web admin (the Traefik dashboard at `<path>/dashboard/`) |
| `KEYCLOAK_PATH` | `/auth` | Path of Keycloak (sign-in pages, User admin) |
| `FILES_PATH` | `/files` | Path of Files (heliopuddle), when enabled |
| `PREFECT_IMAGE_TAG` | `3.9.3-python3.14` | The `prefecthq/prefect` image tag of the server, workers and tools. Build app images from the same Prefect version. |
| `PREFECT_PORT` | `4200` | The Prefect server's port inside the swarm |
| `PREFECT_DEFAULT_WORK_POOL` | `default-pool` | The docker work pool `start.sh` creates and the workers poll. Apps deploy their flows into it. |
| `DEPLOY_USER` | `appuser` | The host user (in the `docker` group) that runs `start.sh` and stage 2 of app deploys. Created if missing. |
| `DEPLOY_UID` | `5678` | Its uid |
| `REGISTRY` | `ghcr.io` | The registry app images are pulled from when an app has an `APP_PACKAGE_KEY` |
| `REGISTRY_USER` | `deploy` | The user name to log in to `REGISTRY` with |
| `STALE_CONTAINER_HOURS` | `24` | Containers of an app's image that have run longer than this are stopped before the app is redeployed |
| `SWARM_JOB_PREFIX` | `platform` | Prefix of the short-lived services that pull, verify and clean up images on every node |
| `SWARM_PULL_TIMEOUT` | `1800` | Seconds to wait for every node to pull an app's images. Large images (for example with MATLAB) need a long time on a slow link. Running out of time fails the deploy. After the pull, and again at the end of an app deploy, every node is checked to hold every image. |
| `SKIP_BACKUP` | `0` | `1` skips the database backup before platform and app deploys |

### Derived (`env/shared.variables.env`)

| Setting | Value | Meaning |
| --- | --- | --- |
| `PREFECT_INTERNAL_API_URL` | `http://prefect:${PREFECT_PORT}/api` | The Prefect API inside the swarm. App deploy containers get it as `PREFECT_API_URL`. |

## Platform settings (`env/platform.env`)

Loaded by `start.sh`, `stop.sh`, `keycloak.sh`, `install-platform.sh` and the pre-deploy backup.
App deploy containers never get these.

### Swarm, stack and storage

| Setting | Default | Meaning |
| --- | --- | --- |
| `SWARM_NODES` | `localhost` | Comma separated swarm node names. The node `install-platform.sh` runs on is labelled `primary=true` (database, Redis, pgAdmin and Files run there), and the label is removed from the others. `localhost` means the current node. |
| `EXTRA_COMPOSE_FILES` | (empty) | Extra compose files (space separated, relative to the bundle) merged after the platform's. See [compose overlays](customising.md#feature-flags-and-compose-overlays). |
| `PULL_IMAGES` | `true` | `false` skips pulling the platform's images before deploying |
| `PLATFORM_SHARED_STORAGE_ON_HOST` | `/srv/swarm-data-platform/platform` | Root folder for everything the platform stores: the installed app, database files, Prefect, pgAdmin and Files data, and the self-signed certificate |

### Postgres, databases and backups

| Setting | Default | Meaning |
| --- | --- | --- |
| `POSTGRES_USER` | `postgres` | Database admin user |
| `POSTGRES_PASSWORD` | `postgres` | **Secret.** Its password |
| `POSTGRES_VERSION` | `18` | Postgres major version. The data folder is `pg<version>`, so changing it starts a new, empty database. |
| `DB_PUBLISH_PORT` | (empty) | Publish Postgres on this host port (`docker-compose.db-port.yml`). Empty: only reachable inside the swarm. |
| `POSTGRES_BACKUP_FOLDER_ON_HOST` | `/srv/swarm-data-platform/backups` | Where backups are written |
| `DBS_TO_BACKUP` | `prefect,keycloak,heliopuddle` | Databases to back up (daily, and before deploys). Missing ones are skipped. |
| `BACKUP_SCHEDULE` | `@daily` | The backup schedule (cron or `@daily`) |
| `BACKUP_TZ` | `UTC` | The time zone of the schedule |
| `RESTORE_DATABASES` | (empty) | Databases to restore from `<backup folder>/last/<db>-latest.sql.gz` when they are empty. Empty: just `PREFECT_DATABASE_NAME`. |
| `APP_DATABASES` | (empty) | Extra databases `start.sh` creates with an owner role, keeping the role's password in step. Space separated `USER_VAR:PASSWORD_VAR:DBNAME_VAR` triples naming variables. See [an app database](deploying-flows.md#an-app-database). |
| `PLATFORM_DATA_FOLDERS` | (empty) | Folders `install-platform.sh` creates if missing: comma separated `path:uid[:gid]`. Existing folders are left alone. |

### Branding

| Setting | Default | Meaning |
| --- | --- | --- |
| `PLATFORM_NAME` | `Data Platform` | Shown in the sidebar, on pgAdmin's sign-in button, and as the self-signed certificate's organisation |
| `PLATFORM_TITLE` | `Data Platform` | The browser tab title |
| `HOMEPAGE_HEADING` | `A home for` | Home page heading |
| `HOMEPAGE_HEADING_HIGHLIGHT` | `your data` | Its highlighted second part |
| `HOMEPAGE_FOOTER` | (empty) | Plain text at the foot of the home page |
| `HOMEPAGE_BACKGROUND` | (empty) | A JPEG behind the home page: a path inside `config/keycloak/themes`. Empty: a plain background. |
| `PLATFORM_VERSION` | (empty) | The deployed version, shown on the home page. Set it from your deploy workflow. Empty: "development mode". |

### Prefect

| Setting | Default | Meaning |
| --- | --- | --- |
| `PREFECT_DATABASE_USER` | `prefect` | Prefect's database user |
| `PREFECT_DATABASE_PASSWORD` | `prefect` | **Secret.** Its password |
| `PREFECT_DATABASE_NAME` | `prefect` | Prefect's database |
| `PREFECT_REQUIRED_ROLE` | `prefect-user` | Realm role needed to use Prefect (UI and API) |
| `PREFECT_SERVER_REPLICAS` | `2` | Prefect server replicas |
| `PREFECT_SERVER_MAX_REPLICAS_PER_NODE` | `1` | Their maximum per node |
| `PREFECT_WORKER_REPLICAS` | `3` | Worker replicas (each runs a main and a low-priority worker) |
| `PREFECT_WORKER_MAX_REPLICAS_PER_NODE` | `1` | Their maximum per node |
| `PREFECT_SERVER_SERVICES_REPLICAS` | `1` | `prefect-background` replicas |
| `PREFECT_SERVER_SERVICES_MAX_REPLICAS_PER_NODE` | `1` | Their maximum per node |
| `PREFECT_WORKER_FLOW_LIMIT` | `5` | Concurrent flow runs per main worker (queues `default`, `high-priority`, `low-small`) |
| `PREFECT_WORKER_FLOW_LIMIT_LOW` | `1` | Concurrent flow runs per low-priority worker (queue `low-big`) |

### Reverse proxy and TLS

| Setting | Default | Meaning |
| --- | --- | --- |
| `PROXY_REQUIRED_ROLE` | `platform-admin` | Realm role needed for the Traefik dashboard |
| `TLS_CERT_FILE` | (empty) | Path on every manager node to your PEM certificate (full chain). Empty, with `TLS_KEY_FILE`: a self-signed certificate. See [TLS](deploying-the-platform.md#tls). |
| `TLS_KEY_FILE` | (empty) | Path to its unencrypted private key |

### Keycloak

| Setting | Default | Meaning |
| --- | --- | --- |
| `KEYCLOAK_IMAGE_TAG` | `latest` | `quay.io/keycloak/keycloak` tag |
| `KEYCLOAK_REALM` | `platform` | The realm of the platform's users, roles and clients |
| `KEYCLOAK_ADMIN_USER` | `admin` | Master realm admin. Only used when Keycloak first starts with an empty database. |
| `KEYCLOAK_ADMIN_PASSWORD` | `admin` | **Secret.** Its first password. Change it in Keycloak afterwards. |
| `KEYCLOAK_DATABASE_USER` | `keycloak` | Keycloak's database user |
| `KEYCLOAK_DATABASE_PASSWORD` | `keycloak` | **Secret.** Its password |
| `KEYCLOAK_DATABASE_NAME` | `keycloak` | Keycloak's database (created by `start.sh`) |
| `KEYCLOAK_REALM_DISPLAY_NAME` | `Data Platform` | The heading of the sign-in page |
| `KEYCLOAK_LOGIN_THEME` | `platform` | Sign-in page theme: a folder in `config/keycloak/themes` |
| `KEYCLOAK_SSO_SESSION_MAX` | `604800` | Longest sign-in, in seconds (7 days) |
| `KEYCLOAK_SSO_SESSION_IDLE` | `259200` | A sign-in unused this long ends (3 days) |
| `KEYCLOAK_REALM_ROLES` | `prefect-user,pgadmin-user,platform-admin,keycloak-admin` | Realm roles that are always created |
| `KEYCLOAK_ADMIN_REQUIRED_ROLE` | `keycloak-admin` | Realm role for User admin. It includes Keycloak's `realm-admin`. |
| `PLATFORM_ADMIN_USER` | `admin` | Realm user with every platform role, created always |
| `PLATFORM_ADMIN_PASSWORD` | `admin` | **Secret.** Its first password |
| `PLATFORM_ADMIN_EMAIL` | `admin@platform.local` | Its email (pgAdmin knows people by email) |
| `KEYCLOAK_INITIAL_USER` | (empty) | An optional extra realm user, created if missing (handy for test environments) |
| `KEYCLOAK_INITIAL_USER_PASSWORD` | (empty) | Its password (only set when created) |
| `KEYCLOAK_INITIAL_USER_ROLES` | `prefect-user,pgadmin-user,platform-admin` | Its roles |
| `KEYCLOAK_PASSTHROUGH_VARS` | (empty) | More variables (space separated names) `keycloak.sh` passes to `kc-admin.sh` and your `hooks/keycloak.sh` |

### Single sign-on and API keys

| Setting | Default | Meaning |
| --- | --- | --- |
| `OAUTH2_PROXY_IMAGE_TAG` | `latest-alpine` | `quay.io/oauth2-proxy/oauth2-proxy` tag (alpine: its health check needs `wget`) |
| `SSO_CLIENT_ID` | `platform-sso` | oauth2-proxy's Keycloak client |
| `SSO_CLIENT_SECRET` | `dev-only-sso-client-secret` | **Secret.** Its secret, set on the client by `kc-admin.sh` |
| `SSO_COOKIE_SECRET` | `dev-only-cookie-secret-32-chars!` | **Secret.** Encrypts the session cookie: exactly 16, 24 or 32 characters (`openssl rand -hex 16`) |
| `SSO_COOKIE_NAME` | `_platform_auth` | The session cookie's name |
| `SSO_COOKIE_EXPIRE` | `168h` | The cookie's lifetime: at least `KEYCLOAK_SSO_SESSION_MAX` |
| `SSO_EXTRA_HOSTS` | (empty) | Comma separated host names of other apps behind the `sso` middleware |
| `APIKEY_AUTH_ENABLED` | `false` | `true` deploys `apikey-auth` and accepts API keys (Basic auth) |
| `APIKEY_AUTH_PYTHON_TAG` | `3.14-alpine` | The `python` image tag `apikey-auth` and the homepage run on |

### pgAdmin

| Setting | Default | Meaning |
| --- | --- | --- |
| `PGADMIN_REQUIRED_ROLE` | `pgadmin-user` | Realm role needed to sign in to pgAdmin |
| `PGADMIN_SSO_CLIENT_ID` | `pgadmin` | pgAdmin's Keycloak client |
| `PGADMIN_SSO_CLIENT_SECRET` | `dev-only-pgadmin-client-secret` | **Secret.** Its secret |
| `PGADMIN_SERVER_NAME` | `Platform database` | The platform database's name in every pgAdmin user's server list |

### Files (heliopuddle)

| Setting | Default | Meaning |
| --- | --- | --- |
| `FILES_ENABLED` | `false` | `true` deploys Files (`docker-compose.files.yml`) at `FILES_PATH` |
| `HELIOPUDDLE_IMAGE` | `docker.io/heliopuddle/heliopuddle` | The heliopuddle image |
| `HELIOPUDDLE_IMAGE_TAG` | `0.3.1` | Its tag |
| `FILES_REALM_ROLES` | `hp-reader,hp-writer,hp-deleter,hp-operator,hp-client-storage-read-write,hp-admin` | Realm roles heliopuddle authorises by, created when Files is enabled. Each can be scoped to a project as `<role>:<project>`. |
| `FILES_REQUIRED_ROLE` | `hp-*` | Role(s) that unlock Files on the home page. A trailing `*` matches by prefix. |
| `HELIOPUDDLE_DATABASE_USER` | `heliopuddle` | Its database user |
| `HELIOPUDDLE_DATABASE_PASSWORD` | `heliopuddle` | **Secret.** Its password |
| `HELIOPUDDLE_DATABASE_NAME` | `heliopuddle` | Its database (created by `start.sh` when Files is enabled) |
| `HELIOPUDDLE_SSO_CLIENT_ID` | `heliopuddle` | Its Keycloak client |
| `HELIOPUDDLE_SSO_CLIENT_SECRET` | `dev-only-heliopuddle-client-secret` | **Secret.** Its secret |
| `HELIOPUDDLE_AUTH_SECRET_KEY` | `dev-only-heliopuddle-session-signing-key` | **Secret.** Signs its session cookie: at least 32 characters (`openssl rand -hex 32`) |
| `HELIOPUDDLE_RUN_AS` | `5678:5678` | uid:gid heliopuddle runs as: the owner of the data stores it changes |
| `FILES_ALLOWED_LOCAL_ROOTS` | `/datastores` | The only folders (in the container, comma separated) heliopuddle may serve. Mount your data stores under them. |

### Secrets check

| Setting | Default | Meaning |
| --- | --- | --- |
| `SECRET_VARS_TO_CHECK` | every **secret** above | Settings `start.sh` checks for their development default outside `dev` and `ci` |
| `EXTRA_SECRET_VARS_TO_CHECK` | (empty) | Your own secrets to check too (defaults looked up in `env/site/platform.env`) |
| `ALLOW_DEFAULT_SECRETS` | `false` | `true` only warns instead of failing. Never set it for a reachable server. |

### CPU reservations and limits

Every service has a CPU reservation (`*_RESERVED_CPUS`, default `0`) and limit (`*_LIMIT_CPUS`,
default `1.0`, or `0.25`/`0.5` for the small ones). The defaults fit a small dev or CI machine.
Tune them for production; see `deploy/envs/example-production/platform.env`.

| Service | Reservation | Limit |
| --- | --- | --- |
| reverse-proxy | `REVERSE_PROXY_RESERVED_CPUS` | `REVERSE_PROXY_LIMIT_CPUS` |
| homepage | `HOMEPAGE_RESERVED_CPUS` | `HOMEPAGE_LIMIT_CPUS` (0.25) |
| keycloak | `KEYCLOAK_RESERVED_CPUS` | `KEYCLOAK_LIMIT_CPUS` |
| oauth2-proxy | `OAUTH2_PROXY_RESERVED_CPUS` | `OAUTH2_PROXY_LIMIT_CPUS` (0.5) |
| apikey-auth | `APIKEY_AUTH_RESERVED_CPUS` | `APIKEY_AUTH_LIMIT_CPUS` (0.5) |
| db | `DB_RESERVED_CPUS` | `DB_LIMIT_CPUS` |
| pgadmin_service | `PGADMIN_RESERVED_CPUS` | `PGADMIN_LIMIT_CPUS` |
| backup_db | `BACKUP_DB_RESERVED_CPUS` | `BACKUP_DB_LIMIT_CPUS` |
| redis | `REDIS_RESERVED_CPUS` | `REDIS_LIMIT_CPUS` |
| migrate | `MIGRATE_RESERVED_CPUS` | `MIGRATE_LIMIT_CPUS` |
| prefect | `PREFECT_RESERVED_CPUS` | `PREFECT_LIMIT_CPUS` |
| prefect-background | `PREFECT_BACKGROUND_RESERVED_CPUS` | `PREFECT_BACKGROUND_LIMIT_CPUS` |
| prefect-worker | `PREFECT_WORKER_RESERVED_CPUS` | `PREFECT_WORKER_LIMIT_CPUS` |
| gantry | | `GANTRY_LIMIT_CPUS` |
| cronjob | | `CRONJOB_LIMIT_CPUS` |
| heliopuddle | `HELIOPUDDLE_RESERVED_CPUS` | `HELIOPUDDLE_LIMIT_CPUS` |

### Derived (`env/platform.variables.env`)

These are computed from the settings above. Do not set them directly. Override what they are
built from, or add `env/site/platform.variables.env`.

| Setting | Value |
| --- | --- |
| `HOSTNAME` | this server's host name |
| `APP_DIR` | `${PLATFORM_SHARED_STORAGE_ON_HOST}/app`, the installed platform |
| `PREFECT_DATA_VOLUME_ON_HOST`, `POSTGRES_DATA_VOLUME_ON_HOST`, `PGADMIN_DATA_VOLUME_ON_HOST`, `HELIOPUDDLE_DATA_VOLUME_ON_HOST` | data folders under `PLATFORM_SHARED_STORAGE_ON_HOST` |
| `POSTGRES_CONFIG_VOLUME_ON_HOST`, `TRAEFIK_CONFIG_VOLUME_ON_HOST`, `APIKEY_AUTH_CONFIG_VOLUME_ON_HOST`, `PGADMIN_CONFIG_VOLUME_ON_HOST`, `HOMEPAGE_CONFIG_VOLUME_ON_HOST`, `KEYCLOAK_THEMES_VOLUME_ON_HOST`, `HELIOPUDDLE_CONFIG_VOLUME_ON_HOST` | config folders under `APP_DIR/config` |
| `TLS_SELF_SIGNED_DIR` | `${PLATFORM_SHARED_STORAGE_ON_HOST}/certs` |
| `SSO_PROTECTED_HOSTS`, `TLS_HOST_NAMES` | `PLATFORM_HOST_NAME` plus `SSO_EXTRA_HOSTS` |
| `HOMEPAGE_PUBLIC_URL`, `PREFECT_PUBLIC_URL`, `PGADMIN_PUBLIC_URL`, `PROXY_DASHBOARD_URL`, `FILES_PUBLIC_URL`, `KEYCLOAK_PUBLIC_URL` | the public URLs of the apps |
| `KEYCLOAK_INTERNAL_URL` | `http://keycloak:8080${KEYCLOAK_PATH}`, Keycloak inside the swarm |
| `KEYCLOAK_USER_ADMIN_URL`, `KEYCLOAK_MASTER_ADMIN_URL`, `KEYCLOAK_ACCOUNT_URL` | the realm's admin console, the master realm's, and the account page |
| `SSO_AUTH_RESPONSE_HEADERS` | the identity headers passed to apps |
| `DB_SERVICE_NAME` | `${PROJECT_NAME}_db` |
| `EXPECTED_DB_TAG`, `POSTGRES_IMAGE_AND_TAG` | the Postgres image (`postgres:<version>-alpine`) |

## App settings (`apps/<app>/app.env`)

The settings of [an app](deploying-flows.md#3-the-settings-appsname), shown with the example
app's values. The `APP_*` settings control the deploy and are not passed to the deploy
container. Everything else in these files is passed.

| Setting | Example (`apps/hello`) | Meaning |
| --- | --- | --- |
| `APP_IMAGE` | `hello-pipeline` | The image of the deploy container and the flow runs |
| `APP_IMAGE_TAG` | `latest` | Its tag. `local-dev`: built on the server, never pulled. |
| `APP_EXTRA_IMAGES` | (empty) | More images the flows use (space separated `image:tag`) |
| `APP_PACKAGE_KEY` | (empty) | **Secret.** Registry token to pull private images with |
| `APP_DEPLOY_COMMAND` | `python -m hello_pipeline.deploy` | Registers the flows. Must exit non-zero on failure. |
| `APP_DEPLOY_SHELL` | `/bin/sh` | The shell running the command (`-c`) |
| `APP_DEPLOY_VOLUMES` | (empty) | Volumes of the deploy container (comma separated `docker -v` values) |
| `APP_DATA_FOLDERS` | `${HELLO_DATA_FOLDER}` | Folders stage 1 creates (comma separated `path[:owner]`) |
| `APP_RUN_USER` | (empty) | Optional host user owning the data folders |
| `APP_RUN_UID` | (empty) | Its uid |
| `APP_DEPLOY_ENV_EXCLUDE` | (empty) | Settings of these files not to pass to the deploy container |

The example app's own settings, read by `hello_pipeline.deploy`:

| Setting | Default | Meaning |
| --- | --- | --- |
| `HELLO_DATA_FOLDER` | `/srv/swarm-data-platform/hello-data` | Its data store on the server, mounted at `/data` in every flow run |
| `HELLO_CRON_WRITE_TO_STORE` | (empty) | Optional cron schedule of `write-to-store` |
| `HELLO_CRON_DB_SUMMARY` | (empty) | Optional cron schedule of `db-summary` |
| `HELLO_DATABASE_USER` | `hello` | Its database user (the same as in the platform's `APP_DATABASES`) |
| `HELLO_DATABASE_NAME` | `hello` | Its database |
| `HELLO_DATABASE_PASSWORD` | (empty) | **Secret.** The password, saved in the `hello-db` block |
| `HELLO_IMAGE`, `HELLO_IMAGE_TAG` | from `APP_IMAGE`, `APP_IMAGE_TAG` | (derived, `app.variables.env`) the image the deployments run |
| `HELLO_VOLUMES` | `${HELLO_DATA_FOLDER}:/data` | (derived) the flow runs' volumes |

## Script settings

These are set in the environment of a single command, not in a settings file:

| Setting | Used by | Meaning |
| --- | --- | --- |
| `ENV_NAME` | `start.sh`, `stop.sh`, `keycloak.sh` | The environment (default `dev`; an installed copy defaults to the environment it was installed for) |
| `START_TYPE` | `start.sh` | `full` (default), `db` (only the database), or `config` (print the merged stack and change nothing) |
| `SERVER`, `PORT`, `KEYFILE`, `ENVIRONMENT`, `OVERLAY_DIR`, `TMP_DIR`, `USE_SUDO`, `BUNDLE_ONLY` | `deploy/deploy.sh` | See [deploy by hand](deploying-the-platform.md#deploy-by-hand) |
