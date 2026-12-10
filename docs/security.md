# Authentication and security

## Signing in

Keycloak is the only identity provider. Every public endpoint goes through Traefik over HTTPS.
For each request, Traefik first removes any identity headers the client sent
(`auth-headers-strip`), then checks the sign-in:

- **Browsers** sign in on Keycloak's page and get the `SSO_COOKIE_NAME` session cookie
  (oauth2-proxy, the `sso` middleware). A sign-in lasts at most `KEYCLOAK_SSO_SESSION_MAX`
  (7 days), and ends early after `KEYCLOAK_SSO_SESSION_IDLE` (3 days) unused. oauth2-proxy
  checks the session with Keycloak every 5 minutes, so a disabled user loses access within
  about 5 minutes.
- **pgAdmin and Files** sign people in themselves with their own Keycloak clients. They are
  silent when the user is already signed in to the platform.
- **The shell** notices when a sign-in ends. It renews it in a hidden frame while the Keycloak
  session is still alive, and otherwise asks the user to sign in again in a popup.

| App | Path | Needs realm role |
| --- | --- | --- |
| Shell and home page | `/`, `/home/` | any realm user |
| Data pipelines (Prefect UI and API) | `PREFECT_PATH` (`/pipelines`, API at `/pipelines/api`) | `PREFECT_REQUIRED_ROLE` (`prefect-user`) |
| Files | `FILES_PATH` (`/files`) | any `hp-*` role, checked per project by heliopuddle |
| Database admin (pgAdmin) | `PGADMIN_PATH` (`/pgadmin`) | `PGADMIN_REQUIRED_ROLE` (`pgadmin-user`) |
| Web admin (Traefik dashboard) | `PROXY_PATH/dashboard/` | `PROXY_REQUIRED_ROLE` (`platform-admin`) |
| User admin (Keycloak, the platform realm) | `KEYCLOAK_PATH/admin/<realm>/console/` | `KEYCLOAK_ADMIN_REQUIRED_ROLE` (`keycloak-admin`, includes `realm-admin`) |
| Keycloak master realm | `KEYCLOAK_PATH/admin/master/console/` | a master realm account (`KEYCLOAK_ADMIN_USER`) |

The **platform admin** (`PLATFORM_ADMIN_USER`) is always created with every role. It is also a
pgAdmin Administrator. Sign in as it to add everyone else. Its password
(`PLATFORM_ADMIN_PASSWORD`) and the master realm admin's (`KEYCLOAK_ADMIN_PASSWORD`) are only set
when those accounts are first created, so change them in Keycloak afterwards.

## Programmatic access to the Prefect API

1. **Bearer tokens**, the preferred way. Get any access token of the realm, for example with the
   client credentials grant at
   `https://PLATFORM_HOST_NAME/auth/realms/<realm>/protocol/openid-connect/token`. Send it as
   `Authorization: Bearer <token>`; for Prefect, set `PREFECT_API_KEY=<token>`. Tokens are short
   lived.
2. **API keys**, off by default (`APIKEY_AUTH_ENABLED=true` turns them on). An API key is a
   Keycloak service-account client. Its id and secret are sent as HTTP Basic auth:

    ```bash
    app=$PLATFORM_SHARED_STORAGE_ON_HOST/app     # only the deploy user can open it
    sudo -u appuser $app/keycloak.sh create-api-client my-ci-runner prefect-user   # prints the secret
    sudo -u appuser $app/keycloak.sh delete-api-client my-ci-runner                # revokes it

    export PREFECT_API_URL=https://$PLATFORM_HOST_NAME/pipelines/api
    export PREFECT_API_AUTH_STRING="my-ci-runner:<secret>"
    prefect work-pool ls
    ```

    Running `create-api-client` again rotates the secret. Disabling the client in Keycloak
    revokes the key within a minute.
3. **Inside the swarm**, containers on the platform network use `http://prefect:4200/api`
   directly, with no sign-in. Flow runs and app deploy containers work this way.

An unauthenticated request gets `401`. An authenticated one without the role gets `403`.

## Putting another app behind single sign-on

A service on the platform network can reuse the platform's middlewares and do no
authentication of its own. Traefik passes these headers to it:

| Header | Value |
| --- | --- |
| `X-Auth-Request-User` | the Keycloak user id (`sub`) |
| `X-Auth-Request-Preferred-Username` | the username (`service-account-<client>` for API keys) |
| `X-Auth-Request-Email` | the email |
| `X-Auth-Request-Groups` | the roles, comma separated, as `role:<realm role>` and `role:<client>:<client role>` |

```yaml
    deploy:
      labels:
        - traefik.enable=true
        - traefik.swarm.network=${DOCKER_NETWORK}
        - traefik.http.services.myapp.loadbalancer.server.port=8000
        - traefik.http.routers.myapp.rule=Host(`${PLATFORM_HOST_NAME}`) && PathPrefix(`/myapp`)
        - traefik.http.routers.myapp.entrypoints=websecure
        - traefik.http.routers.myapp.middlewares=auth-headers-strip,sso
        # optional, API keys (only when APIKEY_AUTH_ENABLED=true); the secret is not passed on
        - traefik.http.routers.myapp-apikey.rule=Host(`${PLATFORM_HOST_NAME}`) && PathPrefix(`/myapp`) && HeaderRegexp(`Authorization`, `^[Bb]asic `)
        - traefik.http.routers.myapp-apikey.entrypoints=websecure
        - traefik.http.routers.myapp-apikey.middlewares=auth-headers-strip,apikey,drop-authorization
```

