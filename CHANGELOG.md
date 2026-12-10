# Changelog

## 0.1.0

First public release, extracted from an in-house platform and made generic:

- Scoped settings files (`env/shared.env`, `env/platform.env`, `apps/<app>/app.env`, with site
  and per-environment overrides). App deploy containers get only the shared and their own app's
  settings, never the platform's secrets.
- `deploy.sh` deploys a site overlay (`OVERLAY_DIR`) on top of the platform files.
  `BUNDLE_ONLY` installs on the local machine without ssh.
- Generic app deploys with `install-app.sh <app>`, and an example app (`examples/hello-pipeline`)
  whose flows read their database credentials from a Prefect block.
- Hooks for sites: `pre-start`, `post-start`, `post-install-platform`, `keycloak`,
  `app-<app>-stage1` and `app-<app>-post-deploy`.
- Homepage apps from `config/homepage/apps.json` plus `apps.d/*.json`. Branding comes from
  settings, with a neutral login theme.
- Optional add-ons through settings: API keys, Files (heliopuddle), a published database port,
  and legacy run links.
- `start.sh` refuses development secrets outside `dev` and `ci`, and secrets stay off command
  lines and out of logs.
- Docs site, docs completeness tests, and the docker-in-docker deploy tests.
