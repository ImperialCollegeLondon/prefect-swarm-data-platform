#!/bin/bash
set -e

# Deploy (or update) the platform stack with docker stack deploy and configure it.
#
# Example:   $ ./start.sh                   # the dev environment
# Example:   $ ENV_NAME=test ./start.sh     # with the test environment (deploy/envs/test)
# Example:   $ START_TYPE=db ./start.sh     # only the database (prefect scaled to 0)
# Example:   $ START_TYPE=config ./start.sh # print the stack it would deploy, change nothing
#
# Settings come from the platform scope of lib/env.sh: env/shared.env, env/platform.env, the
# site's env/site/*.env and deploy/envs/$ENV_NAME/{shared,platform}.env.

# extra arguments are passed on to docker stack deploy
ARGS=("$@")
# Allow override of env name by ENV variable. NOTE: The following line gets replaced during deployment.
DEFAULT_ENV_NAME=dev
export ENV_NAME=${ENV_NAME:-$DEFAULT_ENV_NAME}
START_TYPE=${START_TYPE:-full}  # full, db or config
SCRIPT_DIR=$(cd "$(dirname "$0")" && pwd)
cd "$SCRIPT_DIR"
# shellcheck source=lib/env.sh
source "$SCRIPT_DIR/lib/env.sh"

function run
{
    local PS4='Running cmd: '
    local -
    set -o xtrace

    "$@"
}

# The compose files put database passwords into connection URLs, where characters such as
# @ / : # ? % + must be percent-encoded. Export <NAME>_URLENCODED for each, for those URLs to use.
# The password goes in through the environment, never on a command line.
function url_encode_passwords
{
    local var
    for var in PREFECT_DATABASE_PASSWORD HELIOPUDDLE_DATABASE_PASSWORD; do
        local encoded
        encoded=$(URL_ENCODE_VALUE="${!var-}" python3 -c \
            "import os, urllib.parse; print(urllib.parse.quote(os.environ['URL_ENCODE_VALUE'], safe=''))") \
            || { echo "ERROR: could not URL-encode $var (is python3 installed?)" >&2; exit 1; }
        export "${var}_URLENCODED=$encoded"
    done
}

function load_env_variables
{
    load_env "$SCRIPT_DIR" "$ENV_NAME" platform
    url_encode_passwords
    PULL_IMAGES=${PULL_IMAGES:-true}
    echo -e "\nStarting on $HOSTNAME for $ENV_NAME environment (running as $USER in $PWD)  ======="
}

function is_true
{
    case "${1,,}" in
        1|true|yes|on) return 0 ;;
        *) return 1 ;;
    esac
}

# Sets COMPOSE_FILES, the compose files to deploy (merged in order): docker-compose.yml, the
# optional add-ons switched on by their settings, then EXTRA_COMPOSE_FILES. An add-on that is off
# is left out entirely, so no container of it runs (and --prune removes one left from an earlier
# deploy).
function select_compose_files
{
    COMPOSE_FILES=("docker-compose.yml")
    if is_true "$APIKEY_AUTH_ENABLED"; then
        echo "API keys enabled (APIKEY_AUTH_ENABLED=$APIKEY_AUTH_ENABLED): deploying docker-compose.apikey.yml"
        COMPOSE_FILES+=("docker-compose.apikey.yml")
    else
        echo "API keys disabled (APIKEY_AUTH_ENABLED=$APIKEY_AUTH_ENABLED): not deploying the apikey-auth service"
    fi
    if is_true "$FILES_ENABLED"; then
        echo "Files enabled (FILES_ENABLED=$FILES_ENABLED): deploying docker-compose.files.yml"
        COMPOSE_FILES+=("docker-compose.files.yml")
    fi
    if [ -n "$DB_PUBLISH_PORT" ]; then
        echo "Publishing the database on host port $DB_PUBLISH_PORT (docker-compose.db-port.yml)"
        COMPOSE_FILES+=("docker-compose.db-port.yml")
    fi
    local extra
    for extra in $EXTRA_COMPOSE_FILES; do
        if [ ! -f "$extra" ]; then
            echo "ERROR: EXTRA_COMPOSE_FILES names $extra, which does not exist in $PWD"
            exit 1
        fi
        COMPOSE_FILES+=("$extra")
    done
    echo "Compose files: ${COMPOSE_FILES[*]}"
}

