# prumo R02: a private name does not cross a module. Copied from prumo; do not edit here.
"""A private name (one underscore) is not imported or used across modules or packages."""

import ast

import pytest

from tests.prumo import architecture as arch

pytestmark = pytest.mark.unit

RULE = "R02"


def test_no_private_name_crosses_a_module():
    table = arch.load_table(RULE)
    folder = arch.package_dir(RULE, table)
    package = table["package"]
    others = arch.sisters(table)
    modules = arch.module_names(folder)
    faults = []
    for name in modules:
        tree = arch.parse(RULE, folder, name)
        found = arch.facts(tree, package, modules)
        faults += [f"{RULE}: {name} imports private {p}" for p in found["private_imports"]]
        bound = dict(found["aliases"])
        for local, dotted in found["names"].items():
            parts = dotted.split(".")
            if len(parts) > 1 and parts[1] in others.get(parts[0], {}).get("modules", []):
                if len(parts) == 2:
                    bound[local] = dotted
                if len(parts) > 2 and arch.is_private(parts[2]):
                    faults.append(f"{RULE}: {name} imports private {dotted}")
            elif parts[0] in others and arch.is_private(parts[-1]):
                faults.append(f"{RULE}: {name} imports private {dotted}")
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Attribute)
                and isinstance(node.value, ast.Name)
                and node.value.id in bound
                and arch.is_private(node.attr)
            ):
                faults.append(f"{RULE}: {name} uses private {bound[node.value.id]}.{node.attr}")
    assert not faults, "\n".join(sorted(set(faults)))
