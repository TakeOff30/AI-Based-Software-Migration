from pydantic import BaseModel, Field
from .version_change import VersionChange
from .sbom import SBOM

class SBOMDiff(BaseModel):
    upgraded: dict[str, VersionChange] = Field(default_factory=dict)
    added: dict[str, str] = Field(default_factory=dict)
    removed: dict[str, str] = Field(default_factory=dict)
    
    @property
    def breaking_candidates(self) -> list[str]:
        """Package names likely to cause breakage (major version bump)."""
        return [lib for lib, change in self.upgraded.items() if change.is_major_dump]
    
    @property
    def all_changed_packages(self) -> list[str]:
        """All package names that changed in any way."""
        return set(self.upgraded) | set(self.added) | set(self.removed)
    
    @classmethod
    def compute(cls, source_sbom: SBOM, target_sbom: SBOM):
        """Compute the diff between two SBOMs."""
        source_dict = source_sbom.as_dict()
        target_dict = target_sbom.as_dict()
        upgraded = {}
        added = {lib: target_dict[lib] for lib in target_dict if lib not in source_dict}
        removed = {lib: source_dict[lib] for lib in source_dict if lib not in target_dict}
        
        for version in source_dict.keys():
            if version in target_dict:
                upgraded[version] = VersionChange(source_dict[version], target_dict[version])
        
        return cls(
            upgraded=upgraded,
            added=added,
            removed=removed
        )