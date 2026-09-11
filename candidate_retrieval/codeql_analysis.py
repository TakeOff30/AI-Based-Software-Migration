import csv
import logging
import shutil
import subprocess
from pathlib import Path

logger = logging.getLogger(__name__)

_CODEQL_PACK_DIR = Path(__file__).resolve().parent / "codeql_pack"

CODEQL_TEMPLATE = """/**
 * @name Extract Python Library Usage Dynamically
 * @description Finds all calls to a dynamically injected library name.
 * @kind table
 * @id python/extract-dynamic-library-api
 */

import python
import semmle.python.ApiGraphs

from API::CallNode callNode, string memberName, Location loc
where
  callNode = API::moduleImport("{library_name}").getMember(memberName).getACall() and
  loc = callNode.getLocation()

select loc.getFile().getAbsolutePath() as filePath,
       loc.getStartLine() as startLine,
       loc.getEndLine() as endLine,
       memberName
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


def _prepare_query_pack(
    library: str,
    output_dir: Path,
) -> tuple[Path, Path]:
    """Render the dynamic query inside a CodeQL pack so python imports resolve."""
    pack_dir = output_dir / "query_pack"
    if pack_dir.exists():
        shutil.rmtree(pack_dir)
    shutil.copytree(_CODEQL_PACK_DIR, pack_dir)

    query_path = pack_dir / f"find_{library}_query.ql"
    query_path.write_text(
        CODEQL_TEMPLATE.format(library_name=library),
        encoding="utf-8",
    )

    subprocess.run(
        ["codeql", "pack", "install", str(pack_dir)],
        check=True,
        capture_output=True,
        text=True,
    )
    return pack_dir, query_path


def query_codeql_database(
    library: str,
    db_path: str,
    output_dir: Path | str = DEFAULT_OUTPUT_DIR,
) -> list[dict[str, str]]:
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)

    _, query_path = _prepare_query_pack(library, out)
    bqrs_path = out / f"{library}_usage.bqrs"
    csv_path = out / f"{library}_usage.csv"

    try:
        logger.info("Running CodeQL query for library=%s", library)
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
        logger.info("CodeQL query returned %d rows", len(results))
        return results

    except subprocess.CalledProcessError as exc:
        logger.error("CodeQL failed for library=%s: %s", library, exc.stderr)
        raise

    finally:
        if bqrs_path.exists():
            bqrs_path.unlink()
        pack_dir = out / "query_pack"
        if pack_dir.exists():
            shutil.rmtree(pack_dir)


def run_codeql_analysis(
    target_repo: str,
    library_name: str,
    output_dir: Path | str = DEFAULT_OUTPUT_DIR,
) -> list[dict[str, str]]:
    db_path = generate_codeql_database(target_repo, output_dir=output_dir)
    return query_codeql_database(library_name, db_path, output_dir=output_dir)
