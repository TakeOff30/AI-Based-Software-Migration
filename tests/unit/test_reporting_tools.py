import pytest
from pathlib import Path
from tools.reporting import save_report, append_report_section


class TestSaveReport:
    def test_writes_content_to_file(self, tmp_path: Path):
        report = tmp_path / "MIGRATION_REPORT.md"
        result = save_report(str(report), "# Report\n\nAll done.")
        assert result["status"] == "success"
        assert report.read_text(encoding="utf-8") == "# Report\n\nAll done."

    def test_creates_parent_directories(self, tmp_path: Path):
        report = tmp_path / "deep" / "nested" / "MIGRATION_REPORT.md"
        result = save_report(str(report), "content")
        assert result["status"] == "success"
        assert report.exists()

    def test_overwrites_existing_content(self, tmp_path: Path):
        report = tmp_path / "MIGRATION_REPORT.md"
        report.write_text("old content")
        save_report(str(report), "new content")
        assert report.read_text(encoding="utf-8") == "new content"

    def test_returns_correct_bytes_written(self, tmp_path: Path):
        content = "hello"
        report = tmp_path / "MIGRATION_REPORT.md"
        result = save_report(str(report), content)
        assert result["bytes_written"] == len(content.encode("utf-8"))

    def test_returns_report_path(self, tmp_path: Path):
        report = tmp_path / "MIGRATION_REPORT.md"
        result = save_report(str(report), "x")
        assert result["report_path"] == str(report)


class TestAppendReportSection:
    def test_creates_file_if_not_exists(self, tmp_path: Path):
        report = tmp_path / "MIGRATION_REPORT.md"
        result = append_report_section(str(report), "Results", "All good.")
        assert result["status"] == "success"
        assert report.exists()

    def test_appends_heading_and_content(self, tmp_path: Path):
        report = tmp_path / "MIGRATION_REPORT.md"
        append_report_section(str(report), "Results", "All good.")
        text = report.read_text(encoding="utf-8")
        assert "## Results" in text
        assert "All good." in text

    def test_multiple_appends_preserve_order(self, tmp_path: Path):
        report = tmp_path / "MIGRATION_REPORT.md"
        append_report_section(str(report), "First", "content A")
        append_report_section(str(report), "Second", "content B")
        text = report.read_text(encoding="utf-8")
        assert text.index("First") < text.index("Second")

    def test_default_heading_level_is_2(self, tmp_path: Path):
        report = tmp_path / "MIGRATION_REPORT.md"
        result = append_report_section(str(report), "Section", "body")
        assert result["section"] == "## Section"

    def test_custom_heading_level(self, tmp_path: Path):
        report = tmp_path / "MIGRATION_REPORT.md"
        result = append_report_section(str(report), "Sub", "body", level=3)
        assert result["section"] == "### Sub"
        assert "### Sub" in report.read_text(encoding="utf-8")

    def test_invalid_heading_level_returns_error(self, tmp_path: Path):
        report = tmp_path / "MIGRATION_REPORT.md"
        result = append_report_section(str(report), "Bad", "body", level=7)
        assert result["status"] == "error"
        assert not report.exists()

    def test_creates_parent_directories(self, tmp_path: Path):
        report = tmp_path / "sub" / "MIGRATION_REPORT.md"
        result = append_report_section(str(report), "Section", "body")
        assert result["status"] == "success"
        assert report.exists()
