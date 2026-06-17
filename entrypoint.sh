#!/bin/bash
set -e

_owner_from_path() {
    local path="$1"
    if [ -e "$path" ]; then
        stat -c '%u:%g' "$path" 2>/dev/null || true
    fi
}

_resolve_pipeline_uid_gid() {
    # Explicit LOCAL_UID / PIPELINE_UID wins when set to a non-root user.
    if [ -n "${PIPELINE_UID:-}" ] && [ -n "${PIPELINE_GID:-}" ] && [ "$PIPELINE_UID" != "0" ]; then
        echo "${PIPELINE_UID}:${PIPELINE_GID}"
        return
    fi

    # Infer from mounted bind-mount dirs (reflect host ownership).
    for path in logs evaluation/results workspace benchmark/freshbrew/data/experiments; do
        owner="$(_owner_from_path "$path")"
        if [ -n "$owner" ]; then
            uid="${owner%%:*}"
            gid="${owner##*:}"
            if [ -n "$uid" ] && [ "$uid" != "0" ]; then
                echo "${uid}:${gid}"
                return
            fi
        fi
    done

    # FreshBrew: SSH agent socket owner when the agent is mounted.
    if [ -n "${SSH_AUTH_SOCK:-}" ] && [ -S "$SSH_AUTH_SOCK" ]; then
        owner="$(_owner_from_path "$SSH_AUTH_SOCK")"
        if [ -n "$owner" ]; then
            uid="${owner%%:*}"
            gid="${owner##*:}"
            if [ -n "$uid" ] && [ "$uid" != "0" ]; then
                echo "${uid}:${gid}"
                return
            fi
        fi
    fi

    echo "0:0"
}

resolved="$(_resolve_pipeline_uid_gid)"
PIPELINE_UID="${resolved%%:*}"
PIPELINE_GID="${resolved##*:}"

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
