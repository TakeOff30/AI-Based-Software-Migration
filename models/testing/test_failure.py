import re
from pathlib import Path

from pydantic import BaseModel, Field, model_validator


class TestFailure(BaseModel):
    test_id: str | None = None
    error_type: str
    error_message: str
    traceback: str
    file_path: str | None = None
    line_number: int | None = None
    suggested_fix: str | None = None
    files_to_inspect: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def extract_location_from_traceback(self) -> "TestFailure":
        pattern = r'File "([^"]+)", line (\d+)'
        matches = re.findall(pattern, self.traceback)
        for path_str, line_str in reversed(matches):
            name = Path(path_str).name
            # The interpreter's and installed packages' frames are never where the fix goes.
            if "/site-packages/" in path_str or "/lib/python" in path_str:
                continue
            if not (name.startswith("test_") or name.endswith("_test.py")):
                self.file_path = path_str
                self.line_number = int(line_str)
                break
        return self
