#!/bin/bash
# Helpers for the install scripts, sourced (not run). Settings they read, from env/shared.env:
#   REGISTRY, REGISTRY_USER    the registry app images are pulled from, and the user to log in as
#   SWARM_JOB_PREFIX           names the short-lived swarm services below (<prefix>-swarm-pull-...)
#   STALE_CONTAINER_HOURS      stop_stale_containers stops flow run containers older than this

# The repository and the tag of an image reference (REPO:TAG, where REPO may have a registry
# port: host:5000/name:tag). No tag: an empty tag.
function _image_repo() { if [[ "${1##*/}" == *:* ]]; then echo "${1%:*}"; else echo "$1"; fi; }
function _image_tag() { if [[ "${1##*/}" == *:* ]]; then echo "${1##*:}"; fi; }

# ==================== Swarm-wide image operations ====================

# Internal: poll until every task of a swarm service reaches Complete state.
# Returns 1 if any task is Failed/Rejected, or if the timeout is reached.
# Usage: _wait_swarm_service_complete SERVICE_NAME [TIMEOUT_SECONDS]
function _wait_swarm_service_complete() {
    local service_name="$1"
    local timeout="${2:-300}"
    local interval=5
    local deadline=$(( $(date +%s) + timeout ))

    # Count nodes that can actually accept tasks (active + Ready).
    local node_count
    node_count=$(docker node ls --filter availability=active \
        --format "{{.Status}}" 2>/dev/null | grep -c "^Ready" || true)
    [ "${node_count:-0}" -eq 0 ] && node_count=1

    echo "Waiting for service '$service_name' to complete on all $node_count active node(s) (timeout ${timeout}s)..."

    while [ "$(date +%s)" -lt "$deadline" ]; do
        local states
        states=$(docker service ps "$service_name" \
            --no-trunc --format "{{.CurrentState}}" 2>/dev/null || true)

        if echo "$states" | grep -qiE "^(Failed|Rejected)"; then
            echo "ERROR: service '$service_name' has failed tasks:"
            docker service ps "$service_name" --no-trunc || true
            return 1
        fi

        local complete_count
        complete_count=$(echo "$states" | grep -c "^Complete" 2>/dev/null || true)
        complete_count=${complete_count:-0}

        if [ "$complete_count" -gt 0 ] && [ "$complete_count" -ge "$node_count" ]; then
            echo "Service '$service_name': all $complete_count task(s) completed successfully"
            return 0
        fi

        echo "Service '$service_name': $complete_count/$node_count task(s) complete..."
        sleep "$interval"
    done

    echo "ERROR: service '$service_name' did not complete within ${timeout}s"
    docker service ps "$service_name" --no-trunc || true
    return 1
}

# Pull one or more images on every active swarm node via a temporary global service.
# The service mounts /var/run/docker.sock so each node's daemon performs the pull.
# The temporary service (and its secret) is always removed on exit (success or failure).
# Skip 'local-dev' tags before calling. The password is read from stdin with --password-stdin,
# so it is never on a command line.
# Every node pulls in parallel, one image after another, and the wait is SWARM_PULL_TIMEOUT
# seconds (default 1800: pipeline images with MATLAB are several GB). A timeout is an error.
# Usage: swarm_pull_images [--registry REG --username USER --password-stdin] IMAGE:TAG [IMAGE2:TAG2 ...]
function swarm_pull_images() {
    local registry="" username="${REGISTRY_USER:-deploy}" password=""

    while [[ "${1:-}" == --* ]]; do
        case "$1" in
            --registry)  registry="$2";  shift 2;;
            --username)  username="$2";  shift 2;;
            --password-stdin) IFS= read -r password || true; shift;;
            *) echo "Unknown option: $1" >&2; return 1;;
        esac
    done

    if [ $# -eq 0 ]; then
        return 0
    fi

    local service_name secret_name=""
    service_name="${SWARM_JOB_PREFIX:-platform}-swarm-pull-$(date +%s)-$$"
    local -a create_args=(
        --detach
        --name "$service_name"
        --mode global
        --mount "type=bind,source=/var/run/docker.sock,target=/var/run/docker.sock"
        --restart-condition none
    )

    local cmd="set -e"
    if [ -n "$registry" ] && [ -n "$password" ]; then
        # Each node logs in before pulling (a login on this node does not reach the others). The
        # password goes in a swarm secret (encrypted in the raft log, a tmpfs file in the task),
        # never in the service's environment, where `docker service inspect` would show it.
        secret_name="${service_name}-registry"
        printf '%s' "$password" | docker secret create "$secret_name" - >/dev/null
        create_args+=(--secret "source=${secret_name},target=registry_password")
        cmd="${cmd}; docker login '${registry}' -u '${username}' --password-stdin < /run/secrets/registry_password"
    fi
    for img in "$@"; do
        cmd="${cmd}; echo 'Pulling ${img}'; docker pull '${img}'"
    done

    echo "Pulling images on all swarm nodes via service '$service_name': $*"
    docker service create "${create_args[@]}" docker:cli sh -c "$cmd"

    local rc=0
    _wait_swarm_service_complete "$service_name" "${SWARM_PULL_TIMEOUT:-1800}" || rc=$?

    if [ "$rc" -ne 0 ]; then
        # what each node did (which image it was pulling, and why a task failed)
        echo "Output of the pull on each node:"
        docker service logs --timestamps "$service_name" 2>&1 || true
    fi
    echo "Removing service '$service_name'"
    docker service rm "$service_name" || true
    if [ -n "$secret_name" ]; then
        # the secret can only go once the service's tasks are gone
        local tries=0
        until docker secret rm "$secret_name" >/dev/null 2>&1 || [ $tries -ge 12 ]; do
            tries=$((tries + 1))
            sleep 5
        done
    fi

    if [ "$rc" -ne 0 ]; then
        echo "ERROR: swarm_pull_images failed for: $*"
        return 1
    fi
    echo "swarm_pull_images completed: $*"
}

