from pydantic import BaseModel, Field
from .version_change import VersionChange
from .sbom import SBOM

#: Pseudo-package under which an interpreter upgrade travels in the diff: the
#: benchmark adapter writes `python: 3.6 -> 3.12` when a task breaks on the stdlib.
INTERPRETER_PACKAGE = "python"


class SBOMDiff(BaseModel):
    upgraded: dict[str, VersionChange] = Field(default_factory=dict)
    added: dict[str, str] = Field(default_factory=dict)
    removed: dict[str, str] = Field(default_factory=dict)
    #: Present before only as a transitive dependency, a direct dependency now: the code must
    #: start using it (tweepy calls oauthlib itself once requests-oauthlib is gone).
    promoted: dict[str, str] = Field(default_factory=dict)
    
    @property
    def breaking_candidates(self) -> list[str]:
        """Package names likely to cause breakage (major version bump)."""
        return [lib for lib, change in self.upgraded.items() if change.is_major_bump]
    
    @property
    def all_changed_packages(self) -> set[str]:
        """All package names that changed in any way."""
        return set(self.upgraded) | set(self.added) | set(self.removed) | set(self.promoted)
    
    @classmethod
    def compute(cls, source_sbom: SBOM, target_sbom: SBOM):
        """Compute the diff between two SBOMs."""
        source_dict = source_sbom.as_dict()
        target_dict = target_sbom.as_dict()
        upgraded = {}
        added = {lib: target_dict[lib] for lib in target_dict if lib not in source_dict}
        removed = {lib: source_dict[lib] for lib in source_dict if lib not in target_dict}
        
        for lib in source_dict.keys():
            if lib in target_dict and target_dict[lib] != source_dict[lib]:
                upgraded[lib] = VersionChange(from_version=source_dict[lib], to_version=target_dict[lib])
        
        source_direct, target_direct = source_sbom.direct_names(), target_sbom.direct_names()
        promoted = {}
        if source_direct is not None and target_direct is not None:
            promoted = {
                lib: target_dict[lib]
                for lib in target_direct
                if lib in source_dict and lib not in source_direct
            }

        return cls(
            upgraded=upgraded,
            added=added,
            removed=removed,
            promoted=promoted,
        )