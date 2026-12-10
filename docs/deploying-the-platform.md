# Deploying the platform

This page covers preparing servers, deploying with `deploy/deploy.sh` (by hand or from CI), TLS,
backups and restores. For a single machine, the [quick start](quick-start.md) is shorter.

## Servers

You need one or more Linux servers with Docker Engine, in one swarm:

```bash
docker swarm init                                   # on the first (manager) node
docker swarm join --token <token> <manager-ip>:2377 # on each other node
```

Swarm needs these ports open between the nodes:

- 2377/tcp (cluster management)
- 7946/tcp and 7946/udp (node discovery)
- 4789/udp (overlay network traffic)

Set `SWARM_NODES` to the node names, as `docker node ls` shows them. `install-platform.sh` labels
the node it runs on `primary=true`. The database, Redis, pgAdmin and Files are placed on that
node, because their data lives in folders on it.

The other services may run on any node, and some of them also mount folders under
`PLATFORM_SHARED_STORAGE_ON_HOST`: Traefik, Keycloak (the login theme), the homepage and the
Prefect server (configuration, and the server's own files). With more than one node,
`PLATFORM_SHARED_STORAGE_ON_HOST` must be storage that every node mounts at the same path, such
as an NFS share, or those services fail on the nodes without it.

The Prefect server and worker settings default to several replicas, at most one per node
(`PREFECT_SERVER_REPLICAS=2`, `PREFECT_WORKER_REPLICAS=3`). On fewer nodes the extra replicas
stay pending. Set the replicas to your node count, or set the `*_MAX_REPLICAS_PER_NODE` settings
to `0` (no limit), as the [quick start](quick-start.md) does for one machine.

Each server also needs:

- **An ssh account for deploys** with passwordless sudo for exactly one file, the work script.
  Its path is `/tmp/deploy-<PROJECT_NAME>/work.sh`:

    ```text
    # /etc/sudoers.d/deploy
    deploy ALL=(ALL) NOPASSWD: /tmp/deploy-swarm-data-platform/work.sh
    ```

    If you change `PROJECT_NAME`, change this path too.
- **`rsync`**, on the server and on the machine you deploy from.
- **Room under `PLATFORM_SHARED_STORAGE_ON_HOST`** (default `/srv/swarm-data-platform/platform`)
  and under `POSTGRES_BACKUP_FOLDER_ON_HOST`.

The deploy creates `DEPLOY_USER` (default `appuser`, uid `DEPLOY_UID` 5678) in the `docker`
group. That user runs `start.sh` and the second stage of every app deploy. The ssh account and
`DEPLOY_USER` are different accounts on purpose: the ssh account only needs to run the work
script.

## Environments

An environment is a folder `deploy/envs/<name>/` holding the settings that differ from the
defaults:

- `shared.env`
- `platform.env`
- `apps/<app>.env`

Only that one folder goes into the bundle. See [settings files](customising.md#settings-files)
for how the files layer, and the [configuration reference](configuration.md) for every setting.

At minimum a real environment sets:

- `PLATFORM_HOST_NAME`, the DNS name people use.
- Every secret in `SECRET_VARS_TO_CHECK`. `start.sh` refuses to deploy an environment other than
  `dev` or `ci` while any of them has its development default.
- `PLATFORM_ADMIN_EMAIL`, and `TLS_CERT_FILE`/`TLS_KEY_FILE` for a real certificate.
- CPU reservations and limits for your hardware. `deploy/envs/example-production/platform.env`
  is a starting point.

Keep secrets out of git. A deploy workflow writes them into the environment's files from its
secret store just before deploying (see [from GitHub Actions](#from-github-actions)).

## Deploy by hand

```bash
KEYFILE=~/.ssh/deploy_key SERVER=deploy@server.example.org ENVIRONMENT=production deploy/deploy.sh
```

From a site repository, give its root as the overlay:

```bash
OVERLAY_DIR=. KEYFILE=... SERVER=... ENVIRONMENT=production prefect-swarm-data-platform/deploy/deploy.sh
```

`deploy.sh` runs these steps:

1. Builds the bundle.
2. Checks the ssh connection.
3. Copies the bundle to `/tmp/deploy-<PROJECT_NAME>` (mode 700).
4. Runs `sudo /tmp/deploy-<PROJECT_NAME>/work.sh <ENVIRONMENT>`.
5. Removes the bundle again, even when the deploy fails, because the bundle holds the
   environment's secrets.

`deploy.sh` settings:

| Variable | Default | Meaning |
| --- | --- | --- |
| `SERVER` | `root@localhost` | `user@host` to ssh to |
| `PORT` | `22` | ssh port |
| `KEYFILE` | (none) | ssh private key |
| `ENVIRONMENT` | `dev` | the `deploy/envs/<name>` folder to deploy |
| `OVERLAY_DIR` | (none) | a site's files, copied over the platform's (see [customising](customising.md)) |
| `TMP_DIR` | `/tmp/deploy-<PROJECT_NAME>` | the bundle directory on the server |
| `USE_SUDO` | `true` | `false` runs the work script with `bash` (when the ssh user is root) |
| `BUNDLE_ONLY` | (none) | build the bundle into this local folder and stop (no ssh). `sudo <folder>/work.sh <ENVIRONMENT>` then installs on this machine |

Positional arguments are the work script, a file in `deploy/scripts` or the overlay's
`deploy/scripts` (default `install-platform.sh`), and then its arguments. For example,
`deploy.sh install-app.sh hello` deploys an app.

### What `install-platform.sh` does

Running as root, `install-platform.sh` takes these steps:

1. Loads the platform settings.
2. Creates `DEPLOY_USER`.
3. Archives the previous install, then copies the bundle into `APP_DIR`
   (`PLATFORM_SHARED_STORAGE_ON_HOST/app`). The copy is read-only for the deploy user.
4. Creates the data folders and sets the owners the containers need: Postgres, pgAdmin, Files,
   and `PLATFORM_DATA_FOLDERS`.
5. Runs `hooks/post-install-platform.sh`.
6. Labels the swarm nodes.
7. Backs up the databases, unless `SKIP_BACKUP=1`.
8. [Restores](#restore) empty databases. If the database service is not running yet, it is
   started on its own first (`START_TYPE=db ./start.sh`).
9. Runs `start.sh` as `DEPLOY_USER`.

`start.sh` takes these steps:

1. Checks for default secrets.
2. Checks or creates the TLS certificate.
3. Pulls the images.
4. Runs `hooks/pre-start.sh`.
5. Runs `docker stack deploy` with the selected compose files.
6. Waits for the database and Prefect.
7. Creates the Keycloak, Files and `APP_DATABASES` databases and roles.
8. Configures Keycloak (`keycloak.sh configure`) and pgAdmin.
9. Creates the work pool and the work queues the workers poll.
10. Runs `hooks/post-start.sh`.

To see the exact stack a deploy would run without changing anything, run
`START_TYPE=config ./start.sh` in the app directory. It prints the merged compose file.

## From GitHub Actions

[`examples/github-actions/deploy-platform.yml`](https://github.com/ImperialCollegeLondon/prefect-swarm-data-platform/blob/main/examples/github-actions/deploy-platform.yml)
is a documented example workflow to copy into your site repository. It takes these steps:

1. Checks out the repository with its submodule.
2. Writes the environment's settings from GitHub Environment variables and secrets with
   `deploy/set_env_var.py`. Secrets are passed through `env:`, never written into the script.
3. Installs the ssh key.
4. Runs `deploy.sh`.
5. Removes the key, even when the deploy fails.

`set_env_var.py FILE KEY` sets one variable in a settings file, to the value of the
environment variable `KEY` (`set_env_var.py FILE KEY VALUE` gives the value itself, for
values that are not secret):

- It quotes the value safely, so a value is never executed when the file is sourced.
- It skips empty values, so the defaults apply.
- It never prints a value.

Use the scope file the variable belongs to:

- `deploy/envs/<env>/platform.env` for platform settings.
- `deploy/envs/<env>/apps/<app>.env` for an app's settings.
- `deploy/envs/<env>/shared.env` for settings with no secrets that both need.

## TLS

- **Self-signed (default).** With `TLS_CERT_FILE` and `TLS_KEY_FILE` empty, `start.sh` generates
  a certificate in `PLATFORM_SHARED_STORAGE_ON_HOST/certs`. It covers `PLATFORM_HOST_NAME` and
  `SSO_EXTRA_HOSTS`. Later deploys reuse it, and replace it when it expires or the host names
  change. Prefect clients can trust it with `PREFECT_API_SSL_CERT_FILE=/path/to/tls.crt`.
- **Your own certificate.** Put the PEM certificate (full chain) and its unencrypted key on every
  manager node, and set `TLS_CERT_FILE`/`TLS_KEY_FILE` to their paths. The files may be readable
  by root only.

  Every deploy checks that the files parse, match each other, are in date and cover every host
  name. If any check fails, the deploy stops before anything running is changed. Redeploy after
  renewing the certificate.

## Backups

`backup_db` dumps every database in `DBS_TO_BACKUP` into `POSTGRES_BACKUP_FOLDER_ON_HOST`:

- On `BACKUP_SCHEDULE`, in the `BACKUP_TZ` time zone.
- Before every platform and app deploy, unless `SKIP_BACKUP=1`.

The folder keeps daily, weekly and monthly copies, plus `last/<db>-latest.sql.gz`. A database
that does not exist yet is skipped.

Add your app databases to `DBS_TO_BACKUP`. Copy the backup folder off the server: a backup on
the same disk does not protect you from losing that disk.

## Restore

`install-platform.sh` restores each database in `RESTORE_DATABASES` (default: the Prefect
database) from `POSTGRES_BACKUP_FOLDER_ON_HOST/last/<db>-latest.sql.gz`. It only restores a
database that is empty. To move the platform to a new server:

1. Copy the backup folder across.
2. List the databases in `RESTORE_DATABASES`.
3. Deploy.

Keycloak's database holds your users and clients, so include it.

## Stopping

```bash
# the installed app folder can only be opened by the deploy user, so run the script by its path
sudo -u appuser ENV_NAME=production $PLATFORM_SHARED_STORAGE_ON_HOST/app/stop.sh
```

`stop.sh` removes the stack. The data folders, databases and backups are kept.
