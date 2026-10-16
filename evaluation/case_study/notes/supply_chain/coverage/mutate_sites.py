"""Break each call site in turn and check that the oracle tests notice.

usage: mutate_sites.py <R_pre.csv> <repo> <out.csv> <pytest args...>

Mutants per site statement:
  raise   a `raise RuntimeError` inserted before the statement (the site can no longer run)
  name    for a module-level `from X import Name`: Name becomes a fresh class nobody raises or returns
  value   for a capability check (supports_*/get_supported_*): the call answers the opposite
A mutant is killed when the tests fail. Each file is restored after its mutant.
"""
import csv
import re
import subprocess
import sys
from pathlib import Path

from score_ctx import _parser, read_sites

CAPABILITY = re.compile(r"litellm\.(supports_\w+|get_supported_openai_params)\([^()]*\)")


def statements(sites, repo):
    starts = {}
    for f, start, end in sites:
        first = _parser(repo / f).first_line(start)
        starts.setdefault((f, first), []).append(start)
    return sorted(starts)


def mutants(f: str, line: int, source: list[str]):
    text = source[line - 1]
    indent = text[: len(text) - len(text.lstrip())]
    imported = re.match(r"\s*from\s+\S+\s+import\s+(\w+)\s*$", text)
    if imported and not indent:
        yield "name", source[: line - 1] + [f"class {imported.group(1)}(Exception): ...\n"] + source[line:]
    else:
        yield "raise", source[: line - 1] + [f'{indent}raise RuntimeError("mutant")\n'] + source[line - 1 :]
    match = CAPABILITY.search(text)
    if match:
        opposite = "[]" if match.group(1).startswith("get_") else "(not " + match.group(0) + ")"
        yield "value", source[: line - 1] + [text.replace(match.group(0), opposite, 1)] + source[line:]


def run(repo: Path, pytest_args: list[str]) -> bool:
    proc = subprocess.run([sys.executable, "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider", "-o", "addopts=", *pytest_args],
                          cwd=repo, capture_output=True, text=True)
    return proc.returncode == 0


def main(rows_csv, repo, out_csv, *pytest_args):
    repo = Path(repo).resolve()
    results = []
    for f, line in statements(read_sites(rows_csv), repo):
        path = repo / f
        original = path.read_text()
        for kind, mutated in mutants(f, line, original.splitlines(keepends=True)):
            try:
                path.write_text("".join(mutated))
                killed = not run(repo, list(pytest_args))
            finally:
                path.write_text(original)
            results.append((f, line, kind, "killed" if killed else "survived"))
            print(f"{'killed  ' if killed else 'SURVIVED'} {kind:5} {f}:{line}", flush=True)
    with open(out_csv, "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["file", "statement_line", "mutant", "result"])
        w.writerows(results)
    killed = sum(r[3] == "killed" for r in results)
    print(f"killed {killed}/{len(results)} mutants")


if __name__ == "__main__":
    if len(sys.argv) < 4:
        sys.exit(__doc__)
    main(*sys.argv[1:])
