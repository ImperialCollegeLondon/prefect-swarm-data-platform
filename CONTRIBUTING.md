# Contributing

Thanks for helping. Issues and pull requests are welcome.

- **Keep the platform generic.** Anything specific to one organisation (names, hosts, paths,
  branding, its pipelines) belongs in that organisation's site repository, through the extension
  points in [docs/customising.md](docs/customising.md). If an extension point is missing, add a
  setting or a hook rather than a special case.
- **Document every setting.** A new setting goes in the right `env/*.env` file with a comment,
  and in [docs/configuration.md](docs/configuration.md). `tests/docs` checks this.
- **Never put a secret on a command line**, in logs, or in `env/shared*.env`. See
  [docs/security.md](docs/security.md#secrets).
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
- Add a line to [CHANGELOG.md](CHANGELOG.md) for anything a site would notice. Call out
  changes that need a site to act, such as a renamed setting.
