from pydantic import BaseModel
from .input_layer import MigrationSpec
from .code_retriever import OccurrenceManifest
from .code_migrator import MigrationPlan
from .migration_executor import ExecutionReport
from .migration_validator import ValidationReport

class PipelineState(BaseModel):
    migration_spec: MigrationSpec

    initial_test_output: str | None = None

    #: Pre-migration ``run_tests`` payload (same shape as validator ``test_run``).
    baseline_test_report: dict | None = None

    # Raw worker output passed to the matching structured-output formatter node.
    #: Only set by the LLM code retriever (``CODE_RETRIEVER=llm``).
    retriever_findings: dict | None = None
    migrator_findings: dict | None = None
    executor_findings: dict | None = None

    occurrence_manifest: OccurrenceManifest | None = None

    migration_plan: MigrationPlan | None = None

    execution_report: ExecutionReport | None = None

    validation_report: ValidationReport | None = None

    #: Count of validation reports emitted this run (incremented once per validator node).
    validation_iteration: int = 0

    retry_count: int = 0