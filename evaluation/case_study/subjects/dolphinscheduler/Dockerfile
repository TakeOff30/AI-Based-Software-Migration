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
 # run_tests.sh adds a passwd entry for a non-root user id the runner may use (PostgreSQL needs one).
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
    MAVEN_ARGS="-B -ntp -s /opt/case_study/settings.xml -Dmaven.repo.local=/opt/m2 -Dcheckstyle.skip -Djacoco.skip -Dmaven.javadoc.skip"

# Dependencies of the base commit, including the test-time Surefire provider, so a run only downloads
# what a migration adds. The build context holds the checkout with the setup patches applied (fastjson
# already gone from the poms), so the base commit's files are restored from its .git for this step.
ARG BASE_COMMIT=c8ab27acb0cd6d0b4e251a2d4cf7e4a7aa33ae89
COPY apache__dolphinscheduler /tmp/base
RUN cd /tmp/base \
 && git -c safe.directory='*' checkout -q "${BASE_COMMIT}" -- . \
 && mvn -q -DskipTests install -pl dolphinscheduler-api -am \
 && mvn -q test -pl dolphinscheduler-common,dolphinscheduler-api -Dtest=NoSuchCaseStudyTest -DfailIfNoTests=false \
 && cp sql/dolphinscheduler-postgre.sql /opt/case_study/schema.sql \
 && cd / && rm -rf /tmp/base \
 && chmod -R a+rwX /opt/m2 /opt/case_study

# Test classes with a method that fails on the untouched tree in this image; Surefire 2.22 takes no method
# filters in an excludes file. HttpUtilsTest.testGetTest fetches https://github.com/manifest.json;
# OSUtilsTest.testOSMetric and createUser need host metrics and sudo.
COPY <<'EXCLUDES' /opt/case_study/excludes.txt
**/common/utils/HttpUtilsTest.java
**/common/utils/OSUtilsTest.java
EXCLUDES

# Retry rounds set CASE_STUDY_MAXFAIL (runner.ROUND_MAXFAIL_ENV); the baseline and the harness's own run
# leave it unset. The harness reads only the last "Tests run:" line, so the per-module summaries are
# summed into one final line; the script exits non-zero when the build or any test fails.
COPY <<'RUN_TESTS' /opt/case_study/run_tests.sh
set -e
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
$PG /opt/pgbin/initdb -D /tmp/pg -U test --auth=trust >/dev/null
$PG /opt/pgbin/pg_ctl -D /tmp/pg -o "-c listen_addresses=127.0.0.1 -c port=5432 -k /tmp" -l /tmp/pg/server.log -w -s start
/opt/pgbin/createdb -h 127.0.0.1 -U test dolphinscheduler
PGOPTIONS="--client-min-messages=warning" /opt/pgbin/psql -q -h 127.0.0.1 -U test -d dolphinscheduler -f /opt/case_study/schema.sql >/dev/null
ZOO_LOG_DIR=/tmp/zklog /opt/zookeeper/bin/zkServer.sh start >/dev/null 2>&1
cd /app
set +e
mvn -q -DskipTests install -pl dolphinscheduler-api -am
built=$?
if [ "$built" -eq 0 ]; then
  mvn -fn -Dmaven.test.failure.ignore=true -Dsurefire.excludesFile=/opt/case_study/excludes.txt \
      ${CASE_STUDY_MAXFAIL:+-Dsurefire.skipAfterFailureCount=$CASE_STUDY_MAXFAIL} \
      test -pl dolphinscheduler-common,dolphinscheduler-api 2>&1 | tee /tmp/mvn-test.log
fi
/opt/zookeeper/bin/zkServer.sh stop >/dev/null 2>&1
$PG /opt/pgbin/pg_ctl -D /tmp/pg -m fast -s stop
[ "$built" -eq 0 ] || { echo "Tests run: 0, Failures: 0, Errors: 1, Skipped: 0"; exit 1; }
awk '/Tests run: [0-9]+, Failures: [0-9]+, Errors: [0-9]+, Skipped: [0-9]+$/ {
       sub(/.*Tests run: /, ""); split($0, n, /, [A-Za-z]+: /)
       t += n[1]; f += n[2]; e += n[3]; s += n[4] }
     END { printf "Tests run: %d, Failures: %d, Errors: %d, Skipped: %d\n", t, f, e, s; exit (t == 0 || f + e > 0) }' \
    /tmp/mvn-test.log
RUN_TESTS

# The Maven image's entrypoint copies files into /root/.m2, which the runner's non-root user cannot write.
ENTRYPOINT []
WORKDIR /app
