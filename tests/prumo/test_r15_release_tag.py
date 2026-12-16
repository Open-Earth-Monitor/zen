# prumo R15: the release tag matches the version. Copied from prumo; do not edit here.
"""When RELEASE_TAG is set, it must be "v" plus the version in pyproject.toml."""

import os
import pathlib
import tomllib

import pytest

pytestmark = pytest.mark.unit

ROOT = pathlib.Path(__file__).resolve().parents[2]


def test_release_tag_matches_the_package_version():
    tag = os.environ.get("RELEASE_TAG", "")
    if not tag:
        pytest.skip("RELEASE_TAG is not set")
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    version = pyproject["project"]["version"]
    assert tag == f"v{version}", f"release tag {tag!r} does not match version v{version}"
