#!/bin/bash
set -e

# Back up the platform databases (DBS_TO_BACKUP, the ones that exist) to
# POSTGRES_BACKUP_FOLDER_ON_HOST, with the same image and layout as the daily backup_db service.
# Run by install-platform.sh and install-app.sh before they deploy, with the platform settings
# loaded (lib/env.sh, platform scope). Skipped when SKIP_BACKUP=1 or the database is not running.
# The password is passed to containers by name (-e NAME), so it is never on a command line.

SCRIPT_NAME=$(basename "$0")

function manual_db_backup
{
    # check that the container postgres is actually running
    if ! docker service ls --filter name=$DB_SERVICE_NAME --format "{{.Image}} {{.Replicas}}" | grep -E "$POSTGRES_IMAGE_AND_TAG [1-9]/[1-9]" > /dev/null
    then
        echo "WARNING: Postgres service $DB_SERVICE_NAME container version $POSTGRES_VERSION is not running, skipping manual backup"
        return
    else
        echo "Postgres service $DB_SERVICE_NAME container version $POSTGRES_VERSION is running, proceeding with manual backup"
    fi

    if [ "${SKIP_BACKUP:-0}" -eq 1 ]; then
        echo "Skipping backup as per SKIP_BACKUP=1"
        return
    fi

    # Get the currently running postgres image and version from docker so we do not hardcode it here as it is specified in the docker-compose file
    POSTGRES_IMAGE_AND_TAG=$(docker service ls --filter "name=${DB_SERVICE_NAME}" --format "{{.Image}}" | head -n 1)

    # DBS_TO_BACKUP is a comma separated list of databases to backup. Leave out any that do not
    # exist (yet): e.g. the first deploy, before an app has created its database
    export PGPASSWORD=$POSTGRES_PASSWORD
    DBS_TO_BACKUP_FILTERED=""
    IFS=',' read -ra DBS_ARRAY <<< "$DBS_TO_BACKUP"
    for DB_NAME_TO_CHECK in "${DBS_ARRAY[@]}"; do
        [ -z "$DB_NAME_TO_CHECK" ] && continue
        DB_EXISTS=$(docker run --rm \
            --network "$DOCKER_NETWORK" \
            -e PGPASSWORD \
            "$POSTGRES_IMAGE_AND_TAG" \
            psql --host=db --username="$POSTGRES_USER" --dbname=postgres -t -c "SELECT 1 FROM pg_database WHERE datname = '$DB_NAME_TO_CHECK'" | grep -q 1 && echo "yes" || echo "no")
        if [ "$DB_EXISTS" == "yes" ]; then
            DBS_TO_BACKUP_FILTERED="${DBS_TO_BACKUP_FILTERED:+$DBS_TO_BACKUP_FILTERED,}$DB_NAME_TO_CHECK"
        else
            echo "WARNING: Database $DB_NAME_TO_CHECK does not exist, skipping backup for this database"
        fi
    done
    unset PGPASSWORD
    if [ -z "$DBS_TO_BACKUP_FILTERED" ]; then
        echo "No database to back up"
        return
    fi

    echo -e "\nBackup database(s) $DBS_TO_BACKUP_FILTERED to $POSTGRES_BACKUP_FOLDER_ON_HOST. User $POSTGRES_USER."
    docker run --rm \
        -v "${POSTGRES_BACKUP_FOLDER_ON_HOST}:/backups" \
        -e POSTGRES_HOST=db \
        -e POSTGRES_DB="$DBS_TO_BACKUP_FILTERED" \
        -e POSTGRES_USER="$POSTGRES_USER" \
        -e POSTGRES_PASSWORD \
        --network "$DOCKER_NETWORK" \
        "prodrigestivill/postgres-backup-local:$EXPECTED_DB_TAG" \
        /backup.sh
}

echo -e "\n=======  [$SCRIPT_NAME] DB backup on $HOSTNAME as $USER  ======="

manual_db_backup

echo "=======  [$SCRIPT_NAME] DB backup completed on $HOSTNAME  ======="
