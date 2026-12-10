# Testing

`tests/deploy` tests the real deploy end to end. It starts a throwaway **target server** in a
docker-in-docker container: AlmaLinux with systemd, sshd, sudo and its own Docker in swarm mode.
It then runs the real `deploy/deploy.sh` against the target over ssh, and checks the running
platform from outside.

| Test | Checks |
| --- | --- |
| `test_01_platform` | The platform installs and starts. The services are healthy, the database is queryable and Prefect answers. `prefect-background` recovers from a hang. |
| `test_02_example_app` | `install-app.sh hello` builds and deploys the example app. Its deploy container gets no platform secret, its flows are registered, and a run of each completes, including the database access through a Prefect block. |
| `test_04_backup` | The pre-deploy database backup |
| `test_05_swarm_image_ops` | Pulling and cleaning up images on every swarm node |
| `test_06_sso` | HTTPS, Keycloak sign-in, roles, API keys and bearer tokens, identity headers, the shell and home page, pgAdmin, Files and the login theme. It uses an httpx "browser" running on the target. |
| `test_07_tls_custom_cert` | Redeploying with your own certificate, and refusing bad ones |

The tests run in order and share one target. They deploy the `ci` environment,
`deploy/envs/ci/`: it is committed, holds no real secrets, and turns on every optional feature.

## Running them

You need Docker (privileged containers allowed), `uv`, `ssh`, `ssh-keygen` and `rsync`. A full
run takes about 20 to 30 minutes.

```bash
./run_tests.sh                       # everything
./run_tests.sh -k test_01            # extra arguments go to pytest
```

| Variable | Meaning |
| --- | --- |
| `DIND_HOST` | Where the target's published ports are reachable. Default `127.0.0.1`. From a devcontainer that uses the host's Docker, use the host's address, e.g. `172.17.0.1`. |
| `KEEP_TARGET=1` | Leave the target running afterwards, to look around. |
| `DIND_PUBLISH_WEB=1` | Also publish the target's ports 80 and 443 on the Docker host, to open the platform in a browser. |
| `DIND_RUNTIME` | `privileged` (the default with `auto`) or `sysbox`. Sysbox cannot run swarm's service networking, so the platform tests need `privileged`. |
| `TEST_REGISTRY_NAME`, `TEST_REGISTRY_PORT` | The local image registry the target pulls from (default `platform-registry-cache` on port 5000). Images are pushed to it once, so later runs need no Docker Hub pulls. Several repositories can share one. |
| `TEST_TARGET_IMAGE`, `TEST_TARGET_PREFIX` | The target image's tag and the containers' name prefix |
| `OVERLAY_DIR` | A site repository to deploy with (next section) |

The harness masks every secret it knows (settings whose names contain `PASSWORD`, `SECRET`,
`TOKEN` and so on, client secrets and tokens) in what it prints.

## In a site repository

A site runs this repository's tests against its own overlay. They must pass unchanged. It then
runs its own tests for what it adds:

```bash
OVERLAY_DIR=$PWD uv run --project prefect-swarm-data-platform --group test \
    pytest prefect-swarm-data-platform/tests/deploy tests/deploy
```

With `OVERLAY_DIR` set:

- the bundle contains the site's files;
- `env_file(...)` and the settings helpers read the site's `ci` settings;
- the target's sudoers entry uses the site's `PROJECT_NAME`.

The site's `deploy/envs/ci/` replaces the platform's file by file. It must therefore keep what
the platform's tests need:

- `SSO_EXTRA_HOSTS=whoami.docker.localhost`;
- `APIKEY_AUTH_ENABLED=true`;
- the `hello` app database in `APP_DATABASES`, and `apps/hello.env` with `APP_IMAGE_TAG=local-dev`;
- small CPU limits.

Copy the platform's `deploy/envs/ci` as a start.

A site's own tests reuse the fixtures. The site's `tests/deploy/conftest.py` puts
`prefect-swarm-data-platform/tests/deploy` on `sys.path` and re-exports the harness. The session
fixtures are shared, so one target serves both suites:

```python
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "prefect-swarm-data-platform" / "tests" / "deploy"))
from harness import *  # noqa: E402,F403  (target, ci_config, ...)
```

The site's tests import the platform's helpers the same way, for example
`from helpers import swarm` and `from helpers.secrets import set_ci_env`.

Number the site's tests after the platform's tests, so they run on the deployed target
(`pytest.mark.order`).

## In CI

`.github/workflows/test-deploy.yml` runs the suite on a GitHub-hosted `ubuntu-24.04` runner.
`tests/scripts/setup-runner.sh` loads the kernel modules swarm's overlay network needs. It needs
no secrets.

## Linting and docs

```bash
uv run --group dev ruff check .
uv run --group docs mkdocs build --strict    # or: mkdocs serve
uv run --group test pytest tests/docs        # every setting is documented
```
