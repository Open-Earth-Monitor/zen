# prumo R03: internal imports follow the declared table. Copied from prumo; do not edit here.
"""The internal imports of each module equal its row in the table, and the table has no cycle."""

import pytest

from tests.prumo import architecture as arch

pytestmark = pytest.mark.unit

RULE = "R03"


def cycles(graph):
    """The import cycles of a table, each as a list of names that starts and ends alike."""
    found = []
    state = {}

    def visit(node, path):
        state[node] = "open"
        for target in graph.get(node, []):
            if state.get(target) == "open":
                found.append(
                    [*path[path.index(target) :], target] if target in path else [node, target]
                )
            elif target not in state:
                visit(target, [*path, target])
        state[node] = "done"

    for start in sorted(graph):
        if start not in state:
            visit(start, [start])
    return found


def test_the_modules_are_the_ones_in_the_table():
    table = arch.load_table(RULE, "imports")
    folder = arch.package_dir(RULE, table)
    modules = arch.module_names(folder)
    faults = [
        f"{RULE}: {table['package']}/{sub} is a subpackage; only a flat package is supported"
        for sub in arch.subpackages(folder)
    ]
    faults += [
        f"{RULE}: {m} is a module with no row in imports"
        for m in modules
        if m not in table["imports"]
    ]
    faults += [
        f"{RULE}: imports has a row for {m}, which is not a module"
        for m in table["imports"]
        if m not in modules
    ]
    assert not faults, "\n".join(faults)


def test_internal_imports_are_relative_and_exist():
    table = arch.load_table(RULE, "imports")
    folder = arch.package_dir(RULE, table)
    modules = arch.module_names(folder)
    faults = []
    for name in modules:
        found = arch.facts(arch.parse(RULE, folder, name), table["package"], modules)
        faults += [f"{RULE}: {name} has a {text}" for text in found["bad_internal"]]
        faults += [
            f"{RULE}: {name} has {text}; use a relative import" for text in found["package_imports"]
        ]
    assert not faults, "\n".join(faults)


def test_internal_imports_equal_the_table():
    table = arch.load_table(RULE, "imports")
    folder = arch.package_dir(RULE, table)
    modules = arch.module_names(folder)
    faults = []
    for name in modules:
        if name not in table["imports"]:
            continue
        found = arch.facts(arch.parse(RULE, folder, name), table["package"], modules)
        listed = set(table["imports"][name])
        faults += [
            f"{RULE}: {name} imports {t}, which its row in imports does not list"
            for t in sorted(found["internals"] - listed)
        ]
        faults += [
            f"{RULE}: {name} lists {t} in imports but does not import it"
            for t in sorted(listed - found["internals"])
        ]
    assert not faults, "\n".join(faults)


def test_the_table_has_no_import_cycle():
    table = arch.load_table(RULE, "imports")
    found = cycles(table["imports"])
    assert not found, "\n".join(f"{RULE}: import cycle {' -> '.join(c)}" for c in found)


def test_sister_packages_are_imported_as_declared():
    table = arch.load_table(RULE, "imports")
    folder = arch.package_dir(RULE, table)
    modules = arch.module_names(folder)
    faults = []
    for sister, spec in arch.sisters(table).items():
        listed = set(spec["modules"])
        for owner, row in spec["users"].items():
            where = f"packages.{sister}.users"
            if owner not in modules:
                faults.append(f"{RULE}: {where} has a row for {owner}, which is not a module")
            if not row:
                faults.append(f"{RULE}: {where} has an empty row for {owner}")
            faults += [
                f"{RULE}: {where} lists {sister}.{x} for {owner}, which is not in modules"
                for x in row
                if x not in listed
            ]
        for name in modules:
            used, problems = arch.sister_imports(arch.parse(RULE, folder, name), sister, listed)
            faults += [f"{RULE}: {name}: {text}" for text in problems]
            row = set(spec["users"].get(name, []))
            faults += [
                f"{RULE}: {name} imports {sister}.{x}, which users does not list for it"
                for x in sorted(used - row)
            ]
            faults += [
                f"{RULE}: {name} lists {sister}.{x} in users but does not import it"
                for x in sorted(row - used)
            ]
    assert not faults, "\n".join(faults)
