# Tooling image for the case-study harness. The repository is not copied in: compose mounts it
# at its host path, so the paths the harness hands to `docker run -v` are valid on the host and
# study.json records the real git state of the pipeline under test.
FROM python:3.12-slim

ARG TARGETARCH
ARG CODEQL_VERSION=2.27.0
ARG TRIVY_VERSION=0.75.0

# Maven and a JDK: CodeQL indexes Java without compiling it, but it runs Maven to download the project's
# dependencies, and resolves a library call only when the library's jar is there.
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates curl git patch unzip maven \
 && rm -rf /var/lib/apt/lists/*

# Maven Central blocked this host on 2026-10-17; Google's mirror of it serves the same artifacts. Global
# settings, so every user and every user.home reads them.
COPY <<'SETTINGS' /etc/maven/settings.xml
<settings>
  <mirrors>
    <mirror>
      <id>google-central</id>
      <mirrorOf>central</mirrorOf>
      <url>https://maven-central.storage-download.googleapis.com/maven2/</url>
    </mirror>
  </mirrors>
</settings>
SETTINGS

COPY --from=docker:29.5.3-cli /usr/local/bin/docker /usr/local/bin/docker
COPY --from=docker:29.5.3-cli /usr/local/libexec/docker/cli-plugins/docker-buildx /usr/local/libexec/docker/cli-plugins/docker-buildx

# Digests from the GitHub release assets; Trivy's v0.75.0 release is immutable (v0.69.4 was the trojanised one).
RUN case "$TARGETARCH" in \
      arm64) codeql=codeql-linux-arm64.zip; codeql_sha=219310fb0b2c2fb616b34afc1efefcf2dcd41debf2dfb05f6b2c7f3de8aa38ca; \
             trivy=trivy_${TRIVY_VERSION}_Linux-ARM64.tar.gz; trivy_sha=a1ee9f6ffb7d112b64ff726a2a0717c21175c1114361391f4a132956751a13b3 ;; \
      amd64) codeql=codeql-linux64.zip; codeql_sha=9ce76544eff4cb7f5b6d3c3ae14598686dd63dbb7dbc61ffd9b52a7e73151bd2; \
             trivy=trivy_${TRIVY_VERSION}_Linux-64bit.tar.gz; trivy_sha=c6e65abddb348e25f10549df887045629cf28cc72453cd1c63acb717316b3f3f ;; \
      *) echo "unsupported arch $TARGETARCH" >&2; exit 1 ;; \
    esac \
 && curl -fsSL -o /tmp/codeql.zip "https://github.com/github/codeql-cli-binaries/releases/download/v${CODEQL_VERSION}/${codeql}" \
 && echo "${codeql_sha}  /tmp/codeql.zip" | sha256sum -c - \
 && unzip -q /tmp/codeql.zip -d /opt && rm /tmp/codeql.zip \
 && curl -fsSL -o /tmp/trivy.tgz "https://github.com/aquasecurity/trivy/releases/download/v${TRIVY_VERSION}/${trivy}" \
 && echo "${trivy_sha}  /tmp/trivy.tgz" | sha256sum -c - \
 && tar -xzf /tmp/trivy.tgz -C /usr/local/bin trivy && rm /tmp/trivy.tgz

ENV PATH=/opt/codeql:/opt/venv/bin:$PATH \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN codeql pack download codeql/python-all codeql/java-all

COPY pyproject.toml uv.lock /tmp/project/
RUN pip install --no-cache-dir uv==0.12.5 \
 && cd /tmp/project && uv sync --frozen --no-dev --no-install-project \
 && rm -rf /tmp/project

# The mounted checkout belongs to the host user; git refuses it otherwise.
RUN git config --system --add safe.directory '*'
