# prumo R06: restricted names stay with their modules. Copied from prumo; do not edit here.
"""A restricted name is used only in the modules its row lists; an empty row forbids it."""

import fnmatch

import pytest

from tests.prumo import architecture as arch

pytestmark = pytest.mark.unit

RULE = "R06"


def where(allowed):
    """The text of the modules a row allows."""
    return ", ".join(allowed) if allowed else "none"


def test_restricted_names_stay_with_their_modules():
    table = arch.load_table(RULE, "restricted")
    folder = arch.package_dir(RULE, table)
    package = table["package"]
    restricted = table["restricted"]
    modules = arch.module_names(folder)
    faults = [
        f"{RULE}: row {key} names {m}, which is not a module"
        for key, row in restricted.items()
        for m in row
        if m not in modules
    ]
    for name in modules:
        tree = arch.parse(RULE, folder, name)
        found = arch.facts(tree, package, modules)
        for use in sorted(arch.uses(tree, found["names"])):
            key = arch.best_key(use, restricted)
            if key is not None and name not in restricted[key]:
                faults.append(f"{RULE}: {name} uses {use}; allowed in: {where(restricted[key])}")
        attributes = arch.attribute_names(tree)
        for key, row in restricted.items():
            if not key.startswith("*."):
                continue
            hits = sorted(a for a in attributes if fnmatch.fnmatchcase(a, key[2:]))
            if name not in row:
                faults += [
                    f"{RULE}: {name} uses .{a} ({key}); allowed in: {where(row)}" for a in hits
                ]
    assert not faults, "\n".join(faults)
