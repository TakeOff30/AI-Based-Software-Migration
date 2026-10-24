"""One subject = one repository + one migration, declared in a TOML file.

Everything that differs between repositories lives here, so the harness never
needs a code change when a subject is swapped. The difficulty tier is *not*
declared: it is measured from the code (`SubjectMeasurement`) and assigned from
thresholds frozen in the study configuration, so it cannot bend to expectations.
"""

from __future__ import annotations

import hashlib
import json
import tomllib
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Literal

from pydantic import BaseModel, Field, model_validator

from candidate_retrieval import ecosystems
from models import SBOM, SBOMDiff

Ecosystem = Literal["pypi", "maven"]
MigrationKind = Literal["version_minimal", "version_maximal", "substitution"]
Tier = Literal["easy", "medium", "hard"]


def ecosystem_object(name: str) -> ecosystems.Ecosystem:
    return ecosystems.MavenEcosystem() if name == "maven" else ecosystems.PyPIEcosystem()


class MigrationSection(BaseModel):
    migration_type: Literal["version", "substitution"]
    migration_kind: MigrationKind
    outgoing: list[str] = Field(min_length=1)
    sbom_source: Path
    sbom_target: Path
    source_libraries: list[str] = Field(default_factory=list)
    target_libraries: list[str] = Field(default_factory=list)
    target_cve: str | None = None
    scope: list[str] = Field(default_factory=list)
    test_edit_policy: Literal["forbid", "harness_only"] = "forbid"
    protected_test_paths: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def substitution_names_both_libraries(self) -> "MigrationSection":
        if self.migration_type == "substitution" and not (self.source_libraries and self.target_libraries):
            raise ValueError("substitution needs source_libraries and target_libraries")
        return self

    @model_validator(mode="after")
    def paths_stay_inside_the_repository(self) -> "MigrationSection":
        for field_name in ("scope", "protected_test_paths"):
            for entry in getattr(self, field_name):
                _require_relative(entry, f"migration.{field_name}")
        return self

    def in_scope(self, path: str) -> bool:
        parts = PurePosixPath(path).parts
        return not self.scope or any(parts[: len(PurePosixPath(d).parts)] == PurePosixPath(d).parts for d in self.scope)


class ContextSection(BaseModel):
    """Covariates for the write-up. Never read by the pipeline."""

    stars: int | None = None
    archived: bool | None = None
    license: str | None = None
    real_migration_commit: str | None = None
    real_migration_date: str | None = None
    notes: str = ""


class BuildSection(BaseModel):
    dockerfile: Path | None = None
    workdir: str = "/app"
    test_command: str = ""
    test_timeout_s: int = 900
    reference_tests: int | None = None
    network: Literal["bridge", "host", "none"] = "bridge"
    python_version: str = "3.12"
    setup_patches: list[Path] = Field(default_factory=list)
    oracle_dir: Path | None = None
    test_root: str = ""
    sbom_command: str = ""

    @model_validator(mode="after")
    def command_or_image(self) -> "BuildSection":
        if not self.test_command and self.dockerfile is None:
            raise ValueError("build.test_command is required when there is no dockerfile")
        if self.test_root:
            _require_relative(self.test_root, "build.test_root")
        return self


