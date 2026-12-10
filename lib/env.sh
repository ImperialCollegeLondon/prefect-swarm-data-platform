#!/bin/bash
# Load the platform's scoped settings into the current shell. Sourced by start.sh, stop.sh,
# keycloak.sh and the deploy scripts; see docs/customising.md#settings-files for the full story.
#
#   source lib/env.sh
#   load_env ROOT ENV_NAME platform        # shared + platform settings
#   load_env ROOT ENV_NAME app APP_NAME    # shared + one app's settings (never platform secrets)
#   load_env ROOT ENV_NAME shared          # the shared settings alone
#
# Files are sourced in this order with allexport on, later ones win. Missing optional files (*)
# are skipped:
#   env/shared.env  env/site/shared.env*  deploy/envs/ENV/shared.env*
#   platform: env/platform.env  env/site/platform.env*  deploy/envs/ENV/platform.env*
#   app:      apps/APP/app.env  deploy/envs/ENV/apps/APP.env*
#   env/shared.variables.env  env/site/shared.variables.env*
#   platform: env/platform.variables.env  env/site/platform.variables.env*
#   app:      apps/APP/app.variables.env*
#
# env_files ROOT ENV_NAME SCOPE [APP] prints those files (the ones that exist), one per line.

function env_files
{
    local root=$1 env_name=$2 scope=$3 app=${4:-}
    local -a files=(
        "env/shared.env" "env/site/shared.env?" "deploy/envs/$env_name/shared.env?"
    )
    case "$scope" in
        shared) ;;
        platform)
            files+=("env/platform.env" "env/site/platform.env?" "deploy/envs/$env_name/platform.env?") ;;
        app)
            if [ -z "$app" ]; then
                echo "env_files: an app name is needed for the app scope" >&2
                return 1
            fi
            files+=("apps/$app/app.env" "deploy/envs/$env_name/apps/$app.env?") ;;
        *)
            echo "env_files: unknown scope '$scope' (platform, app or shared)" >&2
            return 1 ;;
    esac
    files+=("env/shared.variables.env" "env/site/shared.variables.env?")
    case "$scope" in
        platform) files+=("env/platform.variables.env" "env/site/platform.variables.env?") ;;
        app) files+=("apps/$app/app.variables.env?") ;;
    esac

    local f
    for f in "${files[@]}"; do
        if [ "${f%\?}" != "$f" ]; then
            f=${f%\?}
            [ -f "$root/$f" ] || continue
        elif [ ! -f "$root/$f" ]; then
            echo "env_files: required settings file $root/$f is missing" >&2
            return 1
        fi
        echo "$root/$f"
    done
}

function load_env
{
    local root=$1 env_name=$2 scope=$3 app=${4:-} f files
    if [ -z "$env_name" ]; then
        echo "load_env: no environment name given" >&2
        return 1
    fi
    files=$(env_files "$root" "$env_name" "$scope" "$app") || return 1
    echo "Loading $scope settings for the $env_name environment${app:+ (app $app)}:" $files
    set -o allexport
    while IFS= read -r f; do
        # shellcheck disable=SC1090
        source "$f"
    done <<< "$files"
    set +o allexport
    export ENV_NAME=$env_name
}

# The names of the variables the files of a scope set (KEY=... lines), one per line, sorted
function env_var_names
{
    local f
    env_files "$@" | while IFS= read -r f; do
        sed -n -E 's/^[[:space:]]*(export[[:space:]]+)?([A-Za-z_][A-Za-z0-9_]*)=.*/\2/p' "$f"
    done | sort -u
}

# Run a site hook, hooks/NAME.sh under ROOT, if there is one. It is sourced in a subshell (so
# it sees every loaded variable and function but cannot change the caller) with any arguments.
function run_hook
{
    local root=$1 name=$2
    shift 2
    local hook="$root/hooks/$name.sh"
    if [ -f "$hook" ]; then
        echo "Running hook $hook"
        # shellcheck disable=SC1090
        ( set -e; source "$hook" "$@" )
    fi
}