function pull_images
{
    if [ "$PULL_IMAGES" != "true" ]; then
        echo "Skipping pulling of images because PULL_IMAGES is set to '$PULL_IMAGES'"
        return
    fi
    echo -e "\nPulling containers for '$ENV_NAME' environment with docker compose pull"
    run docker compose "${COMPOSE_FILES[@]/#/--file=}" pull
}

function ensure_folders
{
    echo "Ensuring required folders exist..."

    REQUIRED_FOLDERS=(
        "$PLATFORM_SHARED_STORAGE_ON_HOST"
        "$POSTGRES_BACKUP_FOLDER_ON_HOST"
        "$PREFECT_DATA_VOLUME_ON_HOST"
        "$PGADMIN_DATA_VOLUME_ON_HOST"
    )

    for folder in "${REQUIRED_FOLDERS[@]}"; do
        if [ ! -d "$folder" ]; then
            echo "folder $folder does not exist. Perhaps run install-platform.sh via deploy.sh"
            exit 1
        fi
    done
}

# Run tls_cert.py (in the prefect image, which ships python + cryptography) as root, with the
# certificate and key bind mounted read only. --mount (unlike -v) errors instead of silently
# creating a directory when the source is missing, and running as root means a key file that
# only root can read on the host is still checked.
function tls_cert_tool
{
    local action=$1 cert=$2 key=$3
    local mode=readonly
    [ "$action" == "generate" ] && mode=""
    docker run --rm --user 0 \
        --mount "type=bind,source=$SCRIPT_DIR/config/tls/tls_cert.py,target=/tls_cert.py,readonly" \
        -e PLATFORM_NAME \
        --mount "type=bind,source=$(dirname "$cert"),target=/tls/cert${mode:+,$mode}" \
        --mount "type=bind,source=$(dirname "$key"),target=/tls/key${mode:+,$mode}" \
        prefecthq/prefect:${PREFECT_IMAGE_TAG} \
        python /tls_cert.py "$action" \
            --cert "/tls/cert/$(basename "$cert")" --key "/tls/key/$(basename "$key")" \
            --hosts "$TLS_HOST_NAMES" --cert-label "$cert" --key-label "$key"
}

# Make sure traefik has a valid certificate for every public host name before deploying, and
# set TRAEFIK_TLS_CERT_FILE/TRAEFIK_TLS_KEY_FILE for docker-compose.yml to mount.
function ensure_tls_certificate
{
    echo -e "\nChecking TLS certificate for $TLS_HOST_NAMES"
    if [ -z "$TLS_CERT_FILE" ] && [ -z "$TLS_KEY_FILE" ]; then
        TRAEFIK_TLS_CERT_FILE=$TLS_SELF_SIGNED_DIR/tls.crt
        TRAEFIK_TLS_KEY_FILE=$TLS_SELF_SIGNED_DIR/tls.key
        echo "TLS_CERT_FILE/TLS_KEY_FILE not set, using a self-signed certificate in $TLS_SELF_SIGNED_DIR"
        mkdir -p "$TLS_SELF_SIGNED_DIR"
        if [ -f "$TRAEFIK_TLS_CERT_FILE" ] && tls_cert_tool check "$TRAEFIK_TLS_CERT_FILE" "$TRAEFIK_TLS_KEY_FILE"; then
            echo "Existing self-signed certificate is still valid"
        else
            echo "Generating a new self-signed certificate"
            tls_cert_tool generate "$TRAEFIK_TLS_CERT_FILE" "$TRAEFIK_TLS_KEY_FILE"
            tls_cert_tool check "$TRAEFIK_TLS_CERT_FILE" "$TRAEFIK_TLS_KEY_FILE"
        fi
    elif [ -z "$TLS_CERT_FILE" ] || [ -z "$TLS_KEY_FILE" ]; then
        echo "ERROR: set both TLS_CERT_FILE and TLS_KEY_FILE (or neither, for a self-signed certificate)"
        exit 1
    else
        TRAEFIK_TLS_CERT_FILE=$TLS_CERT_FILE
        TRAEFIK_TLS_KEY_FILE=$TLS_KEY_FILE
        if ! tls_cert_tool check "$TRAEFIK_TLS_CERT_FILE" "$TRAEFIK_TLS_KEY_FILE"; then
            echo "ERROR: TLS certificate TLS_CERT_FILE=$TLS_CERT_FILE / TLS_KEY_FILE=$TLS_KEY_FILE is missing or invalid (see above), not deploying"
            exit 1
        fi
    fi
    export TRAEFIK_TLS_CERT_FILE TRAEFIK_TLS_KEY_FILE
}

