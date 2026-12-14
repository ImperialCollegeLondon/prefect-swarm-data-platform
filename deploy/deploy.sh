#!/bin/bash
set -e

# Deploy the platform, or an app, to a server: build the bundle, copy it over ssh to
# /tmp/deploy-<PROJECT_NAME> and run the work script there with sudo. The bundle is always removed
# from the server afterwards (it holds the environment's secrets), whether the deploy worked or not.
#
#   KEYFILE=~/.ssh/deploy_key SERVER=deploy@myserver ENVIRONMENT=production deploy/deploy.sh
#   KEYFILE=... SERVER=... ENVIRONMENT=production deploy/deploy.sh install-app.sh hello
#   OVERLAY_DIR=/path/to/my-site KEYFILE=... deploy/deploy.sh      # with a site overlay
#
# Arguments: the work script (default install-platform.sh), a file in deploy/scripts here or in
# the overlay, then its arguments (after the environment name, which always comes first).
#
# The bundle is this repository's platform files (compose files, start.sh, stop.sh, keycloak.sh,
# lib, env, config, apps, hooks, deploy/scripts as scripts/, and deploy/envs/ENVIRONMENT only)
# with the same paths from OVERLAY_DIR copied on top, so a site's files win. See
# docs/deploying-the-platform.md and docs/customising.md.
#
# Settings (environment variables):
#   SERVER       user@host to ssh to (default root@localhost); the user needs passwordless sudo
#                for /tmp/deploy-<PROJECT_NAME>/work.sh, unless USE_SUDO=false
#   PORT         ssh port (default 22)
#   KEYFILE      ssh private key
#   ENVIRONMENT  environment name: deploy/envs/<ENVIRONMENT> (required: dev, production, ...)
#   OVERLAY_DIR  a site's own files to deploy on top of these (optional)
#   TMP_DIR      the remote bundle directory (default /tmp/deploy-<PROJECT_NAME>)
#   BUNDLE_ONLY  a local folder: only build the bundle into it (no ssh), to inspect it or to
#                install on this machine with `sudo <folder>/work.sh <ENVIRONMENT> [args]`

