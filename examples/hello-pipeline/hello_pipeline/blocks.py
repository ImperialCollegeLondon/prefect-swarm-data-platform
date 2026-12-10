"""The Prefect block that holds the app's database credentials.

The deploy (hello_pipeline.deploy) saves it, from the app's settings, as the block "hello-db";
the flows load it. So the password lives in Prefect (encrypted, as a secret field) and in the
deploy's settings, never in a flow run's environment or a deployment's job variables.
"""

from prefect.blocks.core import Block
from pydantic import Field, SecretStr
from sqlalchemy.engine import URL


class HelloDatabase(Block):
    """Connection details of the example app's own Postgres database."""

    _block_type_name = "Hello database"
    _block_type_slug = "hello-database"
    _description = "Connection details of the example app's Postgres database (prefect-swarm-data-platform)."

    host: str = Field(default="db", description="Host name: the platform's database service")
    port: int = Field(default=5432)
    database: str
    username: str
    password: SecretStr

    def url(self, driver: str = "postgresql+asyncpg") -> URL:
        """A SQLAlchemy URL for this database."""
        return URL.create(
            drivername=driver,
            username=self.username,
            password=self.password.get_secret_value(),
            host=self.host,
            port=self.port,
            database=self.database,
        )