# The value VAR gets from the default settings files alone (env/platform.env, then the site's
# env/site/platform.env), i.e. without any environment's overrides.
function default_value
{
    local name=$1
    (
        set -o allexport
        # shellcheck disable=SC1091
        source env/shared.env
        [ -f env/site/shared.env ] && source env/site/shared.env
        # shellcheck disable=SC1091
        source env/platform.env
        [ -f env/site/platform.env ] && source env/site/platform.env
        printf '%s' "${!name}"
    )
}

# Outside dev and ci, refuse to deploy while a secret still has its insecure default value
# (ALLOW_DEFAULT_SECRETS=true makes it a warning).
function check_default_secrets
{
    if [ "$ENV_NAME" == "dev" ] || [ "$ENV_NAME" == "ci" ]; then
        return
    fi
    local name found=0
    local -a names=()
    read -r -a names <<< "$SECRET_VARS_TO_CHECK $EXTRA_SECRET_VARS_TO_CHECK"
    for name in "${names[@]}"; do
        if [[ "$name" == HELIOPUDDLE_* ]] && ! is_true "$FILES_ENABLED"; then
            continue
        fi
        if [ -n "${!name}" ] && [ "$(default_value "$name")" == "${!name}" ]; then
            echo "WARNING: $name still has its insecure default value in the $ENV_NAME environment"
            found=1
        fi
    done
    if [ $found -eq 1 ] && ! is_true "$ALLOW_DEFAULT_SECRETS"; then
        echo "ERROR: set the secrets above for the $ENV_NAME environment (deploy/envs/$ENV_NAME/platform.env," \
             "usually written by your deploy workflow), or set ALLOW_DEFAULT_SECRETS=true to deploy anyway"
        exit 1
    fi
}

# psql as the admin user. Passwords go to the container by name (-e NAME), never on a command
# line (where ps would show them); never traced.
function run_psql
{
    local -
    set +o xtrace
    PGPASSWORD=$POSTGRES_PASSWORD docker run --rm -i --network $DOCKER_NETWORK \
        -e PGPASSWORD -e APP_DB_PASSWORD $POSTGRES_IMAGE_AND_TAG \
        psql --host=db --username=$POSTGRES_USER --dbname=postgres -v ON_ERROR_STOP=1 "$@"
}

# Keycloak, heliopuddle (Files) and the APP_DATABASES keep their data in the shared postgres.
# config/db/init-database-and-users.sh only runs when the database is first created, so create
# their roles and databases here, which also covers existing installations. Idempotent, and keeps
# the role passwords in sync.
function ensure_app_database
{
    local user=$1 db=$3
    local -x APP_DB_PASSWORD=$2
    echo -e "\nEnsuring database $db and user $user exist"
    run_psql -v user="$user" -v db="$db" <<'EOSQL'
\getenv pw APP_DB_PASSWORD
SELECT format('CREATE ROLE %I LOGIN', :'user') WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = :'user')\gexec
SELECT format('ALTER ROLE %I WITH LOGIN PASSWORD %L', :'user', :'pw')\gexec
SELECT format('CREATE DATABASE %I OWNER %I', :'db', :'user') WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = :'db')\gexec
EOSQL
    echo "database $db is ready"
}

