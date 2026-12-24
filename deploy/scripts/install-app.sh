#!/bin/bash
set -e

# Deploy one app (a set of Prefect flows in a docker image) to the platform. deploy.sh copies
# the bundle to /tmp/deploy-<PROJECT_NAME> on the server, this script to work.sh, and runs it:
#
#   sudo /tmp/deploy-<PROJECT_NAME>/work.sh ENV_NAME APP_NAME
#
# Stage 1, as root: create the app's run user and data folders, run hooks/app-<APP>-stage1.sh.
# Stage 2, as DEPLOY_USER (in the docker group): back up the databases, stop stale flow run
# containers, pull the app's images on every swarm node, run the app's one-shot deploy
# container (which registers the flows with Prefect), check it succeeded, remove old image
# versions and run hooks/app-<APP>-post-deploy.sh.
#
# Only the shared and this app's settings are loaded (lib/env.sh, app scope), and the deploy
# container gets only those (never a platform secret), see docs/deploying-flows.md.

ENV_NAME=$1
APP=$2
STAGE=${3:-stage1}
SCRIPT_PATH="$(cd "$(dirname "$0")" && pwd)/$(basename "$0")"
# the bundle: this script's folder (work.sh), or its parent when a site's own work script runs
# scripts/install-app.sh, e.g. a wrapper: exec bash "$(dirname "$0")/scripts/install-app.sh" "$1" myapp
WORK_DIR=$(dirname "$SCRIPT_PATH")
[ -f "$WORK_DIR/lib/env.sh" ] || WORK_DIR=$(dirname "$WORK_DIR")
HOSTNAME=$(cat /etc/hostname)

# shellcheck source=../../lib/env.sh
source "$WORK_DIR/lib/env.sh"
# shellcheck source=../../lib/docker.sh
source "$WORK_DIR/lib/docker.sh"
# shellcheck source=deploy-utils.sh
source "$WORK_DIR/scripts/deploy-utils.sh"

function run
{
    local PS4='Running cmd: '
    local -
    set -o xtrace
    "$@"
}

function verify_args
{
    if [ -z "$ENV_NAME" ] || [ -z "$APP" ]; then
        echo "Usage: $0 ENV_NAME APP_NAME (APP_NAME is a folder in apps/)"
        exit 1
    fi
    if ! [[ "$APP" =~ ^[a-z0-9][a-z0-9_-]*$ ]]; then
        echo "ERROR: app name '$APP' must be lower case letters, digits, - and _"
        exit 1
    fi
    if [ ! -f "$WORK_DIR/apps/$APP/app.env" ]; then
        echo "ERROR: there is no app '$APP': $WORK_DIR/apps/$APP/app.env is missing"
        exit 1
    fi
}

function load_app_env
{
    load_env "$WORK_DIR" "$ENV_NAME" app "$APP"
    local name
    for name in APP_IMAGE APP_IMAGE_TAG APP_DEPLOY_COMMAND; do
        if [ -z "${!name}" ]; then
            echo "ERROR: $name is not set for app $APP (apps/$APP/app.env or deploy/envs/$ENV_NAME/apps/$APP.env)"
            exit 1
        fi
    done
}

# ==================== Stage 1 (root) ====================

function ensure_has_root
{
    if [ "$EUID" -ne 0 ]; then
        echo "Please run as root"
        exit 1
    fi
}

# The deploy user runs stage 2; the app's run user (APP_RUN_USER, optional) owns its data folders.
function create_users
{
    echo -e "\nCreating user $DEPLOY_USER ($DEPLOY_UID) if missing, in the docker group"
    id -u "$DEPLOY_USER" &>/dev/null || run useradd "$DEPLOY_USER" -m -u "$DEPLOY_UID"
    getent group docker &>/dev/null || run groupadd docker
    run usermod -a -G docker "$DEPLOY_USER"

    if [ -n "$APP_RUN_USER" ]; then
        echo "Creating the app's user $APP_RUN_USER (${APP_RUN_UID:-any uid}) if missing"
        if ! id -u "$APP_RUN_USER" &>/dev/null; then
            run useradd "$APP_RUN_USER" -m ${APP_RUN_UID:+-u "$APP_RUN_UID"}
        fi
    fi
}

