"""Runs candidate_retrieval.main with Maven Central swapped for Google's mirror of it.

repo1.maven.org blocked this IP on 2026-10-17 (404, retry-after 86361); the mirror serves the same artifacts.
"""
import runpy
import sys

MIRROR = "https://maven-central.storage-download.googleapis.com/maven2"

import candidate_retrieval.services.api_surface as api_surface
import candidate_retrieval.services.registry as registry

api_surface.MAVEN_CENTRAL = MIRROR
registry.MAVEN_CENTRAL = MIRROR
sys.argv = ["candidate_retrieval.main", *sys.argv[1:]]
runpy.run_module("candidate_retrieval.main", run_name="__main__", alter_sys=True)
