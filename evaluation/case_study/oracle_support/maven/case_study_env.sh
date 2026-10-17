# Is the Maven test environment the one the study claims? Runs inside the subject image, in the tree's folder:
#
#   sh -s -- "com.fasterxml.jackson.core:jackson-databind" "com.alibaba:fastjson" "module-a,module-b" < case_study_env.sh
#
# prints `{"target_roots": {"g:a": ["com.x.y"]}, "problems": [...]}` as its last line. A target must be a
# dependency of the scope modules and a source must not be; a target's root is the package all of its
# classes share, read from its jar.
targets=$1 sources=$2 modules=$3
problems="" roots=""
add_problem() { problems="${problems:+$problems,}\"$1\""; }
[ -f pom.xml ] || { echo "{\"target_roots\": {}, \"problems\": [\"no pom.xml in $PWD\"]}"; exit 0; }
tree=/tmp/case_study_tree.txt
rm -f "$tree"
if ! mvn -q dependency:tree -DoutputType=text -DoutputFile="$tree" -DappendOutput=true -pl "$modules" -am >/tmp/case_study_tree.log 2>&1; then
  add_problem "mvn dependency:tree failed on $modules: $(tail -c 600 /tmp/case_study_tree.log | tr '\n"\\' '   ')"
fi
for coord in $sources; do
  found=$(grep -E "[ -]$coord:[a-z-]+:" "$tree" 2>/dev/null | head -1 | sed 's/^[ |+\\-]*//')
  [ -n "$found" ] && add_problem "source library $coord is still a dependency of the scope modules ($found)"
done
for coord in $targets; do
  line=$(grep -E "[ -]$coord:jar:" "$tree" 2>/dev/null | head -1 | sed 's/^[ |+\\-]*//')
  if [ -z "$line" ]; then
    add_problem "target library $coord is not a dependency of the scope modules"
    continue
  fi
  group=${coord%%:*} artifact=${coord#*:}
  version=$(echo "$line" | cut -d: -f4)
  jar="/opt/m2/$(echo "$group" | tr . /)/$artifact/$version/$artifact-$version.jar"
  [ -f "$jar" ] || mvn -q dependency:get -Dartifact="$coord:$version" -Dtransitive=false >/dev/null 2>&1
  if [ ! -f "$jar" ]; then
    add_problem "target library $coord:$version is not in the local repository"
    continue
  fi
  root=$(jar tf "$jar" | grep '\.class$' | grep -v -e '^META-INF/' -e 'module-info.class' | sed 's|/[^/]*$||' | sort -u \
    | awk 'NR == 1 { p = $0; next } { while (index($0 "/", p "/") != 1) sub(/\/?[^\/]*$/, "", p) } END { gsub("/", ".", p); print p }')
  roots="${roots:+$roots, }\"$coord\": [${root:+\"$root\"}]"
done
echo "{\"target_roots\": {$roots}, \"problems\": [$problems]}"
