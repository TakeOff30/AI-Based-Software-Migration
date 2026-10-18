# syntax=docker/dockerfile:1
# Test image for the dolphinscheduler subject: Java 8, Maven, and the two services the API tests need
# (PostgreSQL with DolphinScheduler's schema, ZooKeeper). The checkout is not baked in: the runner mounts
# the tree under test at /app; the image only holds the dependencies of the base commit, pre-fetched.
FROM maven:3.9.9-eclipse-temurin-8

ARG ZOOKEEPER_VERSION=3.5.10
ARG ZOOKEEPER_SHA512=fbca82d93fb07534d2cd7d93a399463cfea7e772075285d103e7cda5599d14c2d9996c1e50cc66c7c0dc78f996b20e75b20d74df368eb222dbc3caa0ab2cc14b

RUN apt-get update && apt-get install -y --no-install-recommends postgresql \
 && rm -rf /var/lib/apt/lists/* \
 && ln -s "$(ls -d /usr/lib/postgresql/*/bin | head -1)" /opt/pgbin \
 && curl -fsSL -o /tmp/zk.tgz "https://archive.apache.org/dist/zookeeper/zookeeper-${ZOOKEEPER_VERSION}/apache-zookeeper-${ZOOKEEPER_VERSION}-bin.tar.gz" \
 && echo "${ZOOKEEPER_SHA512}  /tmp/zk.tgz" | sha512sum -c - \
 && mkdir /opt/zookeeper && tar -xzf /tmp/zk.tgz -C /opt/zookeeper --strip-components=1 && rm /tmp/zk.tgz \
 && printf 'tickTime=2000\ndataDir=/tmp/zk\nclientPort=2181\nadmin.enableServer=false\n' > /opt/zookeeper/conf/zoo.cfg \
 # run_suite.sh adds a passwd entry for a non-root user id the runner may use (PostgreSQL needs one).
 && chmod a+w /etc/passwd

# Maven Central blocked this host on 2026-10-17; Google's mirror of it serves the same artifacts.
COPY <<'SETTINGS' /opt/case_study/settings.xml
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

ENV HOME=/tmp \
    MAVEN_ARGS="-B -ntp -s /opt/case_study/settings.xml -Dmaven.repo.local=/opt/m2 -Dcheckstyle.skip -Djacoco.skip -Dmaven.javadoc.skip -Drat.skip=true"

# Dependencies of the base commit, its test-time Surefire provider and the target (gson 2.14.0, from the setup
# patch), so a run only downloads what a migration adds beyond that. The base commit is fetched by its id, not taken from the build context: the context is
# the run's tree, whose fresh history does not hold that commit and changes every repetition.
ARG BASE_COMMIT=c8ab27acb0cd6d0b4e251a2d4cf7e4a7aa33ae89
RUN git init -q /tmp/base && cd /tmp/base \
 && git fetch -q --depth 1 https://github.com/apache/dolphinscheduler.git "${BASE_COMMIT}" && git checkout -q FETCH_HEAD \
 && mvn -q -Dmaven.test.skip=true install -pl dolphinscheduler-api,dolphinscheduler-alert -am \
 && mvn -q test -pl dolphinscheduler-common,dolphinscheduler-api -Dtest=NoSuchCaseStudyTest -DfailIfNoTests=false \
 && mvn -q dependency:get -Dartifact=com.google.code.gson:gson:2.14.0 \
 && mkdir -p /opt/case_study && cp sql/dolphinscheduler-postgre.sql /opt/case_study/schema.sql \
 && cd / && rm -rf /tmp/base

# Run scripts and the oracle, staged by the harness (oracle.stage_support): run_tests.sh, run_oracle.sh,
# offline_env.sh, merge_junit.sh, sum_surefire.sh and oracle/ (a Maven project of its own).
COPY case_study_support/ /opt/case_study/

