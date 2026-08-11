# AGENTS.md

## Coding guidelines

- When generating code make it self explanatory and add comments only when needed to explain non trivial business logic.
- Apply OOP practices by adopting design patterns useful to make the code readable and reusable.
- Preventing from adding technical debt and suboptimal temporary solutions such as hacks or wrappers. Always propose the real solution to the current problem analyzed.
- Always follow SOLID principles especially single responsibility and open closed principle.
- You should always perform test driven development, unless the logic to implement is trivial. Do not generate tests for trivial simple functions that are sure to not break. Generate tests only for critical business logic.
- For each module in the codebase keep its existing README.md updated with the modifications and the explanation of the implementation.
- When you finish to implement a feature log it inside a `CHANGELOG.md` file in the root directory.
- Do not create new Markdown files. Documentation belongs in the module README that already exists, or in `CHANGELOG.md`. Create a new `.md` only when the user explicitly asks for it. Findings, setup notes and analyses that are not needed long term go in the chat reply, not in a file.

## Evaluation

- The baseline is the single-agent implementation published with TimeMachine-bench, under the `benchmark/timemachine-bench` submodule. Run it with the upstream scripts and the setup described in the paper and in `benchmark/timemachine-bench/agents/README.md` — that is the source of truth. Do not write a parallel harness, wrapper or runner for it, and do not modify the submodule: adapt through environment variables only.

Behavioral guidelines to reduce common LLM coding mistakes. Merge with project-specific instructions as needed.

**Tradeoff:** These guidelines bias toward caution over speed. For trivial tasks, use judgment.

## 1. Think Before Coding

**Don't assume. Don't hide confusion. Surface tradeoffs.**

Before implementing:
- State your assumptions explicitly. If uncertain, ask.
- If multiple interpretations exist, present them - don't pick silently.
- If a simpler approach exists, say so. Push back when warranted.
- If something is unclear, stop. Name what's confusing. Ask.

## 2. Simplicity First

**Minimum code that solves the problem. Nothing speculative.**

- No features beyond what was asked.
- No abstractions for single-use code.
- No "flexibility" or "configurability" that wasn't requested.
- No error handling for impossible scenarios.
- If you write 200 lines and it could be 50, rewrite it.

Ask yourself: "Would a senior engineer say this is overcomplicated?" If yes, simplify.

## 3. Surgical Changes

**Touch only what you must. Clean up only your own mess.**

When editing existing code:
- Don't "improve" adjacent code, comments, or formatting.
- Don't refactor things that aren't broken.
- Match existing style, even if you'd do it differently.
- If you notice unrelated dead code, mention it - don't delete it.

When your changes create orphans:
- Remove imports/variables/functions that YOUR changes made unused.
- Don't remove pre-existing dead code unless asked.

The test: Every changed line should trace directly to the user's request.

## 4. Goal-Driven Execution

**Define success criteria. Loop until verified.**

Transform tasks into verifiable goals:
- "Add validation" → "Write tests for invalid inputs, then make them pass"
- "Fix the bug" → "Write a test that reproduces it, then make it pass"
- "Refactor X" → "Ensure tests pass before and after"

For multi-step tasks, state a brief plan:
```
1. [Step] → verify: [check]
2. [Step] → verify: [check]
3. [Step] → verify: [check]
```

Strong success criteria let you loop independently. Weak criteria ("make it work") require constant clarification.

---

**These guidelines are working if:** fewer unnecessary changes in diffs, fewer rewrites due to overcomplication, and clarifying questions come before implementation rather than after mistakes.