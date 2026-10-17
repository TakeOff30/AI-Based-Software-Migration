# Sourced by run_tests.sh and run_oracle.sh after the install: tests run offline. A dead proxy blocks
# every outbound request; loopback stays reachable for the oracle's local fake provider.
export HTTPS_PROXY=http://127.0.0.1:9 HTTP_PROXY=http://127.0.0.1:9 https_proxy=http://127.0.0.1:9 http_proxy=http://127.0.0.1:9
export NO_PROXY=127.0.0.1,localhost no_proxy=127.0.0.1,localhost
export PYTHONHASHSEED=0 PYTHONPATH=/opt/case_study COLUMNS=250
