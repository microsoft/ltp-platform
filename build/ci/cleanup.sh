#!/usr/bin/env bash
set -euo pipefail
if [[ ${RUNNER_NAME:-} != paicicd-build || ${GITHUB_ACTIONS:-} != true ]]; then
    echo "::error::Cleanup requires the dedicated GitHub Actions build runner." >&2
    exit 1
fi
source build/ci/rootless.sh
unset BUILDX_BUILDER
status=0
docker image prune --all --force || status=1
docker builder prune --all --force || status=1
docker system df
exit "$status"
