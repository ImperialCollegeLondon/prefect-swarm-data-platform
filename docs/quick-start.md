# Quick start

You will run the whole platform on one Linux machine (or WSL2) with Docker, then deploy the
example flows. This takes about 15 minutes, mostly spent pulling images.

You need:

- A recent [Docker Engine]([url](https://docs.docker.com/get-docker/engine/)) (we use 29+) with the Compose plug-in (we use 5.7+) and the built-in [docker swarm mode]([url](https://docs.docker.com/engine/swarm/)) functionality (not to be confused with the older, now retired, docker swarm)
- your user able to run `docker`. `bash`, `rsync`, `sudo` and `python3`.
- About 4 CPUs and 8 GB of memory free.
- A clone of this repository.

## 1. Turn on swarm mode

```bash
docker swarm init          # once; prints a join token for other nodes, which you can ignore
docker node ls             # one node, Leader
```

## 2. Settings for `dev` - the default local developer environment setting

Every environment has a folder of settings, `deploy/envs/<environment>`. Create `dev`, with
settings for a single node and the database of the example app named `HELLO`. `deploy/envs/dev` 
is git-ignored because your local dev environment's settings holds secrets.

```bash
mkdir -p deploy/envs/dev/apps
cat > deploy/envs/dev/platform.env <<'EOF'
# one node: one replica of each Prefect service, and no limit per node
PREFECT_SERVER_REPLICAS=1
PREFECT_WORKER_REPLICAS=1
PREFECT_SERVER_MAX_REPLICAS_PER_NODE=0
PREFECT_WORKER_MAX_REPLICAS_PER_NODE=0
PREFECT_SERVER_SERVICES_MAX_REPLICAS_PER_NODE=0
# the example app's database: start.sh creates it
APP_DATABASES=HELLO_DATABASE_USER:HELLO_DATABASE_PASSWORD:HELLO_DATABASE_NAME
HELLO_DATABASE_USER=hello
HELLO_DATABASE_PASSWORD=hello-dev-password
HELLO_DATABASE_NAME=hello
DBS_TO_BACKUP=prefect,keycloak,hello
EOF
cat > deploy/envs/dev/apps/hello.env <<'EOF'
APP_IMAGE_TAG=local-dev
HELLO_DATABASE_PASSWORD=hello-dev-password
EOF
```

**Specify SWARM_NODES variable** in `platform.env`:
- `SWARM_NODES=docker-desktop` on windows+WSL+docker desktop
- `SWARM_NODES=localhost` on Linux (usually!)
- Or something else - check `docker node ls` shows the node name.

## 3. Install and start the platform

`deploy.sh` normally copies a bundle to a server over ssh. On your own machine, build the bundle
into a new folder and run its work script yourself:

```bash
BUNDLE_ONLY=/tmp/platform-bundle ENVIRONMENT=dev deploy/deploy.sh
sudo /tmp/platform-bundle/work.sh dev
rm -rf /tmp/platform-bundle       # it holds the environment's settings
```

`work.sh` (`install-platform.sh`) does these steps:

1. Creates the deploy user `appuser`.
2. Installs the platform in `/srv/swarm-data-platform/platform/app`.
3. Labels this node `primary=true`.
4. Runs `start.sh` as `appuser`.

The first run pulls a few GB of images and takes several minutes. It is done when it prints
`The platform should be available at https://platform.docker.localhost/`.

The `dev` environment uses the insecure development secrets from `env/platform.env`, such as
`admin`/`admin`. Never expose it to a network. Any other environment refuses to start with them.

## 4. Sign in

Open <https://platform.docker.localhost/>. `*.localhost` names resolve to your own machine in
most browsers. Accept the self-signed certificate warning, then sign in as `admin`, password
`admin`.

That is the platform admin. It has every role, so you see every app in the sidebar:

- Data pipelines (Prefect)
- Database admin (pgAdmin)
- Web admin (Traefik)
- User admin (Keycloak)

To trust the certificate instead of accepting the warning, import
`/srv/swarm-data-platform/platform/certs/tls.crt`. It is its own CA.

## 5. Deploy the example flows

The example app in `examples/hello-pipeline` stores its database credentials in a Prefect
block. Build its image on this machine and deploy the app:

```bash
docker build -t hello-pipeline:local-dev examples/hello-pipeline

BUNDLE_ONLY=/tmp/platform-bundle ENVIRONMENT=dev deploy/deploy.sh install-app.sh hello
sudo /tmp/platform-bundle/work.sh dev hello
rm -rf /tmp/platform-bundle
```

The tag `local-dev` means "built on this server": the deploy never tries to pull it.

In Data pipelines you now have the deployments `write-to-store` and `db-summary`. Run them with
**Quick run**:

- `write-to-store` writes a file to `/srv/swarm-data-platform/hello-data`.
- `db-summary` adds a row to the `hello` database.

Then [deploy your own flows](deploying-flows.md) the same way.

## Stop or remove it

```bash
# removes the stack; databases and settings stay
sudo -u appuser /srv/swarm-data-platform/platform/app/stop.sh
```

Everything the platform stores is under `/srv/swarm-data-platform`. Delete that folder, after
`stop.sh`, to start again from nothing.

`install-platform.sh` keeps a copy of the previous installation, settings included, in a
`/tmp/<PROJECT_NAME>-<date>-...` folder only root can read. Delete those when you no longer need
them.


## SSH deploying (local/quick start)

If you want to actually use the SSH deploy functionality it is possible to do so locally e.g. to your own machine (`ENVIRONMENT=dev`, settings in `deploy/envs/dev/`,
git-ignored):

```bash
# on the target server (localhost!) make sure ssh is installed and running
sudo apt install -y openssh-server
sudo systemctl start sshd
ssh-keyscan -H localhost >> ~/.ssh/known_hosts
cat ~/.ssh/id_rsa.pub >> ~/.ssh/authorized_keys

# grant the user passwordless sudo for the work script, in /etc/sudoers.d/YOUR_USERNAME:
# YOUR_USERNAME ALL=(ALL) NOPASSWD: /tmp/deploy-mag-lab-data-platform/work.sh

# deploy the platform locally
KEYFILE=~/.ssh/id_rsa ENVIRONMENT=dev SERVER=$USER@localhost deploy/deploy.sh
# deploy the example app locally
KEYFILE=~/.ssh/id_rsa ENVIRONMENT=dev SERVER=$USER@localhost deploy/deploy.sh install-app.sh hello
```
