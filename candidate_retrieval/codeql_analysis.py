import csv
import logging
import os
import subprocess
from pathlib import Path

logger = logging.getLogger(__name__)

CODEQL_TEMPLATE = """/**
 * @name Extract Python Library Usage Dynamically
 * @description Finds all calls to a dynamically injected library name.
 * @kind problem
 * @id python/extract-dynamic-library-api
 */

import python
import semmle.python.ApiGraphs

from API::CallNode callNode, string memberName
where
  callNode = API::moduleImport("{library_name}").getMember(memberName).getACall()

select callNode.getLocation(),
       memberName,
       "The codebase calls the '" + memberName + "' method from {library_name}."
"""

DEFAULT_OUTPUT_DIR = Path("./codeql_analysis")


def parse_codeql_csv(csv_path: Path | str) -> list[dict[str, str]]:
    path = Path(csv_path)
    if not path.exists():
        return []

    with path.open("r", encoding="utf-8") as handle:
        reader = csv.DictReader(handle)
        return [dict(row) for row in reader]


def generate_codeql_database(
    path_to_repo: str,
    output_dir: Path | str = DEFAULT_OUTPUT_DIR,
) -> str:
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    db_path = out / "repo-db"

    logger.info("Creating CodeQL database for repo=%s", path_to_repo)
    subprocess.run(
        [
            "codeql",
            "database",
            "create",
            str(db_path),
            "--language=python",
            f"--source-root={path_to_repo}",
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    logger.info("CodeQL database created at %s", db_path)
    return str(db_path)


def query_codeql_database(
    library: str,
    db_path: str,
    output_dir: Path | str = DEFAULT_OUTPUT_DIR,
) -> list[dict[str, str]]:
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)

    rendered_query = CODEQL_TEMPLATE.format(library_name=library)
    temp_query_path = out / f"find_{library}_query.ql"
    bqrs_path = out / f"{library}_usage.bqrs"
    csv_path = out / f"{library}_usage.csv"

    temp_query_path.write_text(rendered_query, encoding="utf-8")

    try:
        logger.info("Running CodeQL query for library=%s", library)
        subprocess.run(
            [
                "codeql",
                "query",
                "run",
                str(temp_query_path),
                f"--database={db_path}",
                f"--output={bqrs_path}",
                "--additional-packs=codeql/python-all",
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
        logger.info("CodeQL query returned %d rows", len(results))
        return results

    except subprocess.CalledProcessError as exc:
        logger.error("CodeQL failed for library=%s: %s", library, exc.stderr)
        raise

    finally:
        for path in (temp_query_path, bqrs_path):
            if path.exists():
                path.unlink()


def run_codeql_analysis(
    target_repo: str,
    library_name: str,
    output_dir: Path | str = DEFAULT_OUTPUT_DIR,
) -> list[dict[str, str]]:
    db_path = generate_codeql_database(target_repo, output_dir=output_dir)
    return query_codeql_database(library_name, db_path, output_dir=output_dir)