PLATFORM_ROOT=$(cd "$(dirname "$0")/.." && pwd)
OVERLAY_DIR=${OVERLAY_DIR:-}
SERVER=${SERVER:-root@localhost}
ENVIRONMENT=${ENVIRONMENT:-}
PORT=${PORT:-22}
USE_SUDO=${USE_SUDO:-true}
WORKSCRIPT=${1:-install-platform.sh}
[ $# -gt 0 ] && shift
WORK_ARGS=("$@")
HOSTNAME=$(cat /etc/hostname 2>/dev/null || hostname)
STAGING=""
REMOTE_CREATED=false

# the platform files a bundle holds (relative to the repository root / OVERLAY_DIR)
BUNDLE_PATHS=(start.sh stop.sh keycloak.sh lib env config apps hooks)

function run
{
    local PS4='Running cmd: '
    local -
    set -o xtrace
    "$@"
}

function check_args
{
    # no default: deploying an environment by mistake as "dev" would skip start.sh's check for
    # the insecure development secrets
    if [ -z "$ENVIRONMENT" ]; then
        echo "ERROR: set ENVIRONMENT, the environment to deploy (deploy/envs/<ENVIRONMENT>)"
        exit 1
    fi
    if ! [[ "$ENVIRONMENT" =~ ^[A-Za-z0-9_-]+$ ]]; then
        echo "ERROR: ENVIRONMENT '$ENVIRONMENT' must be letters, digits, - and _"
        exit 1
    fi
    if [ -n "$OVERLAY_DIR" ]; then
        if [ ! -d "$OVERLAY_DIR" ]; then
            echo "ERROR: OVERLAY_DIR $OVERLAY_DIR is not a directory"
            exit 1
        fi
        OVERLAY_DIR=$(cd "$OVERLAY_DIR" && pwd)
    fi
    if ! [ -x "$(command -v rsync)" ]; then
        echo "ERROR: rsync is not installed on $HOSTNAME" >&2
        exit 1
    fi
}

function check_ssh
{
    SSH_OPTS=(-p "$PORT")
    # a quoted leading ~ is not expanded by the shell, and rsync needs it expanded
    # because the ssh command is passed to it as a %q-escaped string (~ -> \~)
    KEYFILE="${KEYFILE/#\~/$HOME}"
    if [ -n "$KEYFILE" ]; then
        SSH_OPTS+=(-i "$KEYFILE")
    else
        echo "WARNING: No keyfile specified, did you mean to specify command like: KEYFILE=~/folder/id_rsa ./deploy.sh"
    fi
    # rsync takes the ssh command as one string
    RSYNC_SSH="ssh $(printf '%q ' "${SSH_OPTS[@]}")"

    # check we can ssh into the server
    if ! ssh -q -o BatchMode=yes -o ConnectTimeout=5 "${SSH_OPTS[@]}" "$SERVER" "echo 2>&1"; then
        echo "ERROR: Unable to ssh into $SERVER on port $PORT with key $KEYFILE"
        exit 1
    fi
}

# copy the bundle paths that exist under $1 into the staging folder (later sources win)
function add_to_bundle
{
    local src=$1 p
    for p in "${BUNDLE_PATHS[@]}" "deploy/envs/$ENVIRONMENT"; do
        [ -e "$src/$p" ] || continue
        (cd "$src" && rsync -a --relative --exclude=__pycache__ --exclude='*.pyc' "./$p" "$STAGING/")
    done
    local f
    for f in "$src"/docker-compose*.yml; do
        [ -f "$f" ] && cp "$f" "$STAGING/"
    done
    if [ -d "$src/deploy/scripts" ]; then
        mkdir -p "$STAGING/scripts"
        rsync -a "$src/deploy/scripts/" "$STAGING/scripts/"
    fi
}

function build_bundle
{
    STAGING=$(mktemp -d)
    chmod 700 "$STAGING"
    echo "Building the bundle for $ENVIRONMENT from $PLATFORM_ROOT${OVERLAY_DIR:+ with the overlay $OVERLAY_DIR}"
    add_to_bundle "$PLATFORM_ROOT"
    [ -n "$OVERLAY_DIR" ] && add_to_bundle "$OVERLAY_DIR"
    # only its owner may read the bundle (it holds the environment's secrets), here and on the server
    chmod -R go-rwx "$STAGING"

    if [ ! -f "$STAGING/scripts/$WORKSCRIPT" ]; then
        echo "ERROR: WORKSCRIPT $WORKSCRIPT does not exist in deploy/scripts (or OVERLAY_DIR/deploy/scripts)"
        exit 1
    fi
    if [ ! -d "$STAGING/deploy/envs/$ENVIRONMENT" ]; then
        echo "WARNING: there is no deploy/envs/$ENVIRONMENT folder: deploying with the default settings"
    fi

    # shellcheck source=../lib/env.sh
    PROJECT_NAME=$(source "$STAGING/lib/env.sh" && load_env "$STAGING" "$ENVIRONMENT" shared >/dev/null && echo "$PROJECT_NAME")
    if [ -z "$PROJECT_NAME" ]; then
        echo "ERROR: PROJECT_NAME is not set"
        exit 1
    fi
    TMP_DIR=${TMP_DIR:-/tmp/deploy-$PROJECT_NAME}
    REMOTE_SCRIPT_PATH=$TMP_DIR/work.sh
}

function copy_files_to_target
{
    echo -e "\nLogin to $SERVER on port $PORT and create a fresh tmp directory $TMP_DIR"
    # A fresh directory only this ssh user can write to: mkdir without -p fails if anything
    # (another local user's directory, say) took the predictable path after the rm, and then
    # nothing is copied or run.
    run ssh "${SSH_OPTS[@]}" "$SERVER" "rm -rf $(printf '%q' "$TMP_DIR") && mkdir -m 700 $(printf '%q' "$TMP_DIR")"
    REMOTE_CREATED=true

    echo -e "\nCopying the bundle to $SERVER at path $TMP_DIR with ssh"
    run rsync -rt -e "$RSYNC_SSH" "$STAGING/" "$SERVER:$TMP_DIR/"
    echo "Copying work script $WORKSCRIPT to $REMOTE_SCRIPT_PATH on $SERVER"
    run rsync -t -e "$RSYNC_SSH" "$STAGING/scripts/$WORKSCRIPT" "$SERVER:$REMOTE_SCRIPT_PATH"
}

function start_install_on_target
{
    echo -e "\nUse SSH to start $REMOTE_SCRIPT_PATH on $SERVER"
    local args
    args=$(printf ' %q' "$ENVIRONMENT" "${WORK_ARGS[@]}")
    run ssh "${SSH_OPTS[@]}" "$SERVER" chmod u+x "$REMOTE_SCRIPT_PATH"
    if [ "$USE_SUDO" = true ]; then
        run ssh "${SSH_OPTS[@]}" "$SERVER" "sudo $REMOTE_SCRIPT_PATH$args"
    else
        run ssh "${SSH_OPTS[@]}" "$SERVER" "bash $REMOTE_SCRIPT_PATH$args"
    fi
}

# always: the remote bundle and the local staging folder hold the environment's secrets
function cleanup
{
    local rc=$?
    if [ "$REMOTE_CREATED" = true ]; then
        echo "Cleaning up temporary remote directory $TMP_DIR"
        ssh "${SSH_OPTS[@]}" "$SERVER" "rm -rf $(printf '%q' "$TMP_DIR")" || echo "WARNING: could not remove $TMP_DIR on $SERVER"
    fi
    if [ -n "$STAGING" ] && [ -d "$STAGING" ]; then
        rm -rf -- "$STAGING"
    fi
    return $rc
}
trap cleanup EXIT

if [ -n "${BUNDLE_ONLY:-}" ]; then
    check_args
    build_bundle
    # --delete below empties the folder: only into a new or empty one, or an earlier bundle
    if [ -d "$BUNDLE_ONLY" ] && [ -n "$(ls -A "$BUNDLE_ONLY")" ] && [ ! -f "$BUNDLE_ONLY/work.sh" ]; then
        echo "ERROR: BUNDLE_ONLY=$BUNDLE_ONLY is not empty and holds no earlier bundle: choose a new folder"
        exit 1
    fi
    mkdir -p "$BUNDLE_ONLY"
    chmod 700 "$BUNDLE_ONLY"
    rsync -a --delete "$STAGING/" "$BUNDLE_ONLY/"
    # the same layout as on a server, so `sudo $BUNDLE_ONLY/work.sh $ENVIRONMENT` installs locally
    cp "$STAGING/scripts/$WORKSCRIPT" "$BUNDLE_ONLY/work.sh"
    chmod 700 "$BUNDLE_ONLY/work.sh"
    echo "Built the $ENVIRONMENT bundle in $BUNDLE_ONLY (run it with: sudo $BUNDLE_ONLY/work.sh $ENVIRONMENT)"
    exit 0
fi

echo -e "=======  [deploy.sh] Start deployment of $ENVIRONMENT on $HOSTNAME  ======="
check_args
check_ssh
build_bundle
copy_files_to_target
start_install_on_target
echo -e "\n=======  [deploy.sh] Deployment completed  =======\n"
