#!/bin/bash
set -e

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" <<-EOSQL
	CREATE USER $PREFECT_DATABASE_USER WITH PASSWORD '$PREFECT_DATABASE_PASSWORD';
	CREATE DATABASE $PREFECT_DATABASE_NAME;
	GRANT ALL PRIVILEGES ON DATABASE $PREFECT_DATABASE_NAME TO $PREFECT_DATABASE_USER;
	ALTER DATABASE $PREFECT_DATABASE_NAME OWNER TO $PREFECT_DATABASE_USER;
EOSQL

# Enable pg_trgm extension on the Prefect database - restored backups miss this
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$PREFECT_DATABASE_NAME" <<-EOSQL
	CREATE EXTENSION IF NOT EXISTS pg_trgm;
EOSQL


# See https://stackoverflow.com/a/36591842
# Ensure there is always a "postgres" database
psql --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" -tc "SELECT 1 FROM pg_database WHERE datname = 'postgres'" | grep -q 1 || psql --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" -c "CREATE DATABASE postgres"

