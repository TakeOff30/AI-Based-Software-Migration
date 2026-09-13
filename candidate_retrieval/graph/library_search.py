def codeql_members_from_rows(codeql_rows: list[dict[str, str]] | None) -> list[str]:
    """Distinct API members the client codebase calls, in first-seen order."""
    if not codeql_rows:
        return []

    members: list[str] = []
    seen: set[str] = set()
    for row in codeql_rows:
        member = row.get("memberName")
        if not member:
            continue
        key = str(member).lower()
        if key in seen:
            continue
        seen.add(key)
        members.append(str(member))
    return members


def build_search_task_prompt(
    query: str,
    *,
    source_library: str,
    source_version: str,
    capabilities: list[str] | None = None,
    codeql_members: list[str] | None = None,
    ecosystem: str = "pypi",
) -> str:
    """Template for orchestrator `task(subagent_type="library_search", ...)` descriptions."""
    lines = [
        f"Find substitute {ecosystem} dependencies for {source_library} {source_version}.",
        f"Primary search angle: {query}",
        "",
        "Identify:",
        "- Alternative packages that replace the source library",
        f"- Safer or supported versions of {source_library} (upgrades, security fixes)",
        "- Named targets in migration guides, comparison posts, or advisories",
        "",
    ]

    if capabilities:
        lines.append("Capabilities the project needs from a substitute:")
        lines.extend(f"  - {capability}" for capability in capabilities[:5])
        lines.append("")

    if codeql_members:
        lines.append(f"API members used in the target codebase: {', '.join(codeql_members[:10])}")
        lines.append(
            "Prefer alternatives that cover similar APIs when mentioned in search results."
        )
        lines.append("")

    lines.extend(
        [
            "Use web_search one or two times with focused queries derived from the "
            "primary search angle and the source library context above.",
            "Call get_document on a result whose snippet is too short to judge.",
            f"Set query in your structured response to: {query!r}",
            "For every package you name, record the doc_id of each search result that "
            "supports it in evidence_ids, and pick the relation_label that fits.",
            "Never name a package you cannot cite.",
        ]
    )
    return "\n".join(lines)
