# Contributing

Thanks for helping. Bugs and fixes for them in pull requests are welcome however new features and significant changes will probably be rejected (we are busy and cautious!) - so open an issue to discuss them before doing any work.


Some house rules: 

- **Keep the platform generic.** Anything specific to one organisation (names, hosts, paths,
  branding, its pipelines) belongs in that organisation's site repository, through the extension
  points in [docs/customising.md](docs/customising.md). If an extension point is missing, add a
  setting or a hook rather than a special case.
- **Document every setting.** A new setting goes in the right `env/*.env` file with a comment,
  and in [docs/configuration.md](docs/configuration.md). `tests/docs` checks this.
- **Think about security**, follow OWASP top 10, and never put a secret on a command line or in logs, etc`. See
  [docs/security.md](docs/security.md#secrets).
- **Reliability is important** Follow the existing patterns and conventions in the repository, changes are well tested and reviewed before merging.
