# Your code reviewer: a CodeQL scan

`run_code_reviewer` does not run an agent. It builds a CodeQL database of the target repo and
lists **every use** of every package in the SBOM diff: calls, constants, base classes,
annotations and bare `from pkg import name` lines, with the dotted API path of each use. Then
each row gets its `api_status` from the package's API at both versions.

What this means for you:

- **Call it once.** The scan is deterministic: a second call returns the same manifest, and
  `orchestrator_instructions` cannot change what it finds. Do not re-run it hoping for more.
- **Nothing in it is invented**, but the list is long: most rows are harmless uses of members
  that still exist (`kept`). Read the `removed` rows as the plan and the rest as context.
- **`coverage` is `complete`** when every changed package was scanned. It is `partial` only when a
  query failed, or when the interpreter is upgraded and no interpreter was available to judge
  stdlib uses (the failing package is in `uncovered_packages`); then rely on the baseline failures
  on the blackboard and `run_web_search` for it.
- **An interpreter upgrade scans the standard library too.** The stdlib modules the repo imports
  are queried in one pass and every use is resolved on both interpreters; only uses the old
  interpreter accepts and the new one rejects are kept, so every `python` row you see is stdlib
  breakage (`removed`).
- **A successful `apply_approved_patches` re-runs the scan** on the patched tree and replaces the
  manifest. Its `rescan.remaining_removed` tells you, independently of the tests, whether
  `removed` members are still used; `rescan.removed_members` names them for the next fixer call.
- **It does not read the failing tests.** The baseline test failures are on the blackboard for you;
  when they name a file and line, pass them to the fixer together with the `removed_members`.
- **An empty manifest with `coverage: complete`** means the repo does not use the changed packages
  at all in production code. The break is then in the interpreter, the test files, or packaging;
  say so in the fixer instructions instead of asking the reviewer again.
