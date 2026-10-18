from candidate_retrieval.ecosystems.base import (
    Ecosystem,
    ImportRootReader,
    JarClassLister,
    PackageRef,
    package_roots,
)
from candidate_retrieval.ecosystems.maven import MavenEcosystem
from candidate_retrieval.ecosystems.pypi import PyPIEcosystem

_ECOSYSTEMS: dict[str, type[Ecosystem]] = {
    PyPIEcosystem.name: PyPIEcosystem,
    MavenEcosystem.name: MavenEcosystem,
}

ECOSYSTEM_NAMES = tuple(_ECOSYSTEMS)


def for_name(
    name: str,
    *,
    class_lister: JarClassLister | None = None,
    import_map: dict[str, str] | None = None,
    import_root_reader: ImportRootReader | None = None,
) -> Ecosystem:
    """Build the ecosystem registered under `name` (case-insensitive)."""
    try:
        ecosystem_cls = _ECOSYSTEMS[name.strip().lower()]
    except KeyError:
        raise ValueError(
            f"Unknown ecosystem {name!r}; supported: {', '.join(ECOSYSTEM_NAMES)}"
        ) from None

    if ecosystem_cls is MavenEcosystem:
        return MavenEcosystem(class_lister=class_lister)
    return PyPIEcosystem(import_map=import_map, import_root_reader=import_root_reader)


__all__ = [
    "ECOSYSTEM_NAMES",
    "Ecosystem",
    "ImportRootReader",
    "JarClassLister",
    "MavenEcosystem",
    "PackageRef",
    "PyPIEcosystem",
    "for_name",
    "package_roots",
]