`sso` and `apikey` let in any realm identity. To require a role, define middlewares of your own,
modelled on `prefect-sso` and `prefect-apikey`, with `?allowed_groups=role:<role>` (oauth2-proxy)
and `?allowed_roles=<role>` (apikey-auth) on the forwardAuth address. Always keep
`auth-headers-strip` first.

If an app sends browsers to `/api/`-style paths, add those paths to `OAUTH2_PROXY_API_ROUTES` in
an overlay. They then get a `401` instead of a sign-in redirect.

An app on a host name of its own must be in `SSO_EXTRA_HOSTS`. Keycloak then accepts its
sign-in callback, and the TLS certificate is checked for that host. `/oauth2/` paths on every
host are reserved for the sign-in flow. Every app shares one browser origin, so apps can in
principle reach each other's pages within a session. Only put apps you trust on the platform
host.

## Secrets

- **Development defaults.** Every platform secret has one in `env/platform.env`. `start.sh`
  refuses to deploy any environment other than `dev` or `ci` while one is still in use. The
  secrets checked are those in `SECRET_VARS_TO_CHECK`, plus your `EXTRA_SECRET_VARS_TO_CHECK`.
  `ALLOW_DEFAULT_SECRETS=true` overrides the check; never set it for a reachable server.
- **The bundle** holds the environment's secrets. It is readable by its owner only, on your
  machine and on the server. It is removed after every deploy, even a failed one. The installed
  copy in `APP_DIR` is readable by `DEPLOY_USER` only. Each platform deploy archives the
  previous `APP_DIR`, settings included, to a new `/tmp/<PROJECT_NAME>-<date>-...` folder only
  root can read; remove old ones (or let the server's `/tmp` cleanup do it).
- **App deploy containers get no platform secret.** They get only the shared settings and their
  own app's settings (see
  [the deploy container's environment](deploying-flows.md#the-deploy-containers-environment)).
  Flow runs get only their deployment's job variables, so keep secrets in Prefect blocks.
- **Never on a command line.** Passwords go to containers by name (`-e NAME`) or in env files.
  Registry tokens are passed with `--password-stdin`, and as swarm secrets for the services that
  pull images on every node. Database passwords go to `psql` through `\getenv`. Keycloak's
  admin CLI gets the admin password through `KC_CLI_PASSWORD`, and client secrets and user
  passwords as JSON on stdin.
- **Deploy workflows** should pass secrets to steps through `env:`, never `${{ secrets.X }}`
  inline in a script, and write them with `deploy/set_env_var.py FILE NAME`, which reads the
  value from the environment variable `NAME`, so it is never on a command line. That script
  never prints a value and quotes it so it is never executed. The examples in `examples/github-actions` do this.

## Things to be aware of

- **Deploying is root.** The ssh account's sudo rule runs the bundle's work script as root, and
  stage 1 of an app deploy sources the app's settings as root. So anyone who can change what
  goes into a bundle can run anything as root on the servers: your site's `hooks/`,
  `deploy/scripts`, settings files (including an app's `APP_DEPLOY_VOLUMES`, which could mount
  the platform's settings or the Docker socket into the deploy container), and the deploy
  workflow itself. Protect the site repository, its deploy workflows and their GitHub
  Environments accordingly. "App deploy containers get no platform secret" holds for what the
  platform passes them, not against a site that mounts more in.
- **Secrets in service definitions.** Platform secrets are in the swarm services' environment,
  so `docker service inspect` shows them. Anyone in the `docker` group is effectively root
  anyway, so give that group to nobody who should not see them.
- **Registry logins stay.** `docker login` as `DEPLOY_USER` leaves the registry token in that
  user's `~/.docker/config.json` between deploys, readable only by it (and root).

- **The Docker socket** is mounted into `reverse-proxy` (Traefik reads service labels),
  `prefect-worker` (it starts flow run containers), `gantry` and `cronjob`. Anyone who controls
  one of these containers controls the host's Docker. That includes anyone who can deploy a
  flow, because a flow's image and job variables decide what the worker starts. Only give
  `prefect-user` to people you would trust with the servers.
- **Automatic updates.** Every Wednesday at 00:07 UTC, gantry updates services whose image tag points
  at a new image, and watchtower updates containers labelled for it. Several images use moving
  tags (`latest`, `KEYCLOAK_IMAGE_TAG=latest`, `OAUTH2_PROXY_IMAGE_TAG=latest-alpine`,
  pgAdmin, swarm-cronjob). Pin them in your settings, or with an overlay, if you need repeatable
  deploys.
- **Traefik's API** runs with `--api.insecure=true` on its internal port only. The dashboard is
  published through the `PROXY_REQUIRED_ROLE` check.
- **Postgres** is only reachable inside the swarm, unless you set `DB_PUBLISH_PORT`. If you do,
  firewall that port.
- **Inside the swarm there is no authentication** for Prefect (`http://prefect:4200/api`) or
  Redis. Every container on the platform network, including every flow run, can use them.
