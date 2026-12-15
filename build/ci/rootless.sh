#!/usr/bin/env bash
# The dedicated runner provides a user-scoped Docker daemon. Never fall back to the system daemon.
set -euo pipefail
unset DOCKER_CONTEXT DOCKER_TLS_VERIFY DOCKER_CERT_PATH
export DOCKER_HOST="unix:///run/user/$(id -u)/docker.sock"
if [[ $EUID == 0 ]] || ! docker info --format '{{json .SecurityOptions}}' | grep -q '"name=rootless"'; then
    echo "::error::Build verification requires a non-root runner with rootless Docker." >&2
    exit 1
fi
