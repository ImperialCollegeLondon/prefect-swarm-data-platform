"""Register the example app's flows with the platform's Prefect: the app's deploy command.

install-app.sh runs it once per deploy, in a container of the app's image on the platform
network, with the shared and the app's settings (apps/hello/app.env, see docs/deploying-flows.md)
as its environment and PREFECT_API_URL pointing at the platform's Prefect API. It:

  1. saves the app's database credentials as the Prefect block "hello-db" (the flows load it),
  2. builds every deployment: the app's image, the platform's network, the data volume, an
     optional schedule (HELLO_CRON_*), and the environment of its flow runs,
  3. deploys them all into the platform's work pool (no image build or push: the image exists),
  4. deletes the deployments an earlier release had and this one does not,
  5. exits non-zero unless every deployment was created, which fails install-app.sh.

    python -m hello_pipeline.deploy
"""

import os
import sys

from prefect import deploy
from prefect.client.orchestration import get_client
from prefect.exceptions import ObjectNotFound

from hello_pipeline.blocks import HelloDatabase
from hello_pipeline.flows import DB_BLOCK, db_summary, write_to_store

TAGS = ["hello"]
# "<flow name>/<deployment name>" of deployments earlier releases had, to remove them
OBSOLETE_DEPLOYMENTS: list[str] = []


def env_list(name: str) -> list[str]:
    """A comma separated setting as a list, without empty entries."""
    return [item for item in os.environ.get(name, "").split(",") if item]


def save_database_block() -> None:
    if not os.environ.get("HELLO_DATABASE_PASSWORD"):
        raise SystemExit("HELLO_DATABASE_PASSWORD is not set (deploy/envs/<ENV>/apps/hello.env)")
    HelloDatabase(
        host=os.environ.get("HELLO_DATABASE_HOST", "db"),
        port=int(os.environ.get("HELLO_DATABASE_PORT", "5432")),
        database=os.environ["HELLO_DATABASE_NAME"],
        username=os.environ["HELLO_DATABASE_USER"],
        password=os.environ["HELLO_DATABASE_PASSWORD"],
    ).save(DB_BLOCK, overwrite=True)
    print(f"Saved the database block {DB_BLOCK}")


def delete_obsolete_deployments() -> None:
    with get_client(sync_client=True) as client:
        for name in OBSOLETE_DEPLOYMENTS:
            try:
                deployment = client.read_deployment_by_name(name)
            except ObjectNotFound:
                continue
            client.delete_deployment(deployment.id)
            print(f"Deleted obsolete deployment {name}")


def main() -> int:
    image = f"{os.environ['HELLO_IMAGE']}:{os.environ['HELLO_IMAGE_TAG']}"
    # what every flow run container gets: no secrets here, flows load them from blocks
    job_variables = {
        "image_pull_policy": "IfNotPresent",
        "networks": env_list("DOCKER_NETWORK"),
        "volumes": env_list("HELLO_VOLUMES"),
        "env": {
            "HELLO_DATA_DIR": "/data",
            # forward the app's HELLO_FLOW_* settings to its flow runs
            **{k: v for k, v in os.environ.items() if k.startswith("HELLO_FLOW_")},
        },
    }
    print(
        f"Deploying {image} to work pool {os.environ['PREFECT_DEFAULT_WORK_POOL']}: {job_variables['networks']}, {job_variables['volumes']}"
    )

    save_database_block()
    deployables = [
        write_to_store.to_deployment(
            name="write-to-store",
            cron=os.environ.get("HELLO_CRON_WRITE_TO_STORE") or None,
            job_variables=job_variables,
            tags=TAGS,
        ),
        db_summary.to_deployment(
            name="db-summary",
            cron=os.environ.get("HELLO_CRON_DB_SUMMARY") or None,
            job_variables=job_variables,
            tags=TAGS,
        ),
    ]
    delete_obsolete_deployments()
    ids = deploy(
        *deployables,
        work_pool_name=os.environ["PREFECT_DEFAULT_WORK_POOL"],
        image=image,
        build=False,
        push=False,
        print_next_steps_message=False,
    )
    if len(ids) != len(deployables):
        print(f"Incomplete deployment: {ids}")
        return 1
    print(f"Deployed {len(ids)} deployments")
    return 0


if __name__ == "__main__":
    sys.exit(main())
