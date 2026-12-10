# hello-pipeline: an example app

Two Prefect flows packaged as an app of the platform:

- `write-to-store` writes a file into the app's data store (a server folder mounted at `/data`).
- `db-summary` loads the database credentials from the Prefect block `hello-db` and writes to
  the app's own Postgres database.

`hello_pipeline/deploy.py` is the app's deploy command. It saves the block and registers both
flows in the platform's work pool. Its settings are in [`apps/hello`](../../apps/hello). See
[Deploying your flows](../../docs/deploying-flows.md) for a walk-through, and the
[quick start](../../docs/quick-start.md#4-deploy-the-example-flows) to run it.