# Check that every IMAGE:TAG is in the local image store of every active swarm node, via a
# temporary global service (the nodes' own docker daemons answer, so this is what a flow run
# started on that node will find). Fails, naming the node and the image, if any is missing.
# Run it after the pull, and again after the cleanup, which must not have removed anything needed.
# Usage: swarm_verify_images IMAGE:TAG [IMAGE2:TAG2 ...]
function swarm_verify_images() {
    if [ $# -eq 0 ]; then
        return 0
    fi

    local service_name
    service_name="${SWARM_JOB_PREFIX:-platform}-swarm-verify-$(date +%s)-$$"
    # one line per image and node; the service's hostname is the node's (swarm template)
    local check='rc=0; for img in "$@"; do'
    check="${check} if docker image inspect \"\$img\" >/dev/null 2>&1; then echo \"OK      \$(hostname) \$img\";"
    check="${check} else echo \"MISSING \$(hostname) \$img\"; rc=1; fi; done; exit \$rc"

    echo "Verifying the images are present on all swarm nodes via service '$service_name': $*"
    docker service create \
        --detach \
        --name "$service_name" \
        --mode global \
        --hostname '{{.Node.Hostname}}' \
        --mount "type=bind,source=/var/run/docker.sock,target=/var/run/docker.sock" \
        --restart-condition none \
        docker:cli sh -c "$check" sh "$@"

    local rc=0
    _wait_swarm_service_complete "$service_name" 300 || rc=$?

    docker service logs --no-task-ids --raw "$service_name" 2>&1 | sort -u || true

    echo "Removing service '$service_name'"
    docker service rm "$service_name" || true

    if [ "$rc" -ne 0 ]; then
        echo "ERROR: not every image is present on every node (see the MISSING lines above): $*"
        return 1
    fi
    echo "swarm_verify_images completed: all images present on all nodes: $*"
}

# Remove old image versions on every active swarm node via a temporary global service.
# Each argument is IMAGE:CURRENT_TAG; all other tags of that image repo are removed. Several
# arguments for the same repo keep every tag they name.
# If CURRENT_TAG is absent or empty (pass IMAGE or IMAGE:), ALL tags of IMAGE are removed.
# The temporary service is always removed on exit (success or failure).
# Usage: swarm_cleanup_old_images IMAGE:CURRENT_TAG [IMAGE2:CURRENT_TAG2 ...]
function swarm_cleanup_old_images() {
    if [ $# -eq 0 ]; then
        return 0
    fi

    local service_name
    service_name="${SWARM_JOB_PREFIX:-platform}-swarm-cleanup-$(date +%s)-$$"
    local cmd="set -e"

    # the tags to keep, per repo (in the order the repos are first named)
    local -a repos=()
    local -A keep=()
    local img_ref img keep_tag
    for img_ref in "$@"; do
        img=$(_image_repo "$img_ref")
        keep_tag=$(_image_tag "$img_ref")
        [ -z "${keep[$img]+x}" ] && repos+=("$img") && keep[$img]=""
        [ -n "$keep_tag" ] && keep[$img]="${keep[$img]} $keep_tag"
    done

    for img in "${repos[@]}"; do
        if [ -z "${keep[$img]}" ]; then
            cmd="${cmd}; echo 'Removing all images for ${img}';"
            cmd="${cmd} docker image ls --no-trunc --format '{{.Repository}}:{{.Tag}}' --filter reference=${img} | xargs -r docker rmi -f || true"
        else
            local filter=""
            for keep_tag in ${keep[$img]}; do
                filter="${filter} -e '^${img}:${keep_tag}\$'"
            done
            cmd="${cmd}; echo 'Removing old versions of ${img} (keeping${keep[$img]})';"
            cmd="${cmd} docker image ls --no-trunc --format '{{.Repository}}:{{.Tag}}' --filter reference=${img} | grep -v${filter} | xargs -r docker rmi -f || true"
        fi
    done

    echo "Cleaning up old images on all swarm nodes via service '$service_name': $*"
    docker service create \
        --detach \
        --name "$service_name" \
        --mode global \
        --mount type=bind,source=/var/run/docker.sock,target=/var/run/docker.sock \
        --restart-condition none \
        docker:cli \
        sh -c "$cmd"

    local rc=0
    _wait_swarm_service_complete "$service_name" 300 || rc=$?

    echo "Removing service '$service_name'"
    docker service rm "$service_name" || true

    if [ "$rc" -ne 0 ]; then
        echo "ERROR: swarm_cleanup_old_images failed for: $*"
        return 1
    fi
    echo "swarm_cleanup_old_images completed: $*"
}

# Log in to $REGISTRY (as $REGISTRY_USER) on the local node, inspect the primary image
# manifest, then pull all given images on every swarm node (each node also logs in before
# pulling). The package key (a registry token) is read from stdin, never a command line; with
# none there is no login (public images). Skips everything when the primary image tag is
# 'local-dev' (an image built on the server).
# Usage: printf '%s' "$KEY" | docker_login_and_pull PRIMARY_IMAGE:TAG [EXTRA_IMAGE:TAG ...]
function docker_login_and_pull() {
    local primary_image="$1"
    shift
    local -a extra_images=("$@")
    local package_key="" registry="${REGISTRY:-ghcr.io}" username="${REGISTRY_USER:-deploy}"
    IFS= read -r package_key || true

    if [ -n "$package_key" ]; then
        echo "Logging into docker registry $registry as $username"
        printf '%s' "$package_key" | docker login "$registry" -u "$username" --password-stdin
    else
        echo "No package key provided, skipping docker login"
    fi

    local primary_tag
    primary_tag=$(_image_tag "$primary_image")
    if [ "$primary_tag" = 'local-dev' ]; then
        echo "Skipping docker pull for local-dev image"
        return 0
    fi

    echo "Checking manifest for $primary_image"
    docker manifest inspect "$primary_image"

    printf '%s\n' "$package_key" | swarm_pull_images \
        --registry "$registry" --username "$username" --password-stdin \
        "$primary_image" "${extra_images[@]}"

    # a pull that "completed" is not proof the image is on every node
    swarm_verify_images "$primary_image" "${extra_images[@]}"
}

# ==================== Container lifecycle ====================

function stop_stale_containers
{
    local IMAGE_REPO
    IMAGE_REPO=$(_image_repo "$1")
    local hours=${STALE_CONTAINER_HOURS:-24}
    local THRESHOLD_SECONDS=$((hours * 3600))

    echo "Checking for stale containers using image $IMAGE_REPO running longer than ${hours}h..."
    while IFS= read -r container_id; do
        [ -z "$container_id" ] && continue
        local container_image
        container_image=$(docker inspect "$container_id" --format='{{.Config.Image}}')
        local container_repo
        container_repo=$(_image_repo "$container_image")
        if [ "$container_repo" = "$IMAGE_REPO" ]; then
            local started_at
            started_at=$(docker inspect "$container_id" --format='{{.State.StartedAt}}')
            local started_epoch
            started_epoch=$(date -d "$started_at" +%s)
            local running_seconds=$(( $(date +%s) - started_epoch ))
            if [ "$running_seconds" -gt "$THRESHOLD_SECONDS" ]; then
                echo "Stopping stale container $container_id (image: $container_image, running ${running_seconds}s)"
                docker container stop "$container_id" || true
            else
                echo "Container $container_id (image: $container_image) has been running ${running_seconds}s - not stale, skipping"
            fi
        fi
    done < <(docker ps --quiet --no-trunc)
}
