# prefect-swarm-data-platform

A scalable self-hosted data science and pipeline platform combining open source tools in a single UI:

* Data pipelines using [Prefect](https://www.prefect.io/) running inside Docker containers.
* Multi node Orchestration and resilience using [Docker Swarm mode](https://docs.docker.com/engine/swarm/) (because installing docker is easy and kubernetes is overkill unless you have hundreds of VMs),
* PostgreSQL & PgAdmin as the best database and management tools
* [Keycloak](https://github.com/keycloak/keycloak) single sign-on for authentication, user management, RBAC and integration with your Id provider
* [heliopuddle](https://github.com/ImperialCollegeLondon/heliopuddle) our optional file catalogue to make working with time series and versioned CSV/Parquet/CDF files easy
* Traefik as a reverse proxy and load balancer, and oauth2-proxy integration for authentication
* A web shell that puts all tools in one interface/sign-in
* Automated [backups](https://github.com/prodrigestivill/docker-postgres-backup-local), scripted deployments over SSH to remote servers, multi tenant support, customisable, easy to brand/theme etc.

Comes with everything you need to get started on a single machine or a multi-node Swarm cluster. Recommend 3+ nodes for production + shared storage.

Running in production at the Space Magnetometer laboratory, Imperial College London since 2024 and used for MAG instrument data in the NASA IMAP and ESA Solar Orbiter missions.

**Documentation:** the [`docs/`](docs/index.md) folder (build it with
`uv run --group docs mkdocs serve`).

- [Overview and components](docs/index.md)
- [Quick start](docs/quick-start.md): run it on one machine
- [Deploying the platform](docs/deploying-the-platform.md)
- [Deploying your flows](docs/deploying-flows.md), with the example app in [`examples/hello-pipeline`](examples/hello-pipeline)
- [Customising](docs/customising.md): use it from your own site repository as a git submodule
- [Configuration reference](docs/configuration.md)
- [Authentication and security](docs/security.md)
- [Testing](docs/testing.md)

```bash
docker swarm init
BUNDLE_ONLY=/tmp/platform-bundle ENVIRONMENT=dev deploy/deploy.sh
sudo /tmp/platform-bundle/work.sh dev     # then open https://platform.docker.localhost/ (admin/admin)
```

Contributions need consideration, see [CONTRIBUTING.md](CONTRIBUTING.md). Report security issues as
described in [SECURITY.md](SECURITY.md). 

## Third party software

This project does not bundle any third party source code. It deploys the following open source software as separate
Docker containers (or, for Docker itself, as the host runtime). Each remains subject to its own licence, which is
distinct from the licence of this repository. Licences were checked against each project's repository (December 2026);
check the licence of the exact image tag you deploy.

| Component | Used for | Source | Licence |
|---|---|---|---|
| [Prefect](https://www.prefect.io/) | Workflow orchestration (server, workers, flow runs) | [PrefectHQ/prefect](https://github.com/PrefectHQ/prefect) | Apache-2.0 |
| [Docker Engine / Swarm mode](https://docs.docker.com/engine/swarm/) | Container runtime and multi-node orchestration | [moby/moby](https://github.com/moby/moby) | Apache-2.0 |
| [PostgreSQL](https://www.postgresql.org/) | Database | [postgres/postgres](https://github.com/postgres/postgres) | PostgreSQL Licence |
| [pgAdmin 4](https://www.pgadmin.org/) | Database management UI | [pgadmin-org/pgadmin4](https://github.com/pgadmin-org/pgadmin4) | PostgreSQL Licence |
| [Keycloak](https://www.keycloak.org/) | Single sign-on, users and roles | [keycloak/keycloak](https://github.com/keycloak/keycloak) | Apache-2.0 |
| [Traefik](https://traefik.io/traefik/) | Reverse proxy and load balancer | [traefik/traefik](https://github.com/traefik/traefik) | MIT |
| [oauth2-proxy](https://oauth2-proxy.github.io/oauth2-proxy/) | Authentication in front of web apps | [oauth2-proxy/oauth2-proxy](https://github.com/oauth2-proxy/oauth2-proxy) | MIT |
| [Valkey](https://valkey.io/) | Prefect messaging and oauth2-proxy sessions (`valkey/valkey` image, Redis compatible) | [valkey-io/valkey](https://github.com/valkey-io/valkey) | BSD-3-Clause |
| [heliopuddle](https://github.com/ImperialCollegeLondon/heliopuddle) | Optional file catalogue | [ImperialCollegeLondon/heliopuddle](https://github.com/ImperialCollegeLondon/heliopuddle) | Apache-2.0 |
| [postgres-backup-local](https://github.com/prodrigestivill/docker-postgres-backup-local) | Scheduled database backups | [prodrigestivill/docker-postgres-backup-local](https://github.com/prodrigestivill/docker-postgres-backup-local) | MIT |
| [Gantry](https://github.com/shizunge/gantry) | Automatic service updates | [shizunge/gantry](https://github.com/shizunge/gantry) | GPL-3.0 |
| [swarm-cronjob](https://crazymax.dev/swarm-cronjob/) | Cron schedules for swarm services | [crazy-max/swarm-cronjob](https://github.com/crazy-max/swarm-cronjob) | MIT |
| [Watchtower](https://nicholas-fedor.github.io/watchtower/) | Automatic updates of labelled containers | [nicholas-fedor/watchtower](https://github.com/nicholas-fedor/watchtower) | Apache-2.0 |
| [Docker CLI](https://docs.docker.com/reference/cli/docker/) | Docker commands inside helper containers (Alpine `docker-cli` package) | [docker/cli](https://github.com/docker/cli) | Apache-2.0 |
| [Python](https://www.python.org/) | Runtime of the Prefect images and the small API-key auth services | [python/cpython](https://github.com/python/cpython) | PSF-2.0 |

Notes:

- **Gantry:** GPL-3.0 applies to Gantry itself. It runs as an independent container that talks to the Docker API, and
  none of its code is combined with or distributed in this repository, so it does not affect this repository's BSD licence.

Code in this repository is released under the [BSD 3-Clause licence](LICENSE). Copyright © 2026 - 2027, Imperial College, London. All rights reserved.

## Development

You need a machine with docker installed and running (Linux/macOS/Windows+WSL). Deploy locally and test your changes before pushing them.

- **Run the checks:**

```bash
uv run --group dev ruff check .
shellcheck -x -S warning start.sh stop.sh keycloak.sh lib/*.sh deploy/deploy.sh deploy/scripts/*.sh
uv run --group test pytest tests/docs
uv run --group docs mkdocs build --strict
./run_tests.sh        # the deploy tests, for any change to the scripts, compose files or config
```

The deploy tests run a real deploy in docker-in-docker and catch what static checks miss.
See [docs/testing.md](docs/testing.md).

