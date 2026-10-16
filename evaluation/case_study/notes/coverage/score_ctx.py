"""Share of R call sites executed by passing tests, overall and by tests that do not use Lightning.

usage: score_ctx.py <R_pre.csv> <coverage.json with contexts> <pytest json report> <repo root> [uncovered.csv]
"""
import csv, json, re, sys
from collections import defaultdict
from pathlib import Path

rows_csv, cov_json, report_json, repo = sys.argv[1:5]
out_csv = sys.argv[5] if len(sys.argv) > 5 else None
repo = Path(repo).resolve()
USES_LIGHTNING = re.compile(r"^\s*(from|import)\s+(lightning|pytorch_lightning)\b|\bpl\.(Trainer|LightningModule)\b", re.M)

passed = {t["nodeid"] for t in json.load(open(report_json))["tests"] if t["outcome"] == "passed"}
lightning_files = {str(p.relative_to(repo)) for p in (repo / "tests").rglob("*.py") if USES_LIGHTNING.search(p.read_text(errors="ignore"))}

line_tests = {}
for path, data in json.load(open(cov_json))["files"].items():
    p = Path(path)
    key = str(p.resolve().relative_to(repo)) if p.is_absolute() else path
    line_tests[key] = {int(n): {c.rsplit("|", 1)[0] for c in ctxs if c} for n, ctxs in data.get("contexts", {}).items()}

sites = {}
for r in csv.DictReader(open(rows_csv)):
    sites[(r["file"], int(r["line_start"]))] = int(r["line_end"])


def tests_at(f, start, end):
    lines = line_tests.get(f, {})
    return {t for n in range(start, end + 1) for t in lines.get(n, ())} & passed


tally = defaultdict(lambda: [0, 0, 0])
missing = []
for (f, start), end in sorted(sites.items()):
    ts = tests_at(f, start, end)
    free = {t for t in ts if t.split("::", 1)[0] not in lightning_files}
    tally[f][0] += bool(ts)
    tally[f][1] += bool(free)
    tally[f][2] += 1
    if not free:
        missing.append((f, start, end, "lightning-test-only" if ts else "not-run"))

n = len(sites)
a = sum(v[0] for v in tally.values())
b = sum(v[1] for v in tally.values())
print(f"tests passed: {len(passed)}; test files using Lightning: {len(lightning_files)}")
print(f"R sites executed by passing tests:               {a}/{n} = {a / n:.0%}")
print(f"R sites executed by passing Lightning-free tests: {b}/{n} = {b / n:.0%}")
print("files with uncovered sites (free / any / sites):")
for f, (x, y, z) in sorted(tally.items(), key=lambda kv: kv[1][2] - kv[1][1], reverse=True):
    if y < z:
        print(f"  {y:4} / {x:4} / {z:<4} {f}")
if out_csv:
    with open(out_csv, "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["file", "line_start", "line_end", "status"])
        w.writerows(missing)