# APP_DATA_FOLDERS: comma separated path[:owner] (owner a user or uid[:gid]); the owner defaults
# to APP_RUN_USER, else DEPLOY_USER. Existing folders are never changed.
function create_data_folders
{
    local entry folder owner
    IFS=',' read -r -a entries <<< "${APP_DATA_FOLDERS:-}"
    for entry in "${entries[@]}"; do
        [ -z "$entry" ] && continue
        folder=${entry%%:*}
        owner=${APP_RUN_USER:-$DEPLOY_USER}
        [ "$folder" != "$entry" ] && owner=${entry#*:}
        if [ ! -d "$folder" ]; then
            echo "Creating data folder $folder owned by $owner"
            run mkdir -p "$folder"
            run chown -R "$owner" "$folder"
        else
            echo "Data folder $folder already exists"
        fi
    done
}

# The bundle belongs to the ssh user (who removes it after the deploy) and only they can read it:
# let the deploy user's group read it too, for stage 2.
function share_bundle_with_deploy_user
{
    run chgrp -R "$(id -gn "$DEPLOY_USER")" "$WORK_DIR"
    run chmod -R g+rX,g-w,o= "$WORK_DIR"
}

# ==================== Stage 2 (DEPLOY_USER) ====================

# Back up the platform databases before changing anything. Uses the installed platform's
# settings (APP_DIR, with the real database password) when the platform has been installed on
# this server, otherwise the bundle's. In a subshell, so no platform secret reaches this shell.
function backup_databases
{
    # this deploy's own SKIP_BACKUP (app or shared settings, e.g. a workflow's input) wins over
    # the platform's
    local skip=${SKIP_BACKUP:-0}
    if [ "$skip" = 1 ]; then
        echo "Skipping the database backup (SKIP_BACKUP=1)"
        return
    fi
    (
        # the platform's own settings, with its secrets, are the installed ones: this bundle's
        # platform settings only say where the platform is installed (PLATFORM_SHARED_STORAGE_ON_HOST)
        load_env "$WORK_DIR" "$ENV_NAME" platform >/dev/null
        if [ ! -r "$APP_DIR/lib/env.sh" ] || [ ! -r "$APP_DIR/env/platform.env" ]; then
            echo "ERROR: no installed platform in $APP_DIR to back up. Deploy the platform first, set"
            echo "PLATFORM_SHARED_STORAGE_ON_HOST in deploy/envs/$ENV_NAME/platform.env to where it is installed,"
            echo "or skip the backup with SKIP_BACKUP=1"
            exit 1
        fi
        echo "Using the installed platform settings in $APP_DIR for the backup"
        load_env "$APP_DIR" "$ENV_NAME" platform >/dev/null
        SKIP_BACKUP=0 bash "$WORK_DIR/scripts/db_backup.sh"
    )
}

# image:tag of every image the app uses: APP_IMAGE:APP_IMAGE_TAG then APP_EXTRA_IMAGES
function app_images
{
    echo "$APP_IMAGE:$APP_IMAGE_TAG"
    local img
    for img in ${APP_EXTRA_IMAGES:-}; do
        echo "$img"
    done
}

function pull_images
{
    local -a images=()
    local img
    while IFS= read -r img; do
        # an image built on the server (tag local-dev) is never pulled
        [[ "$(_image_tag "$img")" == *local-dev* ]] && continue
        images+=("$img")
    done < <(app_images)
    if [ "${#images[@]}" -eq 0 ]; then
        echo "Only local-dev images, nothing to pull"
        return
    fi
    printf '%s\n' "${APP_PACKAGE_KEY:-}" | docker_login_and_pull "${images[@]}"
}

# Write the deploy container's environment: every variable the shared and app settings files set
# (names from the files, values as loaded and expanded), except the APP_* settings of the deploy
# itself and APP_DEPLOY_ENV_EXCLUDE; plus ENV_NAME and PREFECT_API_URL (the platform's API).
function write_deploy_env_file
{
    local file=$1 name value
    : > "$file"
    for name in $(env_var_names "$WORK_DIR" "$ENV_NAME" app "$APP"); do
        case "$name" in APP_*|PREFECT_API_URL|ENV_NAME) continue ;; esac
        [[ " ${APP_DEPLOY_ENV_EXCLUDE:-} " == *" $name "* ]] && continue
        [ -z "${!name+x}" ] && continue
        value=${!name}
        if [[ "$value" == *$'\n'* ]]; then
            echo "ERROR: $name has a line break, which a docker env file cannot hold"
            exit 1
        fi
        printf '%s=%s\n' "$name" "$value" >> "$file"
    done
    printf 'ENV_NAME=%s\nPREFECT_API_URL=%s\n' "$ENV_NAME" "$PREFECT_INTERNAL_API_URL" >> "$file"
    echo "The deploy container gets these variables: $(cut -d= -f1 "$file" | tr '\n' ' ')"
}