# Test sources are not compiled here: a test file the migration leaves broken must not keep the oracle from
# running. The root pom forces the test compile (`<skip>false</skip>` beats -Dmaven.test.skip), so the
# modules are built from a copy without src/test; javac's paths are put back to /app for the agents. A
# failed build prints the summary line the agents and the harness read.
COPY <<'INSTALL' /opt/case_study/install.sh
rm -rf /tmp/build && mkdir /tmp/build
tar -C /app --exclude=./.git --exclude='*/target' -cf - . | tar -C /tmp/build -xf -
find /tmp/build -type d -path '*/src/test' -prune -exec rm -rf {} +
cd /tmp/build && mvn -q -Dmaven.test.skip=true install -pl dolphinscheduler-api,dolphinscheduler-alert -am > /tmp/install.log 2>&1
built=$?
sed 's|/tmp/build/|/app/|g' /tmp/install.log
[ "$built" -eq 0 ] || { echo "Tests run: 0, Failures: 0, Errors: 1, Skipped: 0"; exit 1; }
INSTALL

# Retry rounds set CASE_STUDY_MAXFAIL (runner.ROUND_MAXFAIL_ENV); the harness sets CASE_STUDY_JUNIT_DIR.
# The agents and the harness read the last "Tests run:" line, so the per-module summaries are summed.
COPY <<'SUITE' /opt/case_study/run_suite.sh
rm -rf /tmp/pg /tmp/zk /tmp/zklog
mkdir /tmp/pg
# PostgreSQL refuses to run as root (the harness container's user) and as a user id without a passwd entry.
if [ "$(id -u)" = 0 ]; then
  chown postgres /tmp/pg
  PG="runuser -u postgres --"
else
  whoami >/dev/null 2>&1 || echo "runner:x:$(id -u):$(id -g)::/tmp:/bin/sh" >> /etc/passwd
  PG=""
fi
$PG /opt/pgbin/initdb -D /tmp/pg -U test --auth=trust >/dev/null || exit 3
$PG /opt/pgbin/pg_ctl -D /tmp/pg -o "-c listen_addresses=127.0.0.1 -c port=5432 -k /tmp" -l /tmp/pg/server.log -w -s start || exit 3
/opt/pgbin/createdb -h 127.0.0.1 -U test dolphinscheduler || exit 3
PGOPTIONS="--client-min-messages=warning" /opt/pgbin/psql -q -h 127.0.0.1 -U test -d dolphinscheduler -f /opt/case_study/schema.sql >/dev/null || exit 3
ZOO_LOG_DIR=/tmp/zklog /opt/zookeeper/bin/zkServer.sh start >/dev/null 2>&1 || exit 3
cd /app || exit 3
rm -rf dolphinscheduler-common/target/surefire-reports dolphinscheduler-api/target/surefire-reports
mvn -fn -Dmaven.test.failure.ignore=true -DtrimStackTrace=false -Dsurefire.excludesFile=/opt/case_study/excludes.txt \
    ${CASE_STUDY_MAXFAIL:+-Dsurefire.skipAfterFailureCount=$CASE_STUDY_MAXFAIL} \
    test -pl dolphinscheduler-common,dolphinscheduler-api 2>&1 | tee /tmp/mvn-test.log
/opt/zookeeper/bin/zkServer.sh stop >/dev/null 2>&1
$PG /opt/pgbin/pg_ctl -D /tmp/pg -m fast -s stop
[ -n "${CASE_STUDY_JUNIT_DIR:-}" ] && sh /opt/case_study/merge_junit.sh "$CASE_STUDY_JUNIT_DIR/suite.xml" \
  dolphinscheduler-common/target/surefire-reports dolphinscheduler-api/target/surefire-reports
sh /opt/case_study/sum_surefire.sh /tmp/mvn-test.log
SUITE

# Test classes with a method that fails on the untouched tree in this image; Surefire 2.22 takes no method
# filters in an excludes file. HttpUtilsTest.testGetTest fetches https://github.com/manifest.json;
# OSUtilsTest.testOSMetric and createUser need host metrics and sudo.
COPY <<'EXCLUDES' /opt/case_study/excludes.txt
**/common/utils/HttpUtilsTest.java
**/common/utils/OSUtilsTest.java
EXCLUDES

# The oracle's own dependencies, built against the base commit's modules; those modules are then dropped, so
# the oracle can only ever run against what install.sh built from the tree under test.
RUN cd /opt/case_study/oracle && mvn -q test -Dtest=NoSuchCaseStudyTest -DfailIfNoTests=false && rm -rf target \
 && rm -rf /opt/m2/org/apache/dolphinscheduler \
 && chmod -R a+rwX /opt/m2 /opt/case_study

# The Maven image's entrypoint copies files into /root/.m2, which the runner's non-root user cannot write.
ENTRYPOINT []
WORKDIR /app
