# merge_junit.sh OUT DIR...: the Surefire reports (TEST-*.xml) under each DIR as one junit file.
out=$1; shift
{
  echo '<?xml version="1.0" encoding="UTF-8"?>'
  echo '<testsuites>'
  for dir in "$@"; do
    for f in "$dir"/TEST-*.xml; do
      [ -f "$f" ] && sed '/^<?xml[^>]*?>$/d' "$f"
    done
  done
  echo '</testsuites>'
} > "$out"
