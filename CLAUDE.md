# CLAUDE.md

Notes for coding agents working in this repository. The user and operator docs are in `docs/`
(start at `docs/index.md`); read the page for the area you are changing.

## What this is

A generic Docker Swarm stack (Prefect, Postgres, Traefik, Keycloak, oauth2-proxy, apikey-auth,
Redis, pgAdmin, homepage shell, optional heliopuddle "Files") with deploy scripts. Sites use it
as a git submodule and add their own settings, hooks, apps and compose overlays
(`docs/customising.md`). **Keep it generic**: no organisation names, hosts, paths or pipelines.
Anything site-specific needs an extension point (a setting, a hook, `apps.d`, a compose overlay).

## Layout

- `start.sh`, `stop.sh`, `keycloak.sh`: run on the server in the installed app directory, as `DEPLOY_USER`.
- `lib/env.sh`: `load_env ROOT ENV SCOPE [APP]`, the only way settings are loaded, plus `env_files`,
  `env_var_names` and `run_hook`. `lib/docker.sh`: `run_container` (detached run, then logs; for the app deploy container).
- `env/*.env`: the default settings, by scope; `*.variables.env` are derived and sourced last.
- `deploy/deploy.sh`: builds the bundle (platform files, then `OVERLAY_DIR` on top, per file), copies
  it over ssh to `/tmp/deploy-<PROJECT_NAME>`, runs `work.sh` with sudo, and always removes it.
- `deploy/scripts/install-platform.sh` (root) and `install-app.sh` (stage1 as root, stage2 as
  `DEPLOY_USER`), `deploy-utils.sh` (swarm-wide image pull and cleanup), `db_backup.sh`.
- `config/`: mounted into the services. `config/keycloak/kc-admin.sh` configures the realm with kcadm.
  `config/homepage/serve.py` renders the shell and the cards from `apps.json` + `apps.d/*.json`.
- `apps/hello` + `examples/hello-pipeline`: the example app.
- `tests/deploy`: the docker-in-docker deploy tests. `tests/docs`: the docs completeness checks.

## Rules

- Never put a secret on a command line, in xtrace output or in a log. Pass it to containers by
  name (`-e NAME`) or in an env file, to `docker login` with `--password-stdin`, and to psql with
  `\getenv`. Turn xtrace off (`local -; set +o xtrace`) around a password assignment.
- App deploy containers get the shared settings and their own app's settings only. Never widen that.
- `env/shared*.env` must never hold secrets, because every app gets them.
- A new setting goes in the right env file, with a comment, and in `docs/configuration.md`.
  `tests/docs` fails otherwise. A new hook point goes in `docs/customising.md`.
- Do not change image versions or tags as a side effect of other work.
- `docker service create` always needs `--detach`. Swarm job services use the `docker:cli` image.
- In the deploy tests, run anything in the target through `DindTarget.exec` (shell commands and
  nested `docker exec`/`docker run` run detached and are polled: on some docker-in-docker hosts an
  attached `docker exec` returns early, rc 0, once the target's daemon starts a container or an
  exec) and containers through `run_container`. Pass a secret to a container with
  `run_container(..., env={...})` (a 0600 env file), never as `-e NAME=value` in its arguments.

## Checks

```bash
uv run --group dev ruff check .
uv run --group test pytest tests/docs
uv run --group docs mkdocs build --strict
./run_tests.sh        # full deploy test (20-30 min); DIND_HOST=172.17.0.1 from a devcontainer
```

Run the deploy tests before committing any change to the scripts, compose files or `config/`.
`START_TYPE=config ./start.sh` prints the merged stack without changing anything, which is useful
to diff a change.
