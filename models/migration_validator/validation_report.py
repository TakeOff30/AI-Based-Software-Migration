from typing import Any, Literal

from pydantic import BaseModel, model_validator
from .test_failure import TestFailure


class ValidationReport(BaseModel):
    all_passed: bool
    failures: list[TestFailure]
    total_tests: int
    passed_tests: int
    failed_tests: int
    next_action: Literal["success", "retry", "abort"]
    iteration: int
    retry_reason: str | None = None
    abort_reason: str | None = None
    raw_output: str
    #: Prioritized playbook for CodeMigrator: themes, files to open first, link to sbom/migration spec.
    migrator_directives: str | None = None

    @model_validator(mode="before")
    @classmethod
    def _fill_missing_reason_fields(cls, data: Any) -> Any:
        """LLM structured output sometimes omits required *reason strings; repair before validation."""
        if not isinstance(data, dict):
            return data
        out = dict(data)
        na = out.get("next_action")
        rr = out.get("retry_reason")
        ar = out.get("abort_reason")
        rr_missing = rr is None or (isinstance(rr, str) and not rr.strip())
        ar_missing = ar is None or (isinstance(ar, str) and not ar.strip())
        failures = out.get("failures") if isinstance(out.get("failures"), list) else []

        if na == "retry" and rr_missing:
            if failures and isinstance(failures[0], dict):
                f0 = failures[0]
                et = f0.get("error_type") or "Failure"
                em = str(f0.get("error_message") or "").strip()
                excerpt = em[:800] + ("…" if len(em) > 800 else "")
                out["retry_reason"] = f"{et}: {excerpt}".strip() if excerpt else str(et)
            else:
                out["retry_reason"] = (
                    "Tests failed; migrate or iterate per failures and raw_output."
                )

        if na == "abort" and ar_missing:
            out["abort_reason"] = (
                out.get("retry_reason")
                if isinstance(out.get("retry_reason"), str) and str(out["retry_reason"]).strip()
                else "Validation aborted; see failures and harness output."
            )

        return out

    @model_validator(mode="after")
    def validate_consistency(self) -> "ValidationReport":
        if self.all_passed and self.next_action != "success":
            raise ValueError("all_passed=True requires next_action='success'")
        if not self.all_passed and self.next_action == "success":
            raise ValueError("next_action='success' requires all_passed=True")
        if self.next_action == "retry" and self.retry_reason is None:
            raise ValueError("retry_reason is required when next_action='retry'")
        if self.next_action == "abort" and self.abort_reason is None:
            raise ValueError("abort_reason is required when next_action='abort'")
        return self
