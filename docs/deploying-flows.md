# Deploying your flows

A pipeline is an **app**: a docker image holding your Prefect flows, plus a folder
`apps/<name>/` of settings. `install-app.sh <name>` deploys it: it runs the image once as a
**deploy container** that registers the flows with the platform's Prefect, then exits. The flow
runs later use the same image, started by the platform's docker workers.

The example app, [`examples/hello-pipeline`](https://github.com/ImperialCollegeLondon/prefect-swarm-data-platform/tree/main/examples/hello-pipeline)
with its settings in `apps/hello`, shows every part. It has two flows:

- `write-to-store` writes a file into a data folder mounted from the server.
- `db-summary` reads its database credentials from a Prefect block and writes to the app's own
  Postgres database.

## 1. The image

Build it `FROM` the platform's Prefect image (`prefecthq/prefect:<PREFECT_IMAGE_TAG>`), or from
any image with a compatible Prefect installed, and add your code and dependencies:

```dockerfile
ARG PREFECT_IMAGE_TAG=3.9.3-python3.14
FROM prefecthq/prefect:${PREFECT_IMAGE_TAG}
WORKDIR /opt/hello
COPY hello_pipeline /opt/hello/hello_pipeline
ENV PYTHONPATH=/opt/hello
```

Your own CI builds the image and pushes it to a registry. The platform only pulls it. For a
private registry, set `REGISTRY` and `REGISTRY_USER` (shared settings) and the app's
`APP_PACKAGE_KEY` (a read token, kept secret). The tag `local-dev` means "built on the server":
it is never pulled and never cleaned up. The tests and the quick start use it.

## 2. The deploy command

`APP_DEPLOY_COMMAND` runs in the image with `APP_DEPLOY_SHELL -c` (default `/bin/sh`). It must
register every deployment and **exit non-zero if anything failed**, because that is how the
deploy knows it failed. The example's
[`hello_pipeline/deploy.py`](https://github.com/ImperialCollegeLondon/prefect-swarm-data-platform/blob/main/examples/hello-pipeline/hello_pipeline/deploy.py)
runs these steps:

1. Saves the database credentials as the Prefect block `hello-db`:

    ```python
    HelloDatabase(host="db", database=..., username=..., password=...).save("hello-db", overwrite=True)
    ```

2. Builds each deployment with job variables for its flow runs:

    ```python
    job_variables = {
        "image_pull_policy": "IfNotPresent",         # the deploy pulled it on every node
        "networks": [os.environ["DOCKER_NETWORK"]],  # reach prefect, db and the other services
        "volumes": ["/srv/swarm-data-platform/hello-data:/data"],  # from HELLO_VOLUMES
        "env": {"HELLO_DATA_DIR": "/data"},          # never secrets: use blocks
    }
    write_to_store.to_deployment(name="write-to-store", cron=..., job_variables=job_variables)
    ```

3. Deploys everything into the platform's work pool. The image already exists, so there is no
   build or push:

    ```python
    deploy(*deployables, work_pool_name=os.environ["PREFECT_DEFAULT_WORK_POOL"],
           image=image, build=False, push=False)
    ```

    The workers poll four work queues of the pool, which `start.sh` creates: `default`,
    `high-priority` and `low-small` (up to `PREFECT_WORKER_FLOW_LIMIT` runs at a time per
    worker), and `low-big` (`PREFECT_WORKER_FLOW_LIMIT_LOW`, for heavy flows). A deployment
    uses `default` unless it sets `work_queue_name` to one of the others. Runs on any other
    queue are never picked up. The list is in two places, the `prefect-worker` command in
    `docker-compose.yml` and `start.sh`: a site overlay that changes the worker's queues must
    create its extra queues too (a `post-start` hook), because a worker that polls a missing
    queue gets no runs at all.

4. Deletes deployments that earlier releases had and this one does not.
5. Returns 1 unless every deployment was created.

Flows load what they need at run time:

```python
db = await HelloDatabase.aload("hello-db")
engine = create_async_engine(db.url())
```

## 3. The settings: `apps/<name>/`

| File | Holds |
| --- | --- |
| `apps/<name>/app.env` | The `APP_*` deploy settings and the app's own default settings |
| `apps/<name>/app.variables.env` | Optional derived settings, sourced after the environment's overrides |
| `deploy/envs/<env>/apps/<name>.env` | Per-environment overrides and the app's secrets (written by your deploy workflow) |

The deploy settings:

| Setting | Meaning |
| --- | --- |
| `APP_IMAGE`, `APP_IMAGE_TAG` | The image of the deploy container and the flow runs. Tag `local-dev`: built on the server, never pulled. |
| `APP_EXTRA_IMAGES` | More images the flows use (space separated `image:tag`). They are pulled on every node and kept by the cleanup. |
| `APP_PACKAGE_KEY` | Registry token to pull with, as `REGISTRY_USER` from `REGISTRY`. A secret. Leave it empty for public images. |
| `APP_DEPLOY_COMMAND` | Registers the flows. Must exit non-zero on failure. |
| `APP_DEPLOY_SHELL` | The shell that runs it, `/bin/sh` by default. Use `/bin/bash` for bash syntax. |
| `APP_DEPLOY_VOLUMES` | Volumes for the deploy container only (comma separated `docker -v` values). |
| `APP_DATA_FOLDERS` | Folders stage 1 creates if missing (comma separated `path[:owner]`). The owner defaults to `APP_RUN_USER`, else `DEPLOY_USER`. |
| `APP_RUN_USER`, `APP_RUN_UID` | An optional host user that owns the app's data folders, created in stage 1. |
| `APP_DEPLOY_ENV_EXCLUDE` | Settings of the app's files not to pass to the deploy container (space separated). |

## The deploy container's environment

The deploy container gets exactly these variables, and the deploy log lists their names (never
their values):

- every variable set by the **shared** settings files (`env/shared*.env`, the site's and the
  environment's `shared.env`): `PROJECT_NAME`, `DOCKER_NETWORK`, `PREFECT_DEFAULT_WORK_POOL`,
  `REGISTRY`, `PREFECT_INTERNAL_API_URL` and so on;
- every variable set by **the app's** settings files, except the `APP_*` deploy settings and
  `APP_DEPLOY_ENV_EXCLUDE`;
- `ENV_NAME`, the environment's name, and `PREFECT_API_URL`, the platform's internal API
  (`http://prefect:4200/api`, no sign-in needed inside the swarm).

It never gets a **platform** setting: the database admin password, Keycloak, SSO and the other
platform secrets stay with the platform. If your app needs a database, give it its own (next
section) and put its credentials in the app's settings.

The container runs on the platform network with `--env-file`, from a file only the deploy user
can read, which is deleted straight after.

## An app database

1. In the **platform** settings, name the variables that hold the database's user, password and
   name in `APP_DATABASES`. Set those variables too:

    ```bash
    # deploy/envs/production/platform.env
    APP_DATABASES=HELLO_DATABASE_USER:HELLO_DATABASE_PASSWORD:HELLO_DATABASE_NAME
    HELLO_DATABASE_USER=hello
    HELLO_DATABASE_NAME=hello
    HELLO_DATABASE_PASSWORD=...       # from your secret store
    DBS_TO_BACKUP=prefect,keycloak,hello
    ```

    On every start, `start.sh` creates the role and the database if they are missing, and keeps
    the role's password in step with the setting.

2. Give the **app** the same user, name and password in `apps/<name>/app.env` and
   `deploy/envs/<env>/apps/<name>.env`.
3. Save the credentials as a block in your deploy command, and load the block in your flows.
   Inside the swarm the database host is `db`, port 5432.

## Deploy it

```bash
KEYFILE=... SERVER=deploy@server ENVIRONMENT=production deploy/deploy.sh install-app.sh hello
```

`install-app.sh` (on the server, with sudo) runs in two stages.

**Stage 1**, as root:

1. Creates `DEPLOY_USER` and `APP_RUN_USER`.
2. Creates `APP_DATA_FOLDERS`.
3. Runs `hooks/app-<name>-stage1.sh`.
4. Lets `DEPLOY_USER` read the bundle.

**Stage 2**, as `DEPLOY_USER`:

1. Backs up the platform's databases (`SKIP_BACKUP=1` skips this), with the installed
   platform's own settings, found under `PLATFORM_SHARED_STORAGE_ON_HOST`. If the platform is
   installed somewhere other than the default, the app's deploy must set that too, in
   `deploy/envs/<env>/platform.env` (the example workflow does). With no installed platform
   there, the deploy stops.
2. Stops containers of the app's image that have run for more than `STALE_CONTAINER_HOURS`.
3. Pulls the app's images on every swarm node.
4. Runs the deploy container and fails if it fails.
5. Removes older versions of the app's images from every node.
6. Runs `hooks/app-<name>-post-deploy.sh`.

Deploying an app does not restart the platform. Deploy the platform first: it creates the work
pool, and the app's database through `APP_DATABASES`.

## From GitHub Actions

[`examples/github-actions/deploy-app.yml`](https://github.com/ImperialCollegeLondon/prefect-swarm-data-platform/blob/main/examples/github-actions/deploy-app.yml)
is a documented example to copy into your site repository. It takes an image tag as input. It
writes the tag, the app's secrets and the registry token into
`deploy/envs/<env>/apps/<app>.env` with `set_env_var.py`, then runs
`deploy.sh install-app.sh <app>`. Your pipeline repository's CI can trigger it once a release
image is pushed.

## Adding your own app

1. Create `apps/<name>/app.env` in your site repository, copied from `apps/hello/app.env`. Set
   `APP_IMAGE` and `APP_DEPLOY_COMMAND`, and your app's own settings with a prefix of their own.
2. Add the image's data folders and volumes, and its database (above) if it has one.
3. Add the secrets to your deploy workflow.
4. Deploy with `install-app.sh <name>`.

The app names its own settings, so several apps can live side by side. Each one gets only its
own settings in its deploy container.
