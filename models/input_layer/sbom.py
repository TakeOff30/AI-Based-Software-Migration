from pydantic import BaseModel
from .sbom_component import SBOMComponent
import json


def _parse_license_entry(entry: dict) -> str:
    """
    CycloneDX allows three license entry shapes:
      - {"license": {"id": "MIT"}}          — SPDX id
      - {"license": {"name": "..."}}        — free-form name
      - {"expression": "MIT OR Apache-2.0"} — SPDX expression
    Returns a best-effort string for each.
    """
    if "expression" in entry:
        return entry["expression"]
    lic = entry.get("license", {})
    return lic.get("id") or lic.get("name", "")

def _root_dependencies(bom: dict) -> set[str] | None:
    """`dependsOn` of the project itself (`metadata.component`); None without a dependency graph."""
    root = bom.get("metadata", {}).get("component", {}).get("bom-ref")
    if not root or "dependencies" not in bom:
        return None
    for entry in bom["dependencies"]:
        if entry.get("ref") == root:
            return set(entry.get("dependsOn") or [])
    return set()

class SBOM(BaseModel):
    components: list[SBOMComponent]
    python_version: str | None = None
    
    def direct_names(self) -> set[str] | None:
        """Names of the project's direct dependencies; None when the SBOM has no dependency graph."""
        if any(component.direct is None for component in self.components):
            return None
        return {component.name for component in self.components if component.direct}

    def as_dict(self) -> dict[str, str]:
        """Return a dict that maps version to component names."""
        return {elem.name: elem.version for elem in self.components}
    
    @classmethod
    def from_cyclonedx_json(cls, file_path) -> "SBOM":
        with open(file_path, "r", encoding='utf-8') as file:
            bom = json.load(file)
        
        bom_components = bom.get("components", [])
        direct_refs = _root_dependencies(bom)
        components = []
        
        for component in bom_components:
            licenses = [
                _parse_license_entry(elem)
                for elem in component.get("licenses", [])
            ]
            ref = component.get("bom-ref") or component.get("purl")
            components.append(SBOMComponent(
                name=component["name"],
                version=component["version"],
                purl=component.get("purl"),
                licenses=licenses,
                direct=None if direct_refs is None else ref in direct_refs,
            ))

        return cls(
            components=components,
            python_version=bom.get("metadata", {}).get("component", {}).get("version"),
        )