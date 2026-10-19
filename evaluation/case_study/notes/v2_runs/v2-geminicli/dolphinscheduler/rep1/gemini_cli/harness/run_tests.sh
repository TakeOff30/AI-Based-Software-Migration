# Case-study harness: the tests run in a fresh container on this tree, not in this shell.
id=$(date +%s%N)-$$
mkdir -p /tmp/case_study_checks/requests /tmp/case_study_checks/responses
touch /tmp/case_study_checks/requests/$id
i=0
while [ ! -f /tmp/case_study_checks/responses/$id.exit ] && [ $i -lt 4200 ]; do sleep 0.5; i=$((i+1)); done
if [ ! -f /tmp/case_study_checks/responses/$id.exit ]; then echo "the harness did not answer within 2100s"; exit 3; fi
cat /tmp/case_study_checks/responses/$id.out
exit $(cat /tmp/case_study_checks/responses/$id.exit)
