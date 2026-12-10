#!/bin/bash
set -euo pipefail

# Run the deploy tests (tests/deploy): a throwaway docker-in-docker server, the real deploy.sh
# over ssh, then assertions against the running platform. Needs docker, uv and ssh tools.
# Extra arguments go to pytest, e.g. ./run_tests.sh -k test_01
#
#   DIND_HOST=172.17.0.1  where the target's published ports are reachable, when docker runs
#                         outside this machine (e.g. a devcontainer using the host's docker)
#   KEEP_TARGET=1         leave the deployed target running afterwards
#   OVERLAY_DIR=...       a site repository's overlay to deploy with (see docs/testing.md)

cd "$(dirname "$0")"
if ! command -v uv &> /dev/null; then
    echo "uv could not be found, please install uv first"
    exit 1
fi

uv run --group test pytest tests/deploy -v -r A --log-cli-level=INFO --capture=tee-sys "$@"
