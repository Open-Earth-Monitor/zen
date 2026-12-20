# prumo R07 R08: the file list shared by the checks. Copied from prumo; do not edit here.
"""The list of repository files that the prumo checks read.

The list is what git knows: tracked files and files not ignored. Cache, environment, build
and metadata folders are skipped. The package root must be the top of a git work tree. When it
is not, or when git fails, the list raises an error that says so.
"""

import os
import pathlib
import subprocess

ROOT = pathlib.Path(__file__).resolve().parents[2]
SKIPPED_FOLDERS = {
    ".git",
    "__pycache__",
    ".pytest_cache",
    ".ruff_cache",
    ".mypy_cache",
    ".tox",
    ".venv",
    "venv",
    "env",
    "node_modules",
    "build",
    "dist",
}


def _git(*args):
    """The output of a git command run in ROOT, as bytes; None when git fails."""
    try:
        done = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, check=False, timeout=8)
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout if done.returncode == 0 else None


def _git_names(rule):
    """Names from git ls-files; raises when ROOT is not the top of a git work tree."""
    message = f"{rule}: not a git work tree: {ROOT}"
    top = _git("rev-parse", "--show-toplevel")
    if top is None:
        raise RuntimeError(message)
    try:
        is_top = pathlib.Path(os.fsdecode(top.strip())).resolve() == ROOT
    except (OSError, ValueError):
        is_top = False
    listing = _git("ls-files", "--cached", "--others", "--exclude-standard", "-z")
    if not is_top or listing is None:
        raise RuntimeError(message)
    return [os.fsdecode(name) for name in listing.split(b"\0") if name]


def _skipped(path):
    parts = path.relative_to(ROOT).parts
    return bool(SKIPPED_FOLDERS & set(parts)) or any(p.endswith(".egg-info") for p in parts)


def repo_files(rule):
    """The paths of the repository files. The rule id is required; the error names it."""
    paths = (ROOT / name for name in _git_names(rule))
    return [path for path in paths if path.is_file() and not _skipped(path)]


def text_lines(rule):
    """Yield (where, line) for each line of each text file; where is "path:number"."""
    for path in repo_files(rule):
        try:
            data = path.read_bytes()
        except OSError:
            continue
        if b"\0" in data:
            continue
        for number, line in enumerate(data.decode("utf-8", errors="replace").splitlines(), 1):
            yield f"{path.relative_to(ROOT).as_posix()}:{number}", line