function ensure_app_databases
{
    MAX_RETRIES=18
    RETRY_COUNT=0
    until run_psql -tc "SELECT 1" &>/dev/null || [ $RETRY_COUNT -ge $MAX_RETRIES ]
    do
        echo "Waiting for db to accept connections..."
        sleep 10
        RETRY_COUNT=$((RETRY_COUNT + 1))
    done

    ensure_app_database "$KEYCLOAK_DATABASE_USER" "$KEYCLOAK_DATABASE_PASSWORD" "$KEYCLOAK_DATABASE_NAME"
    if is_true "$FILES_ENABLED"; then
        ensure_app_database "$HELIOPUDDLE_DATABASE_USER" "$HELIOPUDDLE_DATABASE_PASSWORD" "$HELIOPUDDLE_DATABASE_NAME"
    fi
    # APP_DATABASES: USER_VAR:PASSWORD_VAR:DBNAME_VAR triples naming variables
    local triple user_var pw_var db_var
    for triple in $APP_DATABASES; do
        IFS=: read -r user_var pw_var db_var <<< "$triple"
        if [ -z "$db_var" ] || [ -z "${!user_var}" ] || [ -z "${!pw_var}" ] || [ -z "${!db_var}" ]; then
            echo "ERROR: APP_DATABASES entry '$triple' must be USER_VAR:PASSWORD_VAR:DBNAME_VAR naming set variables"
            exit 1
        fi
        ensure_app_database "${!user_var}" "${!pw_var}" "${!db_var}"
    done
}

function configure_keycloak
{
    echo -e "\nConfiguring keycloak realm $KEYCLOAK_REALM (waits for keycloak to start)"
    run ./keycloak.sh configure
}

function pgadmin_setup
{
    docker exec -i "$PGADMIN_CONTAINER" /venv/bin/python3 /pgadmin4/setup.py "$@" 2> >(grep -v -i sshtunnel >&2)
}

# pgAdmin only learns about people when they first sign in (through keycloak), so create the
# platform admin up front as a pgAdmin Administrator. With keycloak the pgAdmin user name is the
# email. A newly created admin also gets the platform database registered as a shared server,
# which every pgAdmin user sees.
function configure_pgadmin
{
    echo -e "\nConfiguring pgAdmin administrator $PLATFORM_ADMIN_EMAIL"
    MAX_RETRIES=30
    RETRY_COUNT=0
    until PGADMIN_CONTAINER=$(docker ps -q --filter "label=com.docker.swarm.service.name=${PROJECT_NAME}_pgadmin_service" --filter health=healthy | head -n 1) \
            && [ -n "$PGADMIN_CONTAINER" ] || [ $RETRY_COUNT -ge $MAX_RETRIES ]
    do
        echo "Waiting for pgadmin to be healthy..."
        sleep 10
        RETRY_COUNT=$((RETRY_COUNT + 1))
    done
    if [ -z "$PGADMIN_CONTAINER" ]; then
        echo "ERROR: pgadmin did not become healthy after $((MAX_RETRIES * 10)) seconds"
        run docker service ps --no-trunc ${PROJECT_NAME}_pgadmin_service
        exit 1
    fi

    local users
    users=$(pgadmin_setup get-users --username "$PLATFORM_ADMIN_EMAIL" --auth-source oauth2 --json)
    if [ "$(echo $users)" == "[]" ]; then
        pgadmin_setup add-external-user "$PLATFORM_ADMIN_EMAIL" --auth-source oauth2 --email "$PLATFORM_ADMIN_EMAIL" --admin --json
        cat <<EOJSON | docker exec -i "$PGADMIN_CONTAINER" sh -c 'cat > /tmp/platform-servers.json'
{"Servers": {"1": {"Name": "$PGADMIN_SERVER_NAME", "Group": "Platform", "Host": "db", "Port": 5432,
 "MaintenanceDB": "postgres", "Username": "$POSTGRES_USER", "SSLMode": "prefer", "Shared": true}}}
EOJSON
        pgadmin_setup load-servers /tmp/platform-servers.json --user "$PLATFORM_ADMIN_EMAIL" --auth-source oauth2
    else
        pgadmin_setup update-external-user "$PLATFORM_ADMIN_EMAIL" --auth-source oauth2 --admin --active --json
    fi
    echo "pgAdmin administrator $PLATFORM_ADMIN_EMAIL is ready"
}

