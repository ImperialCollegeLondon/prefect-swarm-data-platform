# heliopuddle (Files) projects

One heliopuddle project file (`*.yaml`) per data store, mounted read only at `/config` in the
Files service. With none here heliopuddle creates a default project in its own data folder.

Add your projects from your site overlay (`config/heliopuddle/projects/<name>.yaml`), and mount
each data store under `FILES_ALLOWED_LOCAL_ROOTS` with an overlay compose file. See
[Customising: Files](../../../docs/customising.md#files-heliopuddle) and the
[heliopuddle configuration docs](https://github.com/ImperialCollegeLondon/heliopuddle).
