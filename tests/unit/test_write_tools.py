import pytest
from pathlib import Path
from tools.write_tools import write_file, copy_file, ensure_directory


@pytest.fixture
def dirs(tmp_path: Path):
    source = tmp_path / "source"
    target = tmp_path / "target"
    source.mkdir()
    target.mkdir()
    return source, target


class TestWriteFile:
    def test_writes_content_to_target(self, dirs):
        source, target = dirs
        dest = target / "src" / "client.py"
        result = write_file(str(dest), "print('hello')", str(source))
        assert result["status"] == "success"
        assert dest.read_text() == "print('hello')"
        assert result["bytes_written"] == len("print('hello')".encode("utf-8"))

    def test_creates_parent_directories(self, dirs):
        source, target = dirs
        dest = target / "deep" / "nested" / "file.py"
        result = write_file(str(dest), "x = 1", str(source))
        assert result["status"] == "success"
        assert dest.exists()

    def test_refuses_to_write_inside_source_repo(self, dirs):
        source, target = dirs
        dest = source / "client.py"
        result = write_file(str(dest), "x = 1", str(source))
        assert result["status"] == "error"
        assert not dest.exists()

    def test_refuses_to_write_test_underscore_prefix(self, dirs):
        source, target = dirs
        dest = target / "test_client.py"
        result = write_file(str(dest), "x = 1", str(source))
        assert result["status"] == "error"
        assert not dest.exists()

    def test_refuses_to_write_underscore_test_suffix(self, dirs):
        source, target = dirs
        dest = target / "client_test.py"
        result = write_file(str(dest), "x = 1", str(source))
        assert result["status"] == "error"
        assert not dest.exists()

    def test_path_traversal_cannot_bypass_source_guard(self, dirs):
        source, target = dirs
        traversal = str(target / ".." / "source" / "client.py")
        result = write_file(traversal, "x = 1", str(source))
        assert result["status"] == "error"

    def test_overwrites_existing_file(self, dirs):
        source, target = dirs
        dest = target / "file.py"
        dest.write_text("old content")
        write_file(str(dest), "new content", str(source))
        assert dest.read_text() == "new content"


class TestCopyFile:
    def test_copies_file_to_target(self, dirs):
        source, target = dirs
        src_file = source / "utils.py"
        src_file.write_text("def helper(): pass")
        dst_file = target / "utils.py"
        result = copy_file(str(src_file), str(dst_file), str(source))
        assert result["status"] == "success"
        assert dst_file.read_text() == "def helper(): pass"

    def test_creates_parent_directories(self, dirs):
        source, target = dirs
        src_file = source / "utils.py"
        src_file.write_text("x = 1")
        dst_file = target / "deep" / "utils.py"
        result = copy_file(str(src_file), str(dst_file), str(source))
        assert result["status"] == "success"
        assert dst_file.exists()

    def test_refuses_destination_inside_source_repo(self, dirs):
        source, target = dirs
        src_file = source / "utils.py"
        src_file.write_text("x = 1")
        result = copy_file(str(src_file), str(source / "copy.py"), str(source))
        assert result["status"] == "error"

    def test_refuses_test_file_destination(self, dirs):
        source, target = dirs
        src_file = source / "utils.py"
        src_file.write_text("x = 1")
        result = copy_file(str(src_file), str(target / "test_utils.py"), str(source))
        assert result["status"] == "error"

    def test_missing_source_returns_error(self, dirs):
        source, target = dirs
        result = copy_file(str(source / "ghost.py"), str(target / "ghost.py"), str(source))
        assert result["status"] == "error"

    def test_bytes_copied_matches_file_size(self, dirs):
        source, target = dirs
        content = "x = 1\n" * 100
        src_file = source / "big.py"
        src_file.write_text(content)
        dst_file = target / "big.py"
        result = copy_file(str(src_file), str(dst_file), str(source))
        assert result["status"] == "success"
        assert result["bytes_copied"] == dst_file.stat().st_size


class TestEnsureDirectory:
    def test_creates_new_directory(self, tmp_path: Path):
        new_dir = tmp_path / "new" / "nested"
        result = ensure_directory(str(new_dir))
        assert result["status"] == "success"
        assert new_dir.exists()
        assert result["created"] is True

    def test_does_not_fail_on_existing_directory(self, tmp_path: Path):
        existing = tmp_path / "exists"
        existing.mkdir()
        result = ensure_directory(str(existing))
        assert result["status"] == "success"
        assert result["created"] is False

    def test_returns_resolved_path(self, tmp_path: Path):
        new_dir = tmp_path / "dir"
        result = ensure_directory(str(new_dir))
        assert result["directory"] == str(new_dir.resolve())