function start_db
{
    echo -e "\nSetting 0 replicas for prefect servers so servers do not start but DB does"
    PREFECT_SERVER_REPLICAS=0 PREFECT_WORKER_REPLICAS=0 PREFECT_SERVER_SERVICES_REPLICAS=0 start_app
}

function start_app
{
    echo -e "\nStart app with docker stack deploy for ${COMPOSE_FILES[*]}"
    run docker stack deploy \
                        "${COMPOSE_FILES[@]/#/--compose-file=}" \
                        --prune \
                        "${ARGS[@]}" \
                        $PROJECT_NAME

    echo "Waiting for DB/Prefect service to start..."
    sleep 35 # wait for db to start and become healthy (30s)

    # check the db service is now running in the swarm before proceeding, if not, exit with error
    MAX_RETRIES=12
    RETRY_COUNT=0
    until { task_ids=$(docker service ps $DB_SERVICE_NAME -f desired-state=Running -q 2>/dev/null) && [ -n "$task_ids" ] && docker inspect --format "{{ .Status.State }} {{.Status.Message}}" $task_ids 2>/dev/null | grep -q running; } || [ $RETRY_COUNT -ge $MAX_RETRIES ]
    do
        echo "Waiting for db service to be running in the swarm..."
        sleep 10
        RETRY_COUNT=$((RETRY_COUNT + 1))
    done

    if [ $RETRY_COUNT -ge $MAX_RETRIES ]
    then
        echo "ERROR: db service did not become running in the swarm after $((MAX_RETRIES * 10)) seconds"
        run docker service ps --no-trunc $DB_SERVICE_NAME
        exit 1
    else
        echo "db service is running in the swarm"
    fi

    ensure_app_databases

    if [ "$START_TYPE" == "full" ]; then
        # Wait for the Prefect API to be healthy. The prefect container crashes repeatedly
        # until the DB migration completes (migrate service sleeps 80s before running), so
        # checking the API health directly is more reliable than checking the swarm task state.
        MAX_RETRIES=30
        RETRY_COUNT=0
        until docker run --rm --network $DOCKER_NETWORK \
            prefecthq/prefect:${PREFECT_IMAGE_TAG} \
            python3 -c "import urllib.request,sys; r=urllib.request.urlopen('http://prefect:${PREFECT_PORT}/api/health',timeout=10); sys.exit(0 if r.status==200 else 1)" \
            &>/dev/null || [ $RETRY_COUNT -ge $MAX_RETRIES ]
        do
            echo "Waiting for prefect service to be running in the swarm..."
            sleep 10
            RETRY_COUNT=$((RETRY_COUNT + 1))
        done

        if [ $RETRY_COUNT -ge $MAX_RETRIES ]
        then
            echo "ERROR: prefect service did not become running in the swarm after $((MAX_RETRIES * 10)) seconds"
            run docker service ps --no-trunc ${PROJECT_NAME}_prefect
            exit 1
        else
            echo "prefect service is running in the swarm"
        fi

        # Ensure the $PREFECT_DEFAULT_WORK_POOL work pool exists. Pipeline deploys need it present
        # immediately after start.sh returns; the prefect-worker auto-creates it after
        # its 80s startup delay, which may be too late.
        # Check via HTTP API (genuine 404) then create via CLI (populates the docker
        # type's base job template correctly, including the image variable).
        POOL_CHECK=$(docker run --rm --network $DOCKER_NETWORK \
            prefecthq/prefect:${PREFECT_IMAGE_TAG} \
            python3 -c "
import urllib.request, sys
try:
    urllib.request.urlopen('http://prefect:${PREFECT_PORT}/api/work_pools/${PREFECT_DEFAULT_WORK_POOL}', timeout=10)
    print('exists')
except urllib.error.HTTPError as e:
    if e.code == 404:
        print('not-found')
    else:
        print(f'error-{e.code}', file=sys.stderr); sys.exit(1)
except Exception as e:
    print(f'error: {e}', file=sys.stderr); sys.exit(1)
") || { echo "ERROR: Could not check work pool status" >&2; exit 1; }
        if [ "$POOL_CHECK" = "not-found" ]; then
            # a prefect-worker may create it between the check and here, which is fine
            docker run --rm --network $DOCKER_NETWORK \
                -e PREFECT_API_URL=http://prefect:${PREFECT_PORT}/api \
                -e POOL="$PREFECT_DEFAULT_WORK_POOL" \
                prefecthq/prefect:${PREFECT_IMAGE_TAG} \
                sh -c 'out=$(prefect work-pool create "$POOL" --type docker 2>&1); rc=$?; echo "$out"; [ $rc -eq 0 ] || echo "$out" | grep -q "already exists"'
            echo "Created $PREFECT_DEFAULT_WORK_POOL work pool"
        else
            echo "$PREFECT_DEFAULT_WORK_POOL work pool already exists"
        fi
        # The work queues the prefect-worker service polls (its command in docker-compose.yml).
        # A worker polling a queue that does not exist gets no flow runs at all, from any of its
        # queues, so create them (an existing queue is left as it is).
        docker run --rm --network $DOCKER_NETWORK \
            prefecthq/prefect:${PREFECT_IMAGE_TAG} \
            python3 -c "
import json, sys, urllib.error, urllib.request
for queue in ('default', 'high-priority', 'low-small', 'low-big'):
    req = urllib.request.Request(
        'http://prefect:${PREFECT_PORT}/api/work_pools/${PREFECT_DEFAULT_WORK_POOL}/queues',
        data=json.dumps({'name': queue}).encode(), headers={'Content-Type': 'application/json'})
    try:
        urllib.request.urlopen(req, timeout=10)
        print(f'Created work queue {queue}')
    except urllib.error.HTTPError as e:
        if e.code != 409:
            print(f'ERROR: could not create work queue {queue}: {e.code}', file=sys.stderr); sys.exit(1)
" || { echo "ERROR: Could not create the work queues" >&2; exit 1; }
        echo "$PREFECT_DEFAULT_WORK_POOL work pool is ready"

        configure_keycloak
        configure_pgadmin
    fi

    # output the state of the stack services
    run docker stack ps -f "desired-state=running" "$PROJECT_NAME" --no-trunc

    # poll to see if the db is queryable
    MAX_RETRIES=12
    RETRY_COUNT=0
    until run_psql -t \
            -c "SELECT 1 FROM pg_database WHERE datname = 'postgres'" 2>/dev/null | grep -q 1 || [ $RETRY_COUNT -ge $MAX_RETRIES ]
    do
        echo "Waiting for db service to be available in the network..."
        sleep 10
        RETRY_COUNT=$((RETRY_COUNT + 1))
    done

    # check if we exited because of timeout
    if [ $RETRY_COUNT -ge $MAX_RETRIES ]
    then
        echo "ERROR: db service did not become available in the network after $((MAX_RETRIES * 10)) seconds"
        exit 1
    else
        echo "db service is available"
    fi

}


# START_TYPE=config: the merged stack (docker stack config) this environment would deploy, with
# every variable filled in, on stdout. Changes nothing: no folders, certificate or deploy.
function print_config
{
    TRAEFIK_TLS_CERT_FILE=${TLS_CERT_FILE:-$TLS_SELF_SIGNED_DIR/tls.crt}
    TRAEFIK_TLS_KEY_FILE=${TLS_KEY_FILE:-$TLS_SELF_SIGNED_DIR/tls.key}
    export TRAEFIK_TLS_CERT_FILE TRAEFIK_TLS_KEY_FILE
    docker stack config "${COMPOSE_FILES[@]/#/--compose-file=}"
}

if [ "$START_TYPE" == "config" ]; then
    { load_env_variables; select_compose_files; } >&2
    print_config
    exit 0
fi

echo -e "\n=======  [start.sh] Running $START_TYPE startup for $ENV_NAME environment  ======="
load_env_variables
select_compose_files
check_default_secrets
ensure_folders
ensure_tls_certificate
pull_images
run_hook "$SCRIPT_DIR" pre-start

if [ "$START_TYPE" == "db" ]; then
    start_db
else
    start_app
    run_hook "$SCRIPT_DIR" post-start
fi
echo -e "\n=======  [start.sh] Done  ======="
