#!/bin/bash
set -e
# Install (or update) the platform on this server and start it. deploy.sh copies the bundle to
# /tmp/deploy-<PROJECT_NAME>, this script to work.sh in it, and runs it as root:
#
#   sudo /tmp/deploy-<PROJECT_NAME>/work.sh ENV_NAME
#
# It creates the deploy user, copies the bundle to APP_DIR (the previous one is archived), sets
# the folder owners the containers need, labels the swarm nodes, backs up the databases,
# restores empty ones from a backup, then runs start.sh as the deploy user. A site's
# hooks/post-install-platform.sh runs (as root) after the files are installed, before the start.

WORK_DIR=$(cd "$(dirname "$0")" && pwd)
HOSTNAME=$(cat /etc/hostname)
SCRIPT_NAME=$(basename "$0")
ENV_NAME=$1
DATABASE_PRIMARY_LABEL="primary=true"

# shellcheck source=../../lib/env.sh
source "$WORK_DIR/lib/env.sh"

function run
{
    local PS4='Running cmd: '
    local -
    set -o xtrace
    
    "$@"
}

function verify_args
{
    if [ -z "$ENV_NAME" ]
    then
        echo "Please provide the environment name as the first argument"
        exit 1
    else
        echo "Starting install-platform.sh script for $ENV_NAME environment. PWD: $PWD"
    fi
}

function ensure_has_root
{
    if [ "$EUID" -ne 0 ]
    then
        echo "Please run as root"
        exit 1
    fi
}

function source_env
{
    cd "$WORK_DIR"
    load_env "$WORK_DIR" "$ENV_NAME" platform
    USERNAME=$DEPLOY_USER
    USERID=$DEPLOY_UID
}

function create_user
{
    echo -e "\nCreating User $USERNAME if missing"
    id -u $USERNAME &>/dev/null || useradd $USERNAME -m -u $USERID
    
    echo "Creating Group docker and adding $USERNAME to it"
    getent group docker &>/dev/null || groupadd docker
    run usermod -a -G docker $USERNAME
}

function install_app
{
    echo -e "\nInstalling $PROJECT_NAME to $APP_DIR"
    if [ -d "$APP_DIR" ]; then
         # deploy will delete all files in the app directory that are not in the current folder so backup previous deploy
        # a new folder only root can read (it holds the previous settings, secrets included)
        ARCHIVE_FOLDER=$(mktemp -d "/tmp/$PROJECT_NAME-$(date +"%Y%m%d_%H%M")-XXXXXX")
        echo "Archiving the previous deployment to $ARCHIVE_FOLDER"
        run rsync -a "$APP_DIR/" "$ARCHIVE_FOLDER/app/"
    else
        echo "App directory $APP_DIR does not exist, creating it"
        run mkdir -p $APP_DIR
    fi
    
    echo "Copying files from $WORK_DIR to $APP_DIR, overwriting all previously deployed files and (re)setting permissions"
    run rsync -rtv --exclude=/work.sh --exclude=/scripts --delete --prune-empty-dirs $WORK_DIR/ $APP_DIR
    
    echo -e "\nSetting permissions on $APP_DIR"
    # every file read only, by the owner only; folders (and the scripts) also executable by the owner
    run chmod -R "u=r,g=,o=" $APP_DIR
    run find "$APP_DIR" -type d -exec chmod u+x {} +
    run find "$APP_DIR" -name '*.sh' -exec chmod u+x {} +
    run chown -R $USERNAME:$USERNAME $APP_DIR

    echo -e "\nSetting permissions on $POSTGRES_CONFIG_VOLUME_ON_HOST for postgres user (UID 70)"
    # 70 is the standard uid/gid for "postgres" in Alpine
    run chown -R 70:root $POSTGRES_CONFIG_VOLUME_ON_HOST

    echo -e "\nSetting permissions on config read by the non-root pgadmin (UID 5050) and keycloak (UID 1000) containers"
    run chown -R 5050:5050 $PGADMIN_CONFIG_VOLUME_ON_HOST
    run chown -R 1000:root $KEYCLOAK_THEMES_VOLUME_ON_HOST

    if [ ! -d "$POSTGRES_DATA_VOLUME_ON_HOST" ]; then
        echo "Creating data folder $POSTGRES_DATA_VOLUME_ON_HOST"
        run mkdir -p "$POSTGRES_DATA_VOLUME_ON_HOST"
        run chown -R 70:root $POSTGRES_DATA_VOLUME_ON_HOST
    else
        echo "Data folder $POSTGRES_DATA_VOLUME_ON_HOST already exists"
    fi

    echo -e "\nSetting default env name in start.sh,stop.sh to $ENV_NAME"
    SED_PATTERN="s/DEFAULT_ENV_NAME=.*/DEFAULT_ENV_NAME=$ENV_NAME/"
    run sed -i -e $SED_PATTERN $APP_DIR/start.sh
    run sed -i -e $SED_PATTERN $APP_DIR/stop.sh
    run sed -i -e $SED_PATTERN $APP_DIR/keycloak.sh

    for folder in "$PLATFORM_SHARED_STORAGE_ON_HOST" "$POSTGRES_BACKUP_FOLDER_ON_HOST" "$PREFECT_DATA_VOLUME_ON_HOST" "$PGADMIN_DATA_VOLUME_ON_HOST" "$TLS_SELF_SIGNED_DIR"; do
        if [ ! -d "$folder" ]; then
            echo "Creating data folder $folder and granting owner to $USERNAME"
            run mkdir -p "$folder"
            run chown -R $USERNAME "$folder"
        else
            echo "Data folder $folder already exists"
        fi
    done

    run chown -R 5050:5050 "$PGADMIN_DATA_VOLUME_ON_HOST"

    if is_true "$FILES_ENABLED"; then
        install_files_folders
    fi
    install_platform_data_folders
}

