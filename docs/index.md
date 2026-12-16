# prefect-swarm-data-platform

A self-hosted data science platform for a small team on one or more Linux servers. It is a
[Docker Swarm](https://docs.docker.com/engine/swarm/) stack running these parts:

- [Prefect](https://www.prefect.io/) to orchestrate your data pipelines.
- PostgreSQL with daily backups.
- An HTTPS gateway.
- Keycloak single sign-on in front of every app.
- A web "shell" that puts every app in one browser tab.

Your pipelines live in their own repositories and docker images. Each one deploys its flows into
the platform with one command (see [Deploying your flows](deploying-flows.md)). A site repository
pulls this repository in as a git submodule and adds its own settings, branding, hooks and apps
(see [Customising](customising.md)).

## Key components

```text
             browser / API client / prefect CLI
                          |  https://PLATFORM_HOST_NAME/...
                          v
  +---------------- reverse-proxy (Traefik) ----------------+
  |  auth-headers-strip -> sso (oauth2-proxy) | apikey       |
  +----+-----------+-----------+-----------+-----------+----+
       |           |           |           |           |
   homepage    prefect     pgadmin     keycloak     Files (optional,
   (shell)     (UI + API)                (/auth)    heliopuddle)
                   |
    prefect-background, prefect-worker --> flow run containers (your images)
                   |
          redis, db (Postgres) <-- backup_db, migrate
```

| Service | What it does |
| --- | --- |
| `reverse-proxy` | Traefik v3. It serves every app over HTTPS on one host name, each under its own path (`/pipelines`, `/pgadmin`, `/traefik`, `/auth`, `/files`), with the homepage at `/`. Plain HTTP is redirected to HTTPS. It checks the sign-in of every request through the middlewares below. |
| `keycloak` | The identity provider. It holds the users, the realm roles and the API clients, and it stores its data in Postgres. `kc-admin.sh` configures it on every start (realm, roles, clients, the platform admin user, the login theme). |
| `oauth2-proxy` | The `sso` middleware. Browsers sign in with Keycloak and get a session cookie. API clients can send a Keycloak bearer token. Its sessions are kept in Redis. |
| `apikey-auth` | Optional (`APIKEY_AUTH_ENABLED`). The `apikey` middleware accepts a Keycloak service-account client's `id:secret` as HTTP Basic auth, which is what `PREFECT_API_AUTH_STRING` sends. |
| `homepage` | The shell at `/`: a sidebar with one kept-alive frame per app, and the cards page at `/home/`. The apps it shows come from `config/homepage/apps.json` plus your `apps.d/*.json`. |
| `prefect` | The Prefect server (UI and API, `PREFECT_SERVER_REPLICAS` replicas). Inside the swarm its API is at `http://prefect:4200/api` with no authentication. |
| `prefect-background` | Prefect's background services (scheduler, automations and so on). |
| `prefect-worker` | Docker workers polling the work pool `PREFECT_DEFAULT_WORK_POOL`. Each flow run starts a container from your app's image, on the platform network. |
| `migrate` | A one-shot job that upgrades Prefect's database before the server starts. |
| `redis` | Prefect's messaging broker and the oauth2-proxy session store. |
| `db` | PostgreSQL. It holds the Prefect, Keycloak and Files databases, plus any app databases (`APP_DATABASES`). It is only reachable inside the swarm, unless you set `DB_PUBLISH_PORT`. |
| `backup_db` | Dumps `DBS_TO_BACKUP` on `BACKUP_SCHEDULE` into `POSTGRES_BACKUP_FOLDER_ON_HOST`. Deploys take a backup first, too. |
| `pgadmin_service` | pgAdmin. It signs people in with Keycloak only, and the platform database is registered for every user. |
| `heliopuddle` | Optional "Files" app (`FILES_ENABLED`). [heliopuddle](https://github.com/ImperialCollegeLondon/heliopuddle) is a catalogue of the files in your data stores, with versions and previews. |
| `cronjob`, `gantry` | swarm-cronjob runs gantry every week. Gantry updates services whose image tag has moved and prunes unused images. |

## How a deploy works

1. `deploy/deploy.sh` builds a **bundle** on your machine or CI runner. The bundle holds the
   upstream platform files, then your site's files on top (`OVERLAY_DIR`), and only the settings
   of the environment you are deploying.
2. It copies the bundle over ssh to `/tmp/deploy-<PROJECT_NAME>` on the server and runs the
   **work script** there with sudo. The bundle is always removed afterwards.
3. `install-platform.sh` installs the platform into `PLATFORM_SHARED_STORAGE_ON_HOST/app` and runs
   `start.sh` as the deploy user. `start.sh` runs `docker stack deploy` and configures Keycloak,
   pgAdmin and Prefect.
4. `install-app.sh <app>` runs your app's one-shot **deploy container**, which registers its flows
   with Prefect. The container only gets the shared settings and that app's own settings, never
   the platform's secrets.

## Where next

- [Quick start](quick-start.md): run it on one machine.
- [Deploying the platform](deploying-the-platform.md): set up servers and deploy from CI.
- [Deploying your flows](deploying-flows.md): package a pipeline and deploy it (with the example app).
- [Customising](customising.md): a site repository's settings, branding, hooks, apps and add-ons.
- [Configuration reference](configuration.md): every setting.
- [Authentication and security](security.md): roles, API keys, and what to be aware of.
- [Testing](testing.md): the docker-in-docker deploy tests.

## Licence

Released under the [BSD 3-Clause licence](https://github.com/ImperialCollegeLondon/prefect-swarm-data-platform/blob/main/LICENSE).
Copyright © 2026 - 2027, Imperial College, London. All rights reserved.
