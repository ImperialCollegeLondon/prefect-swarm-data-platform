"""The example app's flows. Each runs in its own container from the app's image, started by the
platform's docker worker, on the platform network, with the data store mounted at /data."""

import os
from datetime import UTC, datetime
from pathlib import Path

from prefect import flow
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from hello_pipeline.blocks import HelloDatabase

DB_BLOCK = "hello-db"


@flow(log_prints=True)
def write_to_store(message: str = "hello") -> str:
    """Write a small file into the app's data store (HELLO_DATA_DIR, the mounted volume)."""
    store = Path(os.environ.get("HELLO_DATA_DIR", "/data"))
    store.mkdir(parents=True, exist_ok=True)
    path = store / f"hello-{datetime.now(UTC):%Y%m%dT%H%M%S%f}.txt"
    path.write_text(f"{message}\n")
    print(f"Wrote {path}")
    return str(path)


@flow(log_prints=True)
async def db_summary(message: str = "hello from prefect") -> int:
    """Add a row to the app's database, connecting with the credentials in the hello-db block,
    and return how many rows there are."""
    creds = await HelloDatabase.aload(DB_BLOCK)
    engine = create_async_engine(creds.url())
    try:
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "CREATE TABLE IF NOT EXISTS greetings (id serial PRIMARY KEY,"
                    " message text NOT NULL, created timestamptz NOT NULL DEFAULT now())"
                )
            )
            await conn.execute(text("INSERT INTO greetings (message) VALUES (:m)"), {"m": message})
            count = (await conn.execute(text("SELECT count(*) FROM greetings"))).scalar_one()
    finally:
        await engine.dispose()
    print(f"{count} greetings in {creds.database}")
    return count
