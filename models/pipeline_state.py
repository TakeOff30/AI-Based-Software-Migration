from pydantic import BaseModel
from .input_layer import MigrationSpec
from .code_retriever import OccurrenceManifest
from .code_migrator import MigrationPlan
from .migration_executor import ExecutionReport
from .migration_validator import ValidationReport

class PipelineState(BaseModel):
    migration_spec: MigrationSpec

    initial_test_output: str | None = None

    occurrence_manifest: OccurrenceManifest | None = None

    migration_plan: MigrationPlan | None = None

    execution_report: ExecutionReport | None = None

    validation_report: ValidationReport | None = None

    retry_count: int = 0