"""Share of a subject's call sites (R) that tests execute, from a JaCoCo XML report.

usage:
  score_jacoco.py <R_pre.csv> <tracked-files.txt> <uncovered.csv> <label>=<report.xml> [<label>=<report.xml> ...]

Each report is scored on its own: the first is normally the run of TPL-free passing test classes,
the second the run of all test classes. Rows on files git does not track are dropped first
(case-insensitive file systems make CodeQL extract some files twice). The uncovered CSV lists the
sites the first report misses.
"""
import csv
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

Site = tuple[str, int, int]


def executed_lines(report: Path) -> dict[str, set[int]]:
    """Lines with at least one covered instruction, keyed by `package/path/File.java`."""
    lines: dict[str, set[int]] = {}
    for package in ET.parse(report).getroot().iter("package"):
        for source in package.iter("sourcefile"):
            ran = {int(line.get("nr")) for line in source.iter("line") if int(line.get("ci", "0")) > 0}
            lines.setdefault(f"{package.get('name')}/{source.get('name')}", set()).update(ran)
    return lines


def _report_key(path: str, keys: set[str]) -> str | None:
    for root in ("/src/main/java/", "/src/main/kotlin/", "src/main/java/"):
        if root in path:
            key = path.rsplit(root, 1)[1]
            return key if key in keys else None
    return next((key for key in keys if path.endswith("/" + key)), None)


def score(sites: list[Site], executed: dict[str, set[int]]) -> tuple[list[Site], list[Site]]:
    keys = set(executed)
    covered, uncovered = [], []
    for site in sites:
        path, start, end = site
        key = _report_key(path, keys)
        ran = key is not None and any(line in executed[key] for line in range(start, end + 1))
        (covered if ran else uncovered).append(site)
    return covered, uncovered


def read_sites(rows_csv: str, tracked: set[str]) -> list[Site]:
    sites = {}
    for row in csv.DictReader(open(rows_csv)):
        if row["file"] in tracked:
            sites[(row["file"], int(row["line_start"]))] = int(row["line_end"])
    return [(f, start, end) for (f, start), end in sorted(sites.items())]


def main(argv: list[str]) -> None:
    rows_csv, tracked_txt, uncovered_csv, *reports = argv
    tracked = set(Path(tracked_txt).read_text().split())
    sites = read_sites(rows_csv, tracked)
    first_uncovered: list[Site] | None = None
    for spec in reports:
        label, report = spec.split("=", 1)
        covered, uncovered = score(sites, executed_lines(Path(report)))
        print(f"{label}: {len(covered)}/{len(sites)} sites run ({100 * len(covered) / max(len(sites), 1):.0f}%)")
        if first_uncovered is None:
            first_uncovered = uncovered
    with open(uncovered_csv, "w", newline="") as out:
        writer = csv.writer(out)
        writer.writerow(["file", "line_start", "line_end"])
        writer.writerows(first_uncovered or [])


if __name__ == "__main__":
    main(sys.argv[1:])
