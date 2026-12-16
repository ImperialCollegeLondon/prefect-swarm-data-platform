# prefect-swarm-data-platform

A scalable self-hosted data science and pipeline platform combining open source tools in a single UI:

* Data pipelines using [Prefect](https://www.prefect.io/) running inside Docker containers.
* Multi node Orchestration and resilience using [Docker Swarm mode](https://docs.docker.com/engine/swarm/) (because installing docker is easy and kubernetes is overkill unless you have hundreds of VMs),
* PostgreSQL & PgAdmin as the best database and management tools
* [Keycloak](https://github.com/keycloak/keycloak) single sign-on for authentication, user management, RBAC and integration with your Id provider
* ([heliopuddle](https://github.com/ImperialCollegeLondon/heliopuddle)) our optional file catalogue to make working with time series and versioned CSV/Parquet/CDF files easy
* Traefik as a reverse proxy and load balancer, and oauth2-proxy integration for authentication
* A web shell that puts all tools in one interface/sign-in
* Automated [backups](https://github.com/prodrigestivill/docker-postgres-backup-local), scripted deployments over SSH to remote servers, multi tenant support, customisable, easy to brand/theme etc.

Comes with everything you need to get started on a single machine or a multi-node Swarm cluster. Recommend 3+ nodes for production + shared storage.

Running in production at the Space Magnetometer laboratory, Imperial College London and used for data in the NASA IMAP and ESA Solar Orbiter missions.

**Documentation:** https://imperialcollegelondon.github.io/prefect-swarm-data-platform/ (source in the
[`docs/`](docs/index.md) folder; preview it locally with `uv run --group docs mkdocs serve`).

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

This project packages and installs the following open source dependencies which are subject to their respective licenses: Docker, Python, Prefect, PostgreSQL, PgAdmin, Traefik, Redis, Heliopuddle, prodrigestivill/postgres-backup-local, shizunge/gantry, crazymax/swarm-cronjob, Keycloak, oauth2-proxy, nicholas-fedor/watchtower, alpinelinux/docker-cli

Code in this repository is MIT licensed and copyright Imperial College London, see [LICENSE](LICENSE).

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

