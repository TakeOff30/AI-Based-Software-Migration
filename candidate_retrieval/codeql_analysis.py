"""Drive the CodeQL CLI to extract library usage from a client codebase.

The query and the language are supplied by an `Ecosystem`; this module only knows
how to build a database, render a query inside a pack so imports resolve, run it,
and decode the result. Rows always carry the same four named columns
(`filePath`, `startLine`, `endLine`, `memberName`) regardless of language.
"""

from __future__ import annotations

import csv
import logging
import re
import shutil
import subprocess
from pathlib import Path

from candidate_retrieval.ecosystems import Ecosystem

logger = logging.getLogger(__name__)

DEFAULT_OUTPUT_DIR = Path("./codeql_analysis")

_UNSAFE_IN_FILENAME = re.compile(r"[^A-Za-z0-9_.-]+")


def parse_codeql_csv(csv_path: Path | str) -> list[dict[str, str]]:
    path = Path(csv_path)
    if not path.exists():
        return []

    with path.open("r", encoding="utf-8") as handle:
        reader = csv.DictReader(handle)
        return [dict(row) for row in reader]


def _artifact_slug(label: str) -> str:
    """Filesystem-safe stem; Maven coordinates carry `:` and `.`."""
    return _UNSAFE_IN_FILENAME.sub("_", label).strip("._-") or "usage"


class CodeQLAnalyzer:
    """Builds and queries a CodeQL database for one ecosystem."""

    def __init__(self, ecosystem: Ecosystem, *, output_dir: Path | str = DEFAULT_OUTPUT_DIR):
        self._ecosystem = ecosystem
        self._output_dir = Path(output_dir)

    @property
    def output_dir(self) -> Path:
        return self._output_dir

    def create_database(self, repo_path: str | Path) -> str:
        self._output_dir.mkdir(parents=True, exist_ok=True)
        db_path = self._output_dir / f"repo-db-{self._ecosystem.codeql_language}"

        # `codeql database create` refuses to write into an existing directory, so a
        # second run against a persistent output dir would fail on the first one's
        # leftovers. The database is a derived artifact; rebuilding it is correct.
        if db_path.exists():
            logger.info("Removing stale CodeQL database at %s", db_path)
            shutil.rmtree(db_path)

        logger.info(
            "Creating %s CodeQL database for repo=%s",
            self._ecosystem.codeql_language,
            repo_path,
        )
        subprocess.run(
            [
                "codeql",
                "database",
                "create",
                str(db_path),
                f"--language={self._ecosystem.codeql_language}",
                f"--source-root={repo_path}",
                *self._ecosystem.codeql_database_args(),
            ],
            check=True,
            capture_output=True,
            text=True,
        )
        logger.info("CodeQL database created at %s", db_path)
        return str(db_path)

    def prepare_query_pack(self, prefixes: list[str], label: str) -> tuple[Path, Path]:
        """Render the query inside a copy of the pack so its imports resolve."""
        self._output_dir.mkdir(parents=True, exist_ok=True)
        pack_dir = self._output_dir / "query_pack"
        if pack_dir.exists():
            shutil.rmtree(pack_dir)
        shutil.copytree(self._ecosystem.codeql_pack_dir(), pack_dir)

        query_path = pack_dir / f"find_{_artifact_slug(label)}_query.ql"
        query_path.write_text(self._ecosystem.codeql_query(prefixes), encoding="utf-8")

        # `pack install` contacts the registry even when every pack is cached, so an
        # offline (replay) run would fail here; resolving the library path does not.
        resolved = subprocess.run(
            ["codeql", "resolve", "library-path", f"--query={query_path}"],
            capture_output=True,
            text=True,
        )
        if resolved.returncode != 0:
            subprocess.run(
                ["codeql", "pack", "install", str(pack_dir)],
                check=True,
                capture_output=True,
                text=True,
            )
        return pack_dir, query_path

    def query(self, prefixes: list[str], db_path: str, *, label: str) -> list[dict[str, str]]:
        slug = _artifact_slug(label)
        _, query_path = self.prepare_query_pack(prefixes, label)
        bqrs_path = self._output_dir / f"{slug}_usage.bqrs"
        csv_path = self._output_dir / f"{slug}_usage.csv"

        try:
            logger.info("Running CodeQL query for %s (prefixes=%s)", label, prefixes)
            subprocess.run(
                [
                    "codeql",
                    "query",
                    "run",
                    str(query_path),
                    f"--database={db_path}",
                    f"--output={bqrs_path}",
                ],
                check=True,
                capture_output=True,
                text=True,
            )

            subprocess.run(
                [
                    "codeql",
                    "bqrs",
                    "decode",
                    str(bqrs_path),
                    "--format=csv",
                    f"--output={csv_path}",
                ],
                check=True,
                capture_output=True,
                text=True,
            )

            results = parse_codeql_csv(csv_path)
            logger.info("CodeQL query returned %d rows for %s", len(results), label)
            return results

        except subprocess.CalledProcessError as exc:
            logger.error("CodeQL failed for %s: %s", label, exc.stderr)
            raise

        finally:
            bqrs_path.unlink(missing_ok=True)
            pack_dir = self._output_dir / "query_pack"
            if pack_dir.exists():
                shutil.rmtree(pack_dir)

    def analyse(self, repo_path: str | Path, prefixes: list[str], *, label: str) -> list[dict[str, str]]:
        return self.query(prefixes, self.create_database(repo_path), label=label)
