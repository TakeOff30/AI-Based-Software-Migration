from evaluation.compare_retrievers import build_comparison, common_task_results, render_table


def _row(repo: str, passed: bool, seconds: float = 10.0) -> dict:
    return {
        "repo_name": repo,
        "docker_recheck_passed": passed,
        "duration_seconds": seconds,
        "pipeline_iterations": 1,
        "occurrences": [],
        "gold_patch": "",
    }


def test_runs_are_compared_only_on_tasks_every_run_completed():
    runs = {
        "codeql": [_row("a", True), _row("b", False), _row("c", True)],
        "llm": [_row("a", False), _row("b", True)],
    }
    common = common_task_results(runs)

    assert {r["repo_name"] for r in common["codeql"]} == {"a", "b"}
    assert {r["repo_name"] for r in common["llm"]} == {"a", "b"}


def test_comparison_summarises_each_run_and_renders_one_column_per_label():
    runs = {
        "codeql": [_row("a", True, 30.0), _row("b", True, 10.0)],
        "llm": [_row("a", False, 60.0), _row("b", True, 20.0)],
    }
    comparison = build_comparison(runs)

    assert comparison["codeql"]["passed"] == 2
    assert comparison["llm"]["passed"] == 1
    assert comparison["llm"]["mean_duration_seconds"] == 40.0

    table = render_table(comparison)
    header = table.splitlines()[0]
    assert "codeql" in header and "llm" in header
    assert "pass@1" in table
    # The reviewer's own signal and its cost are the rows the comparison is about.
    assert "removed precision" in table and "removed recall" in table
    assert "mean llm calls" in table and "removed rows" in table


def test_per_task_table_lists_every_shared_task_with_one_cell_group_per_run():
    from evaluation.compare_retrievers import render_per_task_table

    runs = {
        "codeql": [_row("org/a", True, 30.0), _row("org/b", False, 10.0)],
        "llm": [_row("org/a", False, 60.0), _row("org/b", True, 20.0)],
    }
    table = render_per_task_table(runs)
    lines = table.splitlines()

    assert "org/a" in lines[2] and "org/b" in lines[3]
    # pass/fail, seconds and occurrence count per run, in header order
    assert lines[2].count("pass") == 1 and lines[2].count("FAIL") == 1
    assert "30" in lines[2] and "60" in lines[2]
