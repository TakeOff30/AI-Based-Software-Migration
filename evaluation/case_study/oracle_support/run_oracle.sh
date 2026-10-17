# The oracle as its own pytest process: its own ini, rootdir and conftest under /opt/case_study/oracle,
# nothing from the agent's tree (--confcutdir, -o addopts=). Pass --installed when the tree is already
# installed. Writes $CASE_STUDY_JUNIT_DIR/oracle.xml when that variable is set.
set -u
if [ "${1:-}" != "--installed" ]; then
  sh /opt/case_study/install.sh || exit 3
fi
. /opt/case_study/offline_env.sh
cd /opt/case_study/oracle || exit 3
exec python -m pytest -c /opt/case_study/oracle/pytest.ini --rootdir=/opt/case_study/oracle \
  --confcutdir=/opt/case_study/oracle -o addopts= -p no:cacheprovider -p no:warnings -rfE --tb=short -q \
  ${CASE_STUDY_JUNIT_DIR:+--junitxml=$CASE_STUDY_JUNIT_DIR/oracle.xml} /opt/case_study/oracle
