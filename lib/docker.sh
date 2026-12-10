#!/bin/bash
# Docker helpers for the platform scripts, sourced (not run).

# Run a one-shot container to completion, detached, and print its output afterwards (stdout to
# stdout, stderr to stderr), then remove it; returns the container's exit code. Takes the same
# arguments as `docker run` (without -d/--rm). install-app.sh runs an app's deploy container with
# it: the deploy's whole output comes in one piece once it has finished, with its exit code.
#   run_container --network mynet -e NAME image command args...
function run_container
{
    local cid rc
    cid=$(docker run -d "$@") || return $?
    while [ "$(docker inspect -f '{{.State.Running}}' "$cid" 2>/dev/null)" == "true" ]; do
        sleep 1
    done
    docker logs "$cid"
    rc=$(docker inspect -f '{{.State.ExitCode}}' "$cid")
    docker rm "$cid" >/dev/null || true
    return "$rc"
}
