# Quick start

You will run the whole platform on one Linux machine (or WSL2) with Docker, then deploy the
example flows. This takes about 15 minutes, mostly spent pulling images.

You need:

- A recent Docker Engine (the tests use Docker 29), with your user able to run `docker`.
- `bash`, `rsync` and `sudo`.
- About 4 CPUs and 8 GB of memory free.
- A clone of this repository.

## 1. Turn on swarm mode

```bash
docker swarm init          # once; prints a join token for other nodes, which you can ignore
docker node ls             # one node, Leader
```

## 2. Install and start the platform

`deploy.sh` normally copies a bundle to a server over ssh. On your own machine, build the bundle
into a folder and run its work script yourself:

```bash
BUNDLE_ONLY=/tmp/platform-bundle ENVIRONMENT=dev deploy/deploy.sh
sudo /tmp/platform-bundle/work.sh dev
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

## 3. Sign in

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

## 4. Deploy the example flows

The example app in `examples/hello-pipeline` stores its database credentials in a Prefect
block. Its database must be listed in the platform's `APP_DATABASES`. Create a `dev`
environment that does both:

```bash
mkdir -p deploy/envs/dev/apps
cat > deploy/envs/dev/platform.env <<'EOF'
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

Redeploy the platform, so that `start.sh` creates the `hello` database. Then build the example
image and deploy the app:

```bash
BUNDLE_ONLY=/tmp/platform-bundle ENVIRONMENT=dev deploy/deploy.sh
sudo /tmp/platform-bundle/work.sh dev

docker build -t hello-pipeline:local-dev examples/hello-pipeline

BUNDLE_ONLY=/tmp/platform-bundle ENVIRONMENT=dev deploy/deploy.sh install-app.sh hello
sudo /tmp/platform-bundle/work.sh dev hello
```

The tag `local-dev` means "built on this server": the deploy never tries to pull it.

In Data pipelines you now have the deployments `write-to-store` and `db-summary`. Run them with
**Quick run**:

- `write-to-store` writes a file to `/srv/swarm-data-platform/hello-data`.
- `db-summary` adds a row to the `hello` database.

Then [deploy your own flows](deploying-flows.md) the same way.

## Stop or remove it

```bash
cd /srv/swarm-data-platform/platform/app
sudo -u appuser ./stop.sh            # removes the stack; databases and settings stay
```

Everything the platform stores is under `/srv/swarm-data-platform`. Delete that folder, after
`stop.sh`, to start again from nothing.

`deploy/envs/dev` is git-ignored. Keep it that way, because it holds secrets.
