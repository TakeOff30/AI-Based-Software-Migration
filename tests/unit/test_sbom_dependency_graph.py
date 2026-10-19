"""A library the project starts using directly is part of the migration, even at the same version.

tweepy reached oauthlib only through requests-oauthlib; after the migration it must call
oauthlib itself. Both SBOMs list oauthlib 3.3.1, so a diff by name and version saw no change.
"""

import json

from models import SBOM, SBOMDiff


def _bom(path, components, depends):
    path.write_text(json.dumps({
        "bomFormat": "CycloneDX",
        "specVersion": "1.5",
        "metadata": {"component": {"type": "application", "name": "tweepy", "version": "4.17.0", "bom-ref": "app"}},
        "components": [
            {"type": "library", "name": n, "version": v, "purl": f"pkg:pypi/{n}@{v}", "bom-ref": f"pkg:pypi/{n}@{v}"}
            for n, v in components
        ],
        "dependencies": [{"ref": ref, "dependsOn": on} for ref, on in depends.items()],
    }), encoding="utf-8")
    return SBOM.from_cyclonedx_json(path)


def _pair(tmp_path):
    source = _bom(tmp_path / "s.json", [("requests", "2.34.2"), ("requests-oauthlib", "2.0.0"), ("oauthlib", "3.3.1")], {
        "app": ["pkg:pypi/requests@2.34.2", "pkg:pypi/requests-oauthlib@2.0.0"],
        "pkg:pypi/requests-oauthlib@2.0.0": ["pkg:pypi/requests@2.34.2", "pkg:pypi/oauthlib@3.3.1"],
    })
    target = _bom(tmp_path / "t.json", [("httpx", "0.28.1"), ("oauthlib", "3.3.1")], {
        "app": ["pkg:pypi/httpx@0.28.1", "pkg:pypi/oauthlib@3.3.1"],
    })
    return source, target


def test_a_transitive_library_that_becomes_direct_is_promoted(tmp_path):
    diff = SBOMDiff.compute(*_pair(tmp_path))

    assert diff.promoted == {"oauthlib": "3.3.1"}
    assert diff.added == {"httpx": "0.28.1"}
    assert "oauthlib" in diff.all_changed_packages


def test_without_a_dependency_graph_nothing_is_promoted(tmp_path):
    source = SBOM.model_validate({"components": [{"name": "oauthlib", "version": "3.3.1"}]})
    target = SBOM.model_validate({"components": [{"name": "oauthlib", "version": "3.3.1"}]})

    assert SBOMDiff.compute(source, target).promoted == {}