function is_true
{
    case "${1,,}" in
        1|true|yes|on) return 0 ;;
        *) return 1 ;;
    esac
}

# Files (heliopuddle) runs as HELIOPUDDLE_RUN_AS: it reads its project config and keeps state in
# its data folder, which a swarm service cannot mount unless the folder exists.
function install_files_folders
{
    echo -e "\nSetting permissions on $HELIOPUDDLE_CONFIG_VOLUME_ON_HOST read by heliopuddle ($HELIOPUDDLE_RUN_AS)"
    run chown -R "$HELIOPUDDLE_RUN_AS" "$HELIOPUDDLE_CONFIG_VOLUME_ON_HOST"
    create_folder "$HELIOPUDDLE_DATA_VOLUME_ON_HOST" "$HELIOPUDDLE_RUN_AS"
}

# PLATFORM_DATA_FOLDERS: comma separated path:uid[:gid], e.g. the data stores the services of an
# overlay compose file mount (a swarm service cannot start until they exist). Created if missing
# so the platform can start before the apps that fill them; existing folders are never changed.
function install_platform_data_folders
{
    local entry
    IFS=',' read -r -a entries <<< "${PLATFORM_DATA_FOLDERS:-}"
    for entry in "${entries[@]}"; do
        [ -z "$entry" ] && continue
        if [ "${entry%%:*}" == "$entry" ]; then
            echo "ERROR: PLATFORM_DATA_FOLDERS entry '$entry' must be path:uid[:gid]"
            exit 1
        fi
        create_folder "${entry%%:*}" "${entry#*:}"
    done
}

function create_folder
{
    local folder=$1 owner=$2
    if [ ! -d "$folder" ]; then
        echo "Creating folder $folder owned by $owner"
        run mkdir -p "$folder"
        run chown "$owner" "$folder"
    else
        echo "Folder $folder already exists"
    fi
}

function configure_swarm
{
    IFS=',' read -r -a NODES_ARRAY <<< "$SWARM_NODES"
    CURRENT_NODE=$(cat /etc/hostname)

    for NODE in "${NODES_ARRAY[@]}"; do

        if [ "$NODE" == "localhost" ]; then
            NODE=$CURRENT_NODE
        fi

        # set the current node as primary, and remove label from other nodes
        # or if there is only one node, just set it as primary
        if [ "$NODE" == "$CURRENT_NODE" ]; then
            echo "Configuring current node ($CURRENT_NODE)"
            run docker node update --label-add $DATABASE_PRIMARY_LABEL $NODE
        elif [ "${#NODES_ARRAY[@]}" -eq 1 ]; then
            echo "Only one node in swarm, configuring current node ($CURRENT_NODE) as primary"
            run docker node update --label-add $DATABASE_PRIMARY_LABEL $NODE
        else
            echo "Configuring other node $NODE"

            # Label format is key=value, so we need to remove the label key only
            DATABASE_PRIMARY_LABEL_KEY=$(echo $DATABASE_PRIMARY_LABEL | cut -d'=' -f1)

            # Remove label, ignore failures when trying to remove label from other nodes
            run docker node update --label-rm $DATABASE_PRIMARY_LABEL_KEY $NODE || true
        fi

        run docker node inspect --pretty $NODE
    done
}

function manual_db_backup
{
    cd "$WORK_DIR"
    bash scripts/db_backup.sh
}

# Run psql (or sh -c with psql) in the postgres image on the platform network, as the admin user.
# The password goes to the container by name (-e PGPASSWORD), never on a command line.
function db_run
{
    # never trace this one: xtrace would print the password assignment
    local -
    set +o xtrace
    PGPASSWORD=$POSTGRES_PASSWORD docker run --rm --network "$DOCKER_NETWORK" -e PGPASSWORD "$@"
}