class Subject(BaseModel):
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]*$")
    repo_url: str
    base_commit: str
    ecosystem: Ecosystem
    migration: MigrationSection
    context: ContextSection = Field(default_factory=ContextSection)
    build: BuildSection

    @classmethod
    def load(cls, path: Path | str) -> "Subject":
        path = Path(path)
        with path.open("rb") as handle:
            data = tomllib.load(handle)
        subject = cls.model_validate(data)
        return subject._with_paths_relative_to(path.parent)

    def _with_paths_relative_to(self, base: Path) -> "Subject":
        def resolve(p: Path | None) -> Path | None:
            return None if p is None else (p if p.is_absolute() else (base / p).resolve())

        migration = self.migration.model_copy(
            update={
                "sbom_source": resolve(self.migration.sbom_source),
                "sbom_target": resolve(self.migration.sbom_target),
            }
        )
        build = self.build.model_copy(
            update={
                "dockerfile": resolve(self.build.dockerfile),
                "setup_patches": [resolve(p) for p in self.build.setup_patches],
                "oracle_dir": resolve(self.build.oracle_dir),
            }
        )
        return self.model_copy(update={"migration": migration, "build": build})

    def referenced_files(self, subject_path: Path) -> list[Path]:
        """Every input file of the subject's runs: the TOML, Dockerfile, patches, oracle.

        The SBOMs are left out: they are derived from these files and `sbom_command`.
        """
        files = [subject_path, *self.build.setup_patches]
        if self.build.dockerfile is not None:
            files.append(self.build.dockerfile)
        if self.build.oracle_dir is not None:
            files += sorted(p for p in self.build.oracle_dir.rglob("*") if p.is_file() and "__pycache__" not in p.parts)
        return [Path(p).resolve() for p in files]

    def untouched_key(self) -> str:
        """Identity of the untouched tree: the repository at the base commit."""
        return _digest({"repo_url": self.repo_url, "base_commit": self.base_commit})

    def source_key(self) -> str:
        """Identity of the source tree: the untouched tree plus the setup patches, by content."""
        return _digest({"untouched": self.untouched_key(), "patches": [_file_digest(p) for p in self.build.setup_patches]})

    def measurement_key(self) -> str:
        """Inputs of R_pre and the size measurement; a change means they are recomputed."""
        return _digest({
            "source": self.source_key(), "ecosystem": self.ecosystem,
            "outgoing": self.migration.outgoing, "scope": self.migration.scope,
            "query": ecosystem_object(self.ecosystem).codeql_query(self.migration.outgoing),
        })

    def reference_key(self) -> str:
        """Inputs of the reference test run on the untouched environment."""
        dockerfile = _file_digest(self.build.dockerfile) if self.build.dockerfile else None
        return _digest({
            "untouched": self.untouched_key(), "dockerfile": dockerfile, "test_root": self.build.test_root,
            "source_libraries": self.migration.outgoing,
        })

    @property
    def checkout_name(self) -> str:
        """`<owner>__<repo>`, the directory name Dockerfiles COPY from the build context."""
        parts = [p for p in self.repo_url.rstrip("/").removesuffix(".git").split("/") if p]
        return "__".join(parts[-2:]) if len(parts) >= 2 else parts[-1]

    def sbom_diff(self) -> SBOMDiff:
        return SBOMDiff.compute(
            SBOM.from_cyclonedx_json(self.migration.sbom_source),
            SBOM.from_cyclonedx_json(self.migration.sbom_target),
        )


def _require_relative(entry: str, name: str) -> None:
    path = PurePosixPath(entry)
    if path.is_absolute() or ".." in path.parts or not path.parts:
        raise ValueError(f"{name} entry {entry!r} must be a relative path inside the repository")


def _file_digest(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _digest(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode("utf-8")).hexdigest()


class TierThresholds(BaseModel):
    """Upper bounds of the easy and medium tiers, as absolute counts.

    File bounds are 5× and 50× the TimeMachine-bench median (14 files). Call-site
    bounds are 40 and 200; the easy bound was raised from 20 to 40 so a small
    library with one auth dependency (tweepy) stays in the easy tier.
    """

    files_easy_max: int = 70
    files_medium_max: int = 700
    r_easy_max: int = 40
    r_medium_max: int = 200


class SubjectMeasurement(BaseModel):
    """What the preparation step measures on the untouched repository."""

    subject_id: str
    files_total: int
    r_size: int
    files_in_r: int
    api_breadth: int
    r_direct: int | None = None
    inputs_sha256: str | None = None
    measured_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

    def write(self, path: Path) -> None:
        path.write_text(self.model_dump_json(indent=2), encoding="utf-8")

    @classmethod
    def read(cls, path: Path) -> "SubjectMeasurement":
        return cls.model_validate_json(path.read_text(encoding="utf-8"))


_TIER_ORDER: dict[str, int] = {"easy": 0, "medium": 1, "hard": 2}


def _tier_of(value: int, easy_max: int, medium_max: int) -> Tier:
    if value <= easy_max:
        return "easy"
    if value <= medium_max:
        return "medium"
    return "hard"


def assign_tier(measurement: SubjectMeasurement, thresholds: TierThresholds) -> Tier:
    """The higher of the two tiers wins when files and call sites disagree."""
    by_files = _tier_of(measurement.files_total, thresholds.files_easy_max, thresholds.files_medium_max)
    by_sites = _tier_of(measurement.r_size, thresholds.r_easy_max, thresholds.r_medium_max)
    return max(by_files, by_sites, key=_TIER_ORDER.__getitem__)
