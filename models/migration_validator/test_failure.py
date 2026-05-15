import re
from pathlib import Path

from pydantic import BaseModel, Field, model_validator


class TestFailure(BaseModel):
    # None when Django crashes at startup before any individual test is collected
    test_id: str | None = None
    error_type: str
    error_message: str
    traceback: str
    file_path: str | None = None
    line_number: int | None = None
    #: Concrete hint for CodeMigrator: likely cause and remediation (API rename, import, typing).
    suggested_fix: str | None = None
    #: Paths under the target repo the migrator should read next (neighbours, imports, config).
    files_to_inspect: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def extract_location_from_traceback(self) -> "TestFailure":
        """
        Parse the source file path and line number from the traceback.
        Extracts the last non-test-file frame, which is the application
        code that actually raised the exception.
        """
        # Match lines like: '  File "src/client.py", line 42, in some_func'
        pattern = r'File "([^"]+)", line (\d+)'
        matches = re.findall(pattern, self.traceback)
        for path_str, line_str in reversed(matches):
            name = Path(path_str).name
            # Skip test files — we want the source file that raised
            if not (name.startswith("test_") or name.endswith("_test.py")):
                self.file_path = path_str
                self.line_number = int(line_str)
                break
        return self