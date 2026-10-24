# The test command of a subject with an oracle: install the tree once, run the oracle, then the
# project's suite (run_suite.sh, from the subject's Dockerfile). The suite runs last so its summary
# is the last line pytest prints. CASE_STUDY_SKIP_ORACLE=1 runs the suite alone (the harness scores
# the oracle in a container of its own). Fails when either fails.
set -u
sh /opt/case_study/install.sh || exit 3
. /opt/case_study/offline_env.sh
oracle=0
if [ "${CASE_STUDY_SKIP_ORACLE:-0}" != "1" ]; then
  # No path in the header: agents that saw one went looking for the oracle's source.
  echo "=== oracle: its own test process ==="
  sh /opt/case_study/run_oracle.sh --installed
  oracle=$?
  echo "=== project test suite ==="
fi
sh /opt/case_study/run_suite.sh
suite=$?
# run_suite.sh exits 3 when it cannot start the tests (no /app, PostgreSQL or ZooKeeper down); the harness
# reads this line as an infrastructure failure (runner._ENVIRONMENT_DOWN_MARKER).
if [ "$suite" -eq 3 ]; then
  echo "=== the test environment did not start ==="
  exit 3
fi
[ "$oracle" -eq 0 ] && [ "$suite" -eq 0 ]
