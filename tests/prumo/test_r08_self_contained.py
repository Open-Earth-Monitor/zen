# prumo R08: a package names no agent file or fork workflow. Copied from prumo; do not edit here.
"""No file names the agent files or the fork workflows, so the package stands alone."""

import tomllib

import pytest

from tests.prumo.files import ROOT, repo_files

pytestmark = pytest.mark.unit

# The names are built from parts, so this file does not hold them.
FORBIDDEN = [
    "AGENTS" + ".md",
    "CLAUDE" + ".md",
    "llms" + ".txt",
    "sync-fork" + ".yml",
    "upstream-pr" + ".yml",
    "mirror" + ".yml",
]
# Files that the public copy leaves out and that name the files above: the fork flow files
# and everything under .prumo/ (see R18).
FLOW_FILES = {".github/dependabot.yml"}


def excepted_reason():
    """A repo that names the agent files on purpose excepts R08 with a reason; the skip shows it."""
    path = ROOT / ".prumo" / "prumo.toml"
    if not path.is_file():
        return ""
    try:
        table = tomllib.loads(path.read_text(encoding="utf-8")).get("exceptions", {})
    except (UnicodeDecodeError, tomllib.TOMLDecodeError, OSError):
        return ""
    reason = table.get("R08") if isinstance(table, dict) else None
    return reason.strip() if isinstance(reason, str) else ""


def test_no_file_names_the_agent_files_or_the_fork_workflows():
    reason = excepted_reason()
    if reason:
        pytest.skip(f"R08 excepted: {reason}")
    me = ROOT / "tests" / "prumo" / "test_r08_self_contained.py"
    found = []
    for path in repo_files("R08"):
        if path.resolve() == me.resolve() or path.name in FORBIDDEN:
            continue
        rel = path.relative_to(ROOT).as_posix()
        if rel in FLOW_FILES or rel.startswith(".prumo/"):
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        for name in FORBIDDEN:
            if name in text:
                found.append(f"{rel}: {name}")
    assert found == []
