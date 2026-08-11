def codeql_members_from_rows(codeql_rows: list[dict[str, str]] | None) -> list[str]:
    if not codeql_rows:
        return []

    members: list[str] = []
    seen: set[str] = set()
    for row in codeql_rows:
        member = row.get("memberName") or row.get("col1")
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
) -> str:
    """Template for orchestrator `task(subagent_type=\"library_search\", ...)` descriptions."""
    lines = [
        f"Find substitute Python dependencies for {source_library} {source_version}.",
        f"Primary search angle: {query}",
        "",
        "Identify:",
        "- Alternative PyPI packages that replace the source library",
        f"- Safer or supported versions of {source_library} (upgrades, security fixes)",
        "- Named targets in migration guides, comparison posts, or CVE advisories",
        "",
    ]

    if capabilities:
        lines.append("Capabilities the project needs from a substitute:")
        for capability in capabilities[:5]:
            lines.append(f"  - {capability}")
        lines.append("")

    if codeql_members:
        members = ", ".join(codeql_members[:10])
        lines.append(f"API members used in the target codebase: {members}")
        lines.append(
            "Prefer alternatives that cover similar APIs when mentioned in search results."
        )
        lines.append("")

    lines.extend(
        [
            "Use web_search one or two times with focused queries derived from the "
            "primary search angle and the source library context above.",
            f"Set query in your structured response to: {query!r}",
            "Return distinct PyPI package names and supporting evidence URLs.",
        ]
    )
    return "\n".join(lines)