function restore_if_no_data
{
    DB_NAME_TO_RESTORE=${DB_NAME_TO_RESTORE:-$PREFECT_DATABASE_NAME}
    DB_FILE_TO_RESTORE=${DB_FILE_TO_RESTORE:-$POSTGRES_BACKUP_FOLDER_ON_HOST/last/$DB_NAME_TO_RESTORE-latest.sql.gz}

    echo -e "\nCheck if the (potentially new) database $DB_NAME_TO_RESTORE is empty and a db restore from a backup file $DB_FILE_TO_RESTORE is needed"

    if [ ! -f $DB_FILE_TO_RESTORE ]
    then
        echo "No backup file found at $DB_FILE_TO_RESTORE, skipping restore"
    else
        echo "Found backup file at $DB_FILE_TO_RESTORE, proceeding to check database"
    
        cd $APP_DIR

        if ! docker service ls --filter name=$DB_SERVICE_NAME --format "{{.Image}} {{.Replicas}}" | grep -E "$POSTGRES_IMAGE_AND_TAG [1-9]/[1-9]" > /dev/null
        then
            echo "No running database service $DB_SERVICE_NAME found with $POSTGRES_IMAGE_AND_TAG, starting a new one"
            run su -c "ENV_NAME=$ENV_NAME START_TYPE=db ./start.sh" $USERNAME
        else
            echo "Found database service $DB_SERVICE_NAME with $POSTGRES_IMAGE_AND_TAG"
        fi


        # Check that the database exists
        DB_EXISTS=$(db_run \
            $POSTGRES_IMAGE_AND_TAG \
            psql --host=db --username=$POSTGRES_USER --dbname=postgres -t -c "SELECT 1 FROM pg_database WHERE datname = '$DB_NAME_TO_RESTORE'" | grep -q 1 && echo "yes" || echo "no")

        if [ "$DB_EXISTS" == "no" ]
        then
            echo "Database $DB_NAME_TO_RESTORE does not exist, creating it"
            db_run \
                $POSTGRES_IMAGE_AND_TAG \
                psql --host=db --username=$POSTGRES_USER --dbname=postgres -c "CREATE DATABASE \"$DB_NAME_TO_RESTORE\""
        else
            echo "Database $DB_NAME_TO_RESTORE already exists"
        fi

        # check that the database has zero tables in it
        TABLE_COUNT=$(db_run \
            $POSTGRES_IMAGE_AND_TAG \
            psql --host=db --username=$POSTGRES_USER --dbname=$DB_NAME_TO_RESTORE -t -c "SELECT count(*) FROM information_schema.tables WHERE table_schema = 'public'")

        if [ $TABLE_COUNT -gt 0 ]
        then
            echo -e "\nDatabase $DB_NAME_TO_RESTORE already has $TABLE_COUNT tables in it, skipping restore"
        else
            echo -e "\nDatabase $DB_NAME_TO_RESTORE is empty, proceeding with restore"
    
            echo "DB is empty - Restoring the database $DB_NAME_TO_RESTORE from $DB_FILE_TO_RESTORE"
            run db_run \
                -v $DB_FILE_TO_RESTORE:/tmp/backupfile.sql.gz \
                $POSTGRES_IMAGE_AND_TAG \
                /bin/sh -c "zcat /tmp/backupfile.sql.gz | psql --host=db --username=$POSTGRES_USER --dbname=$DB_NAME_TO_RESTORE"

            echo "Database schema and data restored"
        fi
    fi

    # remove the variables
    unset DB_NAME_TO_RESTORE
    unset DB_FILE_TO_RESTORE
}

function start_app
{
    echo -e "\nStart $PROJECT_NAME in $APP_DIR as $USERNAME"
    cd $APP_DIR
    run su -c "ENV_NAME=$ENV_NAME ./start.sh" $USERNAME
    echo "App has now been started"
}

echo -e "\n=======  [$SCRIPT_NAME] Install on $HOSTNAME to deploy $ENV_NAME as $USER  ======="
verify_args
ensure_has_root
source_env
create_user
install_app
run_hook "$WORK_DIR" post-install-platform
configure_swarm
manual_db_backup
IFS=',' read -r -a restore_dbs <<< "${RESTORE_DATABASES:-$PREFECT_DATABASE_NAME}"
for db in "${restore_dbs[@]}"; do
    [ -n "$db" ] && DB_NAME_TO_RESTORE=$db restore_if_no_data
done

start_app
echo "The platform should be available at https://$PLATFORM_HOST_NAME/ (sign in with keycloak)"
echo "=======  [$SCRIPT_NAME] Completed install of $PROJECT_NAME  ============="