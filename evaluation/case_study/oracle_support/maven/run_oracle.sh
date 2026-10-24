# The oracle of a Maven subject as its own Maven project (/opt/case_study/oracle/pom.xml), built against the
# modules install.sh put in the local repository: no test source or test configuration of the agent's tree
# is compiled or read. Pass --installed when the tree is already installed. Writes
# $CASE_STUDY_JUNIT_DIR/oracle.xml when that variable is set.
set -u
if [ "${1:-}" != "--installed" ]; then
  sh /opt/case_study/install.sh || exit 3
fi
. /opt/case_study/offline_env.sh
rm -rf /tmp/case_study_oracle && cp -r /opt/case_study/oracle /tmp/case_study_oracle && cd /tmp/case_study_oracle || exit 3
mvn -Dmaven.test.failure.ignore=true -DtrimStackTrace=false test 2>&1 | tee /tmp/case_study_oracle.log
[ -n "${CASE_STUDY_JUNIT_DIR:-}" ] && sh /opt/case_study/merge_junit.sh "$CASE_STUDY_JUNIT_DIR/oracle.xml" target/surefire-reports
sh /opt/case_study/sum_surefire.sh /tmp/case_study_oracle.log
