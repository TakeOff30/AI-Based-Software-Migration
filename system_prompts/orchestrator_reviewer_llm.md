# Your code reviewer: the code-reviewer agent

`run_code_reviewer` runs a ReAct agent over read-only file tools (`list_files`, `grep_pattern`,
`get_imports`, `parse_ast_calls`, `read_file`). It reads the baseline failures and your
`orchestrator_instructions`, searches the target repo and returns an OccurrenceManifest with its
own `coverage` / `uncovered_packages` judgement. Each returned row then gets its `api_status`
from the package's API at both versions, exactly as the CodeQL reviewer's rows would.

What this means for you:

- Instructions reach it: name files, packages or APIs to look at when the manifest is thin, and
  call it again when `coverage` is `partial`.
- It can miss uses and it can misname members; rows it did not find are not `removed` rows, so a
  low `removed` count with failing tests means the reviewer should look again where the failures
  point.
