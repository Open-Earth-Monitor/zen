# prumo R01 R02 R03 R06: the architecture facts of the package. Copied from prumo; do not edit here.
"""The facts the architecture checks share: the table file and the imports and names of a package.

The tables of a repo are in tests/architecture.toml. The package is flat: its modules are the
.py files in its folder. The table file is read when a test runs, never at import.
"""

import ast
import fnmatch
import pathlib
import tomllib

ROOT = pathlib.Path(__file__).resolve().parents[2]
TABLE_FILE = "tests/architecture.toml"
KINDS = {
    "package": str,
    "pure": list,
    "owners": dict,
    "imports": dict,
    "restricted": dict,
    "packages": dict,
}


class TableError(AssertionError):
    """The table file is missing, not valid, or lacks a key a rule needs."""


def load_table(rule, *keys):
    """The table of the repo; fails with a clear message when the file or a key is wrong."""
    path = ROOT / TABLE_FILE
    if not path.is_file():
        raise TableError(f"{rule}: {TABLE_FILE} is missing")
    try:
        table = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as error:
        raise TableError(f"{rule}: {TABLE_FILE} cannot be read: {error}") from error
    for key in ("package", *keys):
        if key not in table:
            raise TableError(f"{rule}: {TABLE_FILE} has no '{key}'")
    for key, kind in KINDS.items():
        if key in table and not isinstance(table[key], kind):
            raise TableError(f"{rule}: {TABLE_FILE} has a wrong type for '{key}'")
    _check_sisters(rule, table)
    return table


def _check_sisters(rule, table):
    """Fail when a sister package spec is not a table with a modules list and a users table."""
    for name, spec in table.get("packages", {}).items():
        where = f"packages.{name}"
        if not isinstance(spec, dict):
            raise TableError(f"{rule}: {TABLE_FILE}: '{where}' must be a table")
        for key, kind in (("modules", list), ("users", dict)):
            if key not in spec:
                raise TableError(f"{rule}: {TABLE_FILE} has no '{where}.{key}'")
            if not isinstance(spec[key], kind):
                raise TableError(f"{rule}: {TABLE_FILE} has a wrong type for '{where}.{key}'")


def package_dir(rule, table):
    """The folder of the package."""
    folder = ROOT / table["package"]
    if not folder.is_dir():
        raise TableError(f"{rule}: the package folder {table['package']} is missing")
    return folder


def module_names(folder):
    """The modules of a flat package: the stems of its top-level .py files, sorted."""
    return sorted(path.stem for path in folder.glob("*.py"))


def subpackages(folder):
    """The subfolders that hold a .py file, other than __pycache__."""
    found = []
    for sub in sorted(folder.iterdir()):
        if not sub.is_dir() or sub.name == "__pycache__":
            continue
        if any("__pycache__" not in p.parts for p in sub.rglob("*.py")):
            found.append(sub.name)
    return found


def sisters(table):
    """The declared sister packages: name -> {"modules": [...], "users": {...}}."""
    found = {}
    for name, spec in table.get("packages", {}).items():
        found[name] = {"modules": list(spec["modules"]), "users": dict(spec["users"])}
    return found


def parse(rule, folder, name):
    """The syntax tree of one module."""
    path = folder / f"{name}.py"
    try:
        return ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    except (SyntaxError, UnicodeDecodeError, OSError) as error:
        raise TableError(f"{rule}: {name}.py cannot be parsed: {error}") from error


def is_private(name):
    """A name that starts with an underscore and is not a dunder name."""
    return name.startswith("_") and not (name.startswith("__") and name.endswith("__"))


def internal_targets(node, modules):
    """The internal modules an ImportFrom of level 1 names; None for a higher level."""
    if node.level != 1:
        return None
    if node.module:
        return {node.module.split(".")[0]}
    return {a.name if a.name in modules else "__init__" for a in node.names}


def facts(tree, package, modules):
    """The imports and bindings of one module.

    Keys: externals (dotted names), internals (target modules), bad_internal (texts),
    package_imports (texts), private_imports (texts), names (local name -> dotted external
    name) and aliases (local name -> internal module).
    """
    found = {
        "externals": [],
        "internals": set(),
        "bad_internal": [],
        "package_imports": [],
        "private_imports": [],
        "names": {},
        "aliases": {},
    }
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                found["externals"].append(a.name)
                top = a.name.split(".")[0]
                found["names"][a.asname or top] = a.name if a.asname else top
                if a.name.split(".")[0] == package:
                    found["package_imports"].append(f"import {a.name}")
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                _relative(node, modules, found)
                continue
            for a in node.names:
                dotted = f"{node.module}.{a.name}"
                found["externals"].append(dotted)
                found["names"][a.asname or a.name] = dotted
            if node.module.split(".")[0] == package:
                found["package_imports"].append(f"from {node.module} import ...")
    return found


def _relative(node, modules, found):
    """Record a relative import."""
    targets = internal_targets(node, modules)
    if targets is None:
        found["bad_internal"].append(f"relative import of level {node.level}")
        return
    for target in sorted(targets):
        if target != "__init__" and target not in modules:
            found["bad_internal"].append(f".{target}, which is not a module")
        found["internals"].add(target)
    for a in node.names:
        if node.module:
            if is_private(a.name):
                found["private_imports"].append(f"{node.module}.{a.name}")
        elif a.name in modules:
            found["aliases"][a.asname or a.name] = a.name
        elif is_private(a.name):
            found["private_imports"].append(a.name)


def sister_imports(tree, name, sister_modules):
    """(submodules of the sister package this module imports, problems) of one tree."""
    used = set()
    problems = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                if a.name.split(".")[0] == name:
                    problems.append(f"import {a.name}; use a from import")
        elif isinstance(node, ast.ImportFrom) and not node.level:
            parts = node.module.split(".")
            if parts[0] != name:
                continue
            if len(parts) > 1:
                if parts[1] in sister_modules:
                    used.add(parts[1])
                else:
                    problems.append(f"from {node.module} import ...; {parts[1]} is not listed")
                continue
            for a in node.names:
                if a.name in sister_modules:
                    used.add(a.name)
                else:
                    problems.append(f"from {name} import {a.name}; {a.name} is not listed")
    return used, problems


def resolve(node, names):
    """The dotted use of an attribute chain rooted at a name, or None.

    The root name is replaced by what it is bound to.
    """
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if not isinstance(node, ast.Name):
        return None
    root = names.get(node.id, node.id)
    return ".".join([root, *reversed(parts)])


def uses(tree, names):
    """The set of dotted uses: the longest chain at each place, and each from import."""
    found = set()
    inner = {id(n.value) for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and id(node) not in inner:
            use = resolve(node, names)
            if use is not None:
                found.add(use)
        elif isinstance(node, ast.ImportFrom) and not node.level:
            found.update(f"{node.module}.{a.name}" for a in node.names)
    return found


def attribute_names(tree):
    """The names of all attributes in a tree, on any base."""
    return {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}


def best_key(use, keys):
    """The key of the most parts that matches the first parts of the use, or None."""
    parts = use.split(".")
    best = None
    for key in keys:
        if key.startswith("*."):
            continue
        key_parts = key.split(".")
        if len(key_parts) > len(parts):
            continue
        if all(fnmatch.fnmatchcase(p, k) for p, k in zip(parts, key_parts, strict=False)):
            if best is None or len(key_parts) > len(best.split(".")):
                best = key
    return best
