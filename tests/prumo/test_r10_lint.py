# prumo R10: the code passes ruff. Copied from prumo; do not edit here.
"""The package passes `ruff check` and `ruff format --check` with its own settings."""

import importlib
import pathlib
import subprocess
import sys

import pytest

pytestmark = pytest.mark.unit

ROOT = pathlib.Path(__file__).resolve().parents[2]


def _ruff(*arguments):
    return subprocess.run(
        [sys.executable, "-m", "ruff", *arguments],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.fixture(scope="module", autouse=True)
def _require_ruff():
    problem = None
    try:
        importlib.import_module("ruff")
    except ImportError as error:
        problem = f"ruff is required and cannot be imported: {error}"
    if problem:
        pytest.fail(problem, pytrace=False)


def test_ruff_check_is_clean():
    result = _ruff("check", ".")
    assert result.returncode == 0, result.stdout + result.stderr


def test_ruff_format_is_clean():
    result = _ruff("format", "--check", ".")
    assert result.returncode == 0, result.stdout + result.stderr
