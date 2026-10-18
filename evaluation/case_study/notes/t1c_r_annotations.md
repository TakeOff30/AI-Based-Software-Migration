# Java R query: count annotations, type uses and static fields (change for recon-pipeline)

Audit of the dolphinscheduler pilots, item 2 (branch `cs/T1c-audit-design`). Not applied there: the
query lives in `candidate_retrieval/ecosystems/maven.py`, which belongs to the recon-pipeline branch.

## Why

The Java query selects `Call`s only. On dolphinscheduler (fastjson) it misses every line that names a
fastjson type without calling it. Those lines stop compiling once fastjson leaves the pom, so each is a
required edit. `ResourceComponent.java` (`@JSONType`, 9x `@JSONField`) has no call at all, so it was
in neither R nor the pipeline's manifest; pilot 3 met it as 24 compile errors in round 2.
It also weakens `outgoing_removed` (substitution: no residual rows): annotations and type uses left
behind are not residual rows.

## Measured (case-study image, CodeQL 2.27.0, untouched base c8ab27ac, scope modules)

| query | sites | files | members |
| --- | --- | --- | --- |
| calls (current) | 113 | 16 | 13 |
| calls + annotations + type uses + static fields | 135 | 18 | 21 |

The 22 new sites: 10 annotations (all ResourceComponent.java), 12 type uses (ProcessDefinitionService 3,
DataSourceParam 2, DependentParam 2, ProcessAddTaskParam 2 = its only fastjson lines, JSONUtils 2,
ProcessService 1). `SerializerFeature.SortField` (2 rows) shares lines with calls already in R.

## Proposed query body (replaces `from Call call ... loc = call.getLocation()`)

```ql
from Top use, RefType declaring, string member, Location loc
where
  (
    exists(Call call, Callable callee |
      use = call and callee = call.getCallee() and declaring = callee.getDeclaringType() and
      member = declaring.getName() + "." + callee.getName())
    or
    exists(Annotation annotation |
      use = annotation and declaring = annotation.getType() and member = "@" + declaring.getName())
    or
    exists(TypeAccess access |
      use = access and declaring = access.getType() and member = declaring.getName() and
      not exists(MethodCall c | c.getQualifier() = access) and
      not exists(FieldAccess f | f.getQualifier() = access))
    or
    exists(FieldAccess access |
      use = access and declaring = access.getField().getDeclaringType() and
      member = declaring.getName() + "." + access.getField().getName())
  ) and
  targetPackage(declaring.getPackage().getName()) and
  loc = use.getLocation()
```

## Follow-ups that come with it

- Member names of type rows: use the erasure / source declaration name; as written, anonymous
  `TypeReference<HashMap<String,String>>` subclasses each count as a member (3 extra).
- Candidate retrieval's API mapping reads members: decide whether type and annotation rows are mapped
  (`@JSONField` -> Gson `@SerializedName`/`@Expose` is real mapping work) or filtered out there.
- `evaluation/case_study/subject.py` `Subject.measurement_key()` does not include the query, so cached
  R_pre / measured.json would not be recomputed. Add the query text (or a version) to the key.
- `api_breadth` should count call members only, or it grows with every type name (13 -> 21 here).
- Python subjects: check whether the Python query already counts decorators and annotations (decorators
  are calls there), so both ecosystems define R the same way.
