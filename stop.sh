#!/bin/bash
set -e

# Removes the platform stack (every service of it). The data is kept: the database, prefect,
# pgAdmin and Files data live in folders under PLATFORM_SHARED_STORAGE_ON_HOST, which this
# never touches. Start it again with ./start.sh.
#
# Example:   $ ./stop.sh                    # the dev environment
# Example:   $ ENV_NAME=test ./stop.sh      # the test environment

# Allow override of env name by ENV variable. NOTE: The following line gets replaced during deployment.
DEFAULT_ENV_NAME=dev
export ENV_NAME=${ENV_NAME:-$DEFAULT_ENV_NAME}

SCRIPT_DIR=$(cd "$(dirname "$0")" && pwd)
cd "$SCRIPT_DIR"
# shellcheck source=lib/env.sh
source "$SCRIPT_DIR/lib/env.sh"
load_env "$SCRIPT_DIR" "$ENV_NAME" platform

docker stack rm "$PROJECT_NAME"
