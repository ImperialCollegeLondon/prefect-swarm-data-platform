# prefect-swarm-data-platform

A self-hosted data science platform for a small team: [Prefect](https://www.prefect.io/) on
Docker Swarm, with PostgreSQL and backups, HTTPS, Keycloak single sign-on in front of every app,
pgAdmin, an optional file catalogue ([heliopuddle](https://github.com/ImperialCollegeLondon/heliopuddle)),
and a web shell that puts them all in one browser tab. Your pipelines deploy their Prefect flows
into it from their own docker images, without access to the platform's secrets.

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

Contributions are welcome, see [CONTRIBUTING.md](CONTRIBUTING.md). Report security issues as
described in [SECURITY.md](SECURITY.md). MIT licensed, see [LICENSE](LICENSE).
