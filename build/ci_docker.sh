#!/usr/bin/env bash
# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

set -euo pipefail

case "${1:-}" in
    start|cleanup) ;;
    *) echo "Usage: $0 <start|cleanup>" >&2; exit 2 ;;
esac

NAME="ltp-ci-${GITHUB_RUN_ID:?}-${GITHUB_RUN_ATTEMPT:?}-${GITHUB_JOB:?}"
VOLUME="${NAME}-data"
OWNER_LABEL="org.openpai.ci-run"
ENDPOINT="tcp://127.0.0.1:2375"
HOST_ENDPOINT="unix:///var/run/docker.sock"

if [[ ! "$NAME" =~ ^[a-zA-Z0-9][a-zA-Z0-9_.-]*$ ]]; then
    echo "Invalid CI Docker resource name" >&2
    exit 1
fi

unset DOCKER_CONTEXT DOCKER_TLS_VERIFY DOCKER_CERT_PATH

host_docker() {
    docker --host "$HOST_ENDPOINT" "$@"
}

start() {
    : "${GITHUB_ENV:?}"
    local job_container
    job_container=$(host_docker container inspect "${HOSTNAME:?}" --format '{{.Id}}')

    if host_docker container inspect "$NAME" >/dev/null 2>&1 ||
        host_docker volume inspect "$VOLUME" >/dev/null 2>&1; then
        echo "CI Docker resources already exist: $NAME" >&2
        return 1
    fi

    host_docker volume create --label "$OWNER_LABEL=$NAME" "$VOLUME"
    # Share only the job container's network; images and cache live in our own volume.
    host_docker run --detach --privileged \
        --name "$NAME" --label "$OWNER_LABEL=$NAME" \
        --network "container:$job_container" \
        --mount "type=volume,source=$VOLUME,target=/var/lib/docker" \
        --env DOCKER_TLS_CERTDIR= \
        docker:29-dind dockerd \
        --host="$HOST_ENDPOINT" --host="$ENDPOINT" --tls=false

    local attempt
    for attempt in {1..60}; do
        if docker --host "$ENDPOINT" info >/dev/null 2>&1; then
            printf 'CI_DOCKER_HOST=%s\nDOCKER_BUILDKIT=1\n' "$ENDPOINT" >> "$GITHUB_ENV"
            return 0
        fi
        sleep 2
    done

    host_docker logs --tail 50 "$NAME" >&2
    echo "CI Docker daemon did not become ready" >&2
    return 1
}

cleanup() {
    local owner
    host_docker info >/dev/null

    if host_docker container inspect "$NAME" >/dev/null 2>&1; then
        owner=$(host_docker container inspect "$NAME" \
            --format "{{index .Config.Labels \"$OWNER_LABEL\"}}")
        if [[ "$owner" != "$NAME" ]]; then
            echo "Refusing to delete a container not owned by this CI run: $NAME" >&2
            return 1
        fi
        host_docker rm --force --volumes "$NAME"
    fi

    if host_docker volume inspect "$VOLUME" >/dev/null 2>&1; then
        owner=$(host_docker volume inspect "$VOLUME" \
            --format "{{index .Labels \"$OWNER_LABEL\"}}")
        if [[ "$owner" != "$NAME" ]]; then
            echo "Refusing to delete a volume not owned by this CI run: $VOLUME" >&2
            return 1
        fi
        host_docker volume rm "$VOLUME"
    fi
}

"$1"
