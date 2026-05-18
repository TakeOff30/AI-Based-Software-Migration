from pathlib import Path
from utils.agent_utils import tool_guard


@tool_guard
def save_report(report_path: str, content: str) -> dict:
    """
    Write the final migration report to a Markdown file, replacing any
    existing content. Call this once at the end of a successful or aborted
    pipeline run to persist the full report.

    Args:
        report_path: Absolute path where the report file should be written.
            Conventionally target_repo_path/MIGRATION_REPORT.md.
        content: Full Markdown content of the report.

    Returns:
        {
          "status": "success",
          "report_path": "/repo/target/MIGRATION_REPORT.md",
          "bytes_written": 4096
        }
    """
    path = Path(report_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    encoded = content.encode("utf-8")
    path.write_bytes(encoded)
    return {
        "status": "success",
        "report_path": str(path),
        "bytes_written": len(encoded),
    }


@tool_guard
def append_report_section(
    report_path: str,
    section_title: str,
    content: str,
    level: int = 2,
) -> dict:
    """
    Append a new section to an existing Markdown report file. Creates the
    file if it does not exist yet. Use this incrementally as each agent
    completes its work so intermediate state is preserved if the pipeline
    aborts before the final save_report call.

    Args:
        report_path: Absolute path to the report file.
        section_title: Title text for the new section (without # prefix).
        content: Markdown body of the section.
        level: Heading level (1-6). Default 2 (##).

    Returns:
        {
          "status": "success",
          "report_path": "/repo/target/MIGRATION_REPORT.md",
          "section": "## CodeRetriever Results"
        }
    """
    if not 1 <= level <= 6:
        return {
            "status": "error",
            "message": f"Invalid heading level {level}: must be between 1 and 6.",
        }

    path = Path(report_path)
    path.parent.mkdir(parents=True, exist_ok=True)

    heading = f"{'#' * level} {section_title}"
    section = f"\n{heading}\n\n{content}\n"

    with path.open("a", encoding="utf-8") as f:
        f.write(section)

    return {
        "status": "success",
        "report_path": str(path),
        "section": heading,
    }