function run_deploy_container
{
    local env_file
    env_file=$(umask 077 && mktemp)
    # shellcheck disable=SC2064
    trap "rm -f '$env_file'" EXIT
    write_deploy_env_file "$env_file"

    local -a volume_args=()
    local volume
    IFS=',' read -r -a volumes <<< "${APP_DEPLOY_VOLUMES:-}"
    for volume in "${volumes[@]}"; do
        [ -n "$volume" ] && volume_args+=(-v "$volume")
    done

    echo -e "\nRunning the deploy container $APP_IMAGE:$APP_IMAGE_TAG: $APP_DEPLOY_COMMAND"
    local exit_code=0
    run_container \
        --network "$DOCKER_NETWORK" \
        --env-file "$env_file" \
        "${volume_args[@]}" \
        --entrypoint "${APP_DEPLOY_SHELL:-/bin/sh}" \
        "$APP_IMAGE:$APP_IMAGE_TAG" \
        -c "$APP_DEPLOY_COMMAND" 2>&1 || exit_code=$?
    rm -f "$env_file"

    if [ "$exit_code" -eq 0 ]; then
        echo "App $APP deployed successfully"
    else
        echo "App $APP deployment failed (the deploy container exited with $exit_code)"
        exit 1
    fi
}

function cleanup_old_images
{
    local -a images=()
    local img
    while IFS= read -r img; do
        [[ "$(_image_tag "$img")" == *local-dev* ]] && continue
        images+=("$img")
    done < <(app_images)
    if [ "${#images[@]}" -eq 0 ]; then
        echo "Skipping image cleanup for local-dev images"
        return
    fi
    swarm_cleanup_old_images "${images[@]}"
}

# The last step: every image of the app is still on every node (the pull put them there, and the
# cleanup of old versions must not have taken them away), so flow runs never have to pull
function verify_images_on_all_nodes
{
    local -a images=()
    local img
    while IFS= read -r img; do
        [[ "$(_image_tag "$img")" == *local-dev* ]] && continue
        images+=("$img")
    done < <(app_images)
    if [ "${#images[@]}" -eq 0 ]; then
        return
    fi
    swarm_verify_images "${images[@]}"
}

echo "=======  [install-app.sh] Install app $APP on $HOSTNAME ($ENV_NAME env, $STAGE as $USER)  ======="
verify_args
load_app_env

if [ "$STAGE" == "stage1" ]; then
    ensure_has_root
    create_users
    create_data_folders
    run_hook "$WORK_DIR" "app-$APP-stage1"
    share_bundle_with_deploy_user
    run su -c "bash '$SCRIPT_PATH' '$ENV_NAME' '$APP' stage2" "$DEPLOY_USER"
elif [ "$STAGE" == "stage2" ]; then
    cd "$WORK_DIR"
    backup_databases
    stop_stale_containers "$APP_IMAGE"
    pull_images
    run_deploy_container
    cleanup_old_images
    verify_images_on_all_nodes
    run_hook "$WORK_DIR" "app-$APP-post-deploy"
else
    echo "ERROR: unknown stage $STAGE"
    exit 1
fi
echo "=======  [install-app.sh] Completed $STAGE of app $APP on $HOSTNAME  ======="
