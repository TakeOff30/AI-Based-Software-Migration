# Per-JDK Maven runner for FreshBrew evaluation.
# Build: docker build --build-arg JDK_VERSION=17 -t freshbrew-maven:17 -f evaluation/freshbrew/Dockerfile .
ARG JDK_VERSION=17
FROM eclipse-temurin:${JDK_VERSION}-jdk-jammy

RUN apt-get update \
    && apt-get install -y --no-install-recommends maven git \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /work

# Default entrypoint; callers pass mvn subcommands (compile, verify, ...).
ENTRYPOINT ["mvn"]
