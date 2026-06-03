#!/bin/bash
set -e

PIPELINE_UID=${PIPELINE_UID:-0}
PIPELINE_GID=${PIPELINE_GID:-0}

# Only drop privileges if a target user is configured
if [ "$(id -u)" = "0" ] && [ "$PIPELINE_UID" != "0" ]; then
    # Detect the host docker group from the mounted socket so the container
    # user can run docker commands without needing DOCKER_GID passed manually
    DOCKER_GID=$(stat -c %g /var/run/docker.sock 2>/dev/null || true)
    if [ -n "$DOCKER_GID" ] && ! getent group "$DOCKER_GID" > /dev/null 2>&1; then
        groupadd -g "$DOCKER_GID" docker_host
    fi

    # Create group/user matching the host user (idempotent)
    getent group "$PIPELINE_GID" > /dev/null 2>&1 || groupadd -g "$PIPELINE_GID" appgroup
    id -u appuser > /dev/null 2>&1 || useradd -u "$PIPELINE_UID" -g "$PIPELINE_GID" \
        ${DOCKER_GID:+-G docker_host} -M -s /bin/bash appuser

    # Fix ownership of all directories the pipeline writes to
    chown -R "$PIPELINE_UID:$PIPELINE_GID" workspace evaluation/results logs benchmark/freshbrew/data/experiments .venv 2>/dev/null || true

    exec gosu appuser "$@"
fi

exec "$@"
