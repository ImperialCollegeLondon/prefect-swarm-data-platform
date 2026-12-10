#!/bin/bash
set -e

# Keycloak admin tasks against the running platform. Runs config/keycloak/kc-admin.sh with
# kcadm.sh in a throwaway keycloak container on the platform network.
#
# Example:   $ ./keycloak.sh configure                                   # (re)apply realm config, start.sh does this
# Example:   $ ./keycloak.sh create-api-client my-ci-runner prefect-user # prints the API key secret
# Example:   $ ./keycloak.sh delete-api-client my-ci-runner
# Example:   $ ENV_NAME=test ./keycloak.sh create-api-client ...         # with TEST environment
#
# An API client's id and secret are an API key. For prefect use
#   PREFECT_API_URL=https://$PLATFORM_HOST_NAME/pipelines/api PREFECT_API_AUTH_STRING="my-ci-runner:<secret>"
# Running create-api-client again for an existing client rotates its secret.

# Allow override of env name by ENV variable. NOTE: The following line gets replaced during deployment.
DEFAULT_ENV_NAME=dev
export ENV_NAME=${ENV_NAME:-$DEFAULT_ENV_NAME}

SCRIPT_DIR=$(cd "$(dirname "$0")" && pwd)
cd "$SCRIPT_DIR"
# shellcheck source=lib/env.sh
source "$SCRIPT_DIR/lib/env.sh"
# shellcheck source=lib/docker.sh
source "$SCRIPT_DIR/lib/docker.sh"
load_env "$SCRIPT_DIR" "$ENV_NAME" platform >&2

# a site's hooks/keycloak.sh is mounted next to kc-admin.sh, which sources it (see kc-admin.sh)
hook_args=()
if [ -f "$SCRIPT_DIR/hooks/keycloak.sh" ]; then
    hook_args=(--mount "type=bind,source=$SCRIPT_DIR/hooks/keycloak.sh,target=/kc-hook.sh,readonly")
fi
# the variables a hook needs, passed by name like everything else
extra_args=()
for name in $KEYCLOAK_PASSTHROUGH_VARS; do
    extra_args+=(-e "$name")
done

# secrets are passed by name (-e NAME) so they never appear on a command line
run_container --network "$DOCKER_NETWORK" --user 0 --entrypoint bash \
    --mount "type=bind,source=$PWD/config/keycloak/kc-admin.sh,target=/kc-admin.sh,readonly" \
    "${hook_args[@]}" \
    -e KEYCLOAK_INTERNAL_URL \
    -e KEYCLOAK_REALM \
    -e KEYCLOAK_REALM_DISPLAY_NAME \
    -e KEYCLOAK_LOGIN_THEME \
    -e KEYCLOAK_SSO_SESSION_MAX \
    -e KEYCLOAK_SSO_SESSION_IDLE \
    -e KEYCLOAK_ADMIN_USER \
    -e KEYCLOAK_ADMIN_PASSWORD \
    -e KEYCLOAK_REALM_ROLES \
    -e KEYCLOAK_ADMIN_REQUIRED_ROLE \
    -e KEYCLOAK_INITIAL_USER \
    -e KEYCLOAK_INITIAL_USER_PASSWORD \
    -e KEYCLOAK_INITIAL_USER_ROLES \
    -e SSO_CLIENT_ID \
    -e SSO_CLIENT_SECRET \
    -e SSO_PROTECTED_HOSTS \
    -e PGADMIN_SSO_CLIENT_ID \
    -e PGADMIN_SSO_CLIENT_SECRET \
    -e PGADMIN_PUBLIC_URL \
    -e FILES_ENABLED \
    -e FILES_REALM_ROLES \
    -e HELIOPUDDLE_SSO_CLIENT_ID \
    -e HELIOPUDDLE_SSO_CLIENT_SECRET \
    -e FILES_PUBLIC_URL \
    -e PLATFORM_ADMIN_USER \
    -e PLATFORM_ADMIN_PASSWORD \
    -e PLATFORM_ADMIN_EMAIL \
    "${extra_args[@]}" \
    quay.io/keycloak/keycloak:${KEYCLOAK_IMAGE_TAG} \
    /kc-admin.sh "$@"
