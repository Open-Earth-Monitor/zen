# prumo R16: the package version is MAJOR.MINOR.PATCH. Copied from prumo; do not edit here.
"""The version in pyproject.toml is MAJOR.MINOR.PATCH, with no prefix or pre-release part."""

import pathlib
import re
import tomllib

import pytest

pytestmark = pytest.mark.unit

ROOT = pathlib.Path(__file__).resolve().parents[2]
SEMVER = re.compile(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")


def test_version_is_semantic():
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    version = pyproject.get("project", {}).get("version")
    assert version, "pyproject.toml has no [project] version"
    assert SEMVER.fullmatch(version), f"version {version!r} is not MAJOR.MINOR.PATCH"
