#!/bin/sh
# Offline coverage of a Maven project's call sites into a TPL, scored per test class.
#
# usage: run_cov_maven.sh <checkout> <image> <out-dir> <package-prefix[:prefix...]> <tpl-regex> [mvn args...]
#   e.g. run_cov_maven.sh ./PowerJob maven:3.9.9-eclipse-temurin-8 out/powerjob tech.powerjob 'com\.alibaba\.fastjson' -pl powerjob-server -am
#
# 1. network on:  mvn install -DskipTests (with $INSTALL_ARGS when set, e.g. -pl <module> -am), then the
#    selected tests once (downloads test-time plugins)
# 2. network off: mvn -o test, JaCoCo agent on every JVM            -> all.exec, surefire reports
# 3. network off: mvn -o test -Dtest=<eligible classes>, same agent -> eligible.exec
#    eligible = test classes with no failure or error in step 2 whose source does not match <tpl-regex>
# 4. jacococli report for both -> all.xml, eligible.xml (score them with score_jacoco.py)
#
# SKIP_NETWORK=1 skips step 1 when an earlier run already did it; REPORT_ONLY=1 runs step 4 alone.
# OFFLINE_NET replaces --network none in steps 2-4, e.g. container:<db> to reach test services on
# localhost from a container that sits on an --internal network (no internet).
# DOCKER_ARGS adds docker run options, e.g. "-e TZ=Asia/Shanghai" for tests that assume a time zone.
# The agent goes in through JAVA_TOOL_OPTIONS, not argLine, because many poms set their own
# surefire argLine and would drop it. Maven Central blocked this host on 2026-10-17, so
# settings.xml mirrors it to Google's copy.
set -eu
CHECKOUT=$(cd "$1" && pwd); IMAGE=$2; mkdir -p "$3"; OUT=$(cd "$3" && pwd); PREFIX=$4; TPL=$5; shift 5
HERE=$(cd "$(dirname "$0")" && pwd)
JACOCO=0.8.12
MIRROR=https://maven-central.storage-download.googleapis.com/maven2
TOOLS=$OUT/tools; mkdir -p "$TOOLS"
[ -f "$TOOLS/jacocoagent.jar" ] || curl -fsSL -o "$TOOLS/jacocoagent.jar" "$MIRROR/org/jacoco/org.jacoco.agent/$JACOCO/org.jacoco.agent-$JACOCO-runtime.jar"
[ -f "$TOOLS/jacococli.jar" ] || curl -fsSL -o "$TOOLS/jacococli.jar" "$MIRROR/org/jacoco/org.jacoco.cli/$JACOCO/org.jacoco.cli-$JACOCO-nodeps.jar"

MVN="mvn -B -ntp -fn -Dmaven.test.failure.ignore=true -DtrimStackTrace=true -Dcheckstyle.skip -Dspotless.check.skip -Dpmd.skip -Dspotbugs.skip -Denforcer.skip -Drat.skip -Dlicense.skip -Dmaven.javadoc.skip -Dgpg.skip -Djacoco.skip"
run() {  # run <network> <shell command>
  docker run --rm --network "$1" ${DOCKER_ARGS:-} -v "$CHECKOUT:/src" -w /src -v t1c-m2:/root/.m2/repository \
    -v "$HERE/settings.xml:/root/.m2/settings.xml:ro" -v "$OUT:/out" "$IMAGE" sh -c "$2"
}
INCLUDES=$(echo "$PREFIX" | sed 's/:/.*:/g; s/$/.*/')
agent() { echo "-javaagent:/out/tools/jacocoagent.jar=destfile=/out/$1.exec,append=true,includes=$INCLUDES"; }

if [ -z "${REPORT_ONLY:-}" ]; then
[ -n "${SKIP_NETWORK:-}" ] || run bridge "$MVN -DskipTests install ${INSTALL_ARGS:-$*} && $MVN test $*" > "$OUT/1_network.log" 2>&1 || true
rm -f "$OUT/all.exec" "$OUT/eligible.exec"
find "$CHECKOUT" -path '*/target/surefire-reports' -type d -prune -exec rm -rf {} +
run "${OFFLINE_NET:-none}" "export JAVA_TOOL_OPTIONS='$(agent all)'; $MVN -o test $*" > "$OUT/2_offline_all.log" 2>&1 || true
rm -rf "$OUT/reports"; mkdir -p "$OUT/reports"
find "$CHECKOUT" -path '*/target/surefire-reports/TEST-*.xml' -exec cp {} "$OUT/reports/" \;

python3 "$HERE/eligible_tests.py" "$CHECKOUT" "$OUT/reports" "$TPL" "$OUT/eligible.txt" > "$OUT/eligible_summary.txt"
TESTS=$(paste -sd, "$OUT/eligible.txt")
run "${OFFLINE_NET:-none}" "export JAVA_TOOL_OPTIONS='$(agent eligible)'; $MVN -o test -Dsurefire.failIfNoSpecifiedTests=false -DfailIfNoTests=false -Dtest='$TESTS' $*" > "$OUT/3_offline_eligible.log" 2>&1 || true

fi

# Only the project's own packages: some builds copy third-party jars into target/classes.
CLASSES=$(for p in $(echo "$PREFIX" | tr : ' '); do (cd "$CHECKOUT" && find . -path "*/target/classes/$(echo "$p" | tr . /)" -type d); done | sed 's#^\./#--classfiles /src/#' | tr '\n' ' ')
SOURCES=$(cd "$CHECKOUT" && find . -path '*/src/main/java' -type d | sed 's#^\./#--sourcefiles /src/#' | tr '\n' ' ')
for name in all eligible; do
  [ -f "$OUT/$name.exec" ] && run "${OFFLINE_NET:-none}" "java -jar /out/tools/jacococli.jar report /out/$name.exec $CLASSES $SOURCES --xml /out/$name.xml" > "$OUT/4_report_$name.log" 2>&1 || true
done
