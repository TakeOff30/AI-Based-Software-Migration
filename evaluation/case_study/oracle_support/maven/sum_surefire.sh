# sum_surefire.sh LOG: one "Tests run:" line summing every module's Surefire summary in LOG (the agents and
# the harness read the last such line). A module that failed to build (its tests ignore failures, so only a
# compile or plugin error fails it) counts as one error, as does a failed build without a reactor summary:
# under -fn Maven goes on to the next module and exits 0. Exits non-zero when nothing ran or anything failed.
awk '/Tests run: [0-9]+, Failures: [0-9]+, Errors: [0-9]+, Skipped: [0-9]+$/ {
       sub(/.*Tests run: /, ""); split($0, n, /, [A-Za-z]+: /)
       t += n[1]; f += n[2]; e += n[3]; s += n[4]; next }
     /^\[INFO\] [^ ]+ \.+ FAILURE \[/ { failed_modules += 1 }
     /^\[INFO\] BUILD FAILURE/ { build_failure = 1 }
     END { e += failed_modules ? failed_modules : build_failure
           printf "Tests run: %d, Failures: %d, Errors: %d, Skipped: %d\n", t, f, e, s; exit (t == 0 || f + e > 0) }' "$1"
