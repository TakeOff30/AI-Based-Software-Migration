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

class SBOM(BaseModel):
    components: list[SBOMComponent]
    python_version: str | None = None
    
    def as_dict(self) -> dict[str, str]:
        """Return a dict that maps version to component names."""
        return {elem.name: elem.version for elem in self.components}
    
    @classmethod
    def from_cyclonedx_json(cls, file_path) -> "SBOM":
        with open(file_path, "r", encoding='utf-8') as file:
            bom = json.load(file)
        
        bom_components = bom.get("components", [])
        components = []
        
        for component in bom_components:
            licenses = [
                _parse_license_entry(elem)
                for elem in component.get("licenses", [])
            ]
            components.append(SBOMComponent(name=component["name"], version=component["version"], purl=component.get("purl"), licenses=licenses))

        return cls(
            components=components,
            python_version=bom.get("metadata", {}).get("component", {}).get("version"),
        )