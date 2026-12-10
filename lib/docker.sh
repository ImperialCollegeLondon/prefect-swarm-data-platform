#!/bin/bash
# Docker helpers for the platform scripts, sourced (not run).

# Run a one-shot container to completion, detached, and print its output afterwards (stdout to
# stdout, stderr to stderr), then remove it; returns the container's exit code. Takes the same
# arguments as `docker run` (without -d/--rm). Unlike an attached `docker run`, the output is
# never lost, also on docker-in-docker hosts that drop attached output of containers on overlay
# networks.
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
