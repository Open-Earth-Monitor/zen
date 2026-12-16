# prumo R01: each external import has one owner module. Copied from prumo; do not edit here.
"""Each external import is free (pure) or has one owner module; the owner imports it."""

import pytest

from tests.prumo import architecture as arch

pytestmark = pytest.mark.unit

RULE = "R01"


def covers(name, key):
    """True when the name is the key or lives under it."""
    return name == key or name.startswith(key + ".")


def test_external_imports_are_pure_or_owned_by_their_module():
    table = arch.load_table(RULE, "pure", "owners")
    folder = arch.package_dir(RULE, table)
    package = table["package"]
    others = set(arch.sisters(table))
    modules = arch.module_names(folder)
    faults = []
    for name in modules:
        found = arch.facts(arch.parse(RULE, folder, name), package, modules)
        for dotted in sorted(set(found["externals"])):
            if dotted.split(".")[0] in {package, *others}:
                continue
            if any(covers(dotted, free) for free in table["pure"]):
                continue
            keys = [k for k in table["owners"] if covers(dotted, k)]
            if not keys:
                faults.append(
                    f"{RULE}: {name} imports {dotted}, which has no owner and is not pure"
                )
                continue
            owner = table["owners"][max(keys, key=len)]
            if owner != name:
                faults.append(f"{RULE}: {name} imports {dotted}, owned by {owner}; call {owner}")
    assert not faults, "\n".join(faults)


def test_every_owner_row_is_used_by_its_owner():
    table = arch.load_table(RULE, "pure", "owners")
    folder = arch.package_dir(RULE, table)
    modules = arch.module_names(folder)
    faults = []
    for key, owner in table["owners"].items():
        if owner not in modules:
            faults.append(f"{RULE}: {owner} does not import {key}; {owner} is not a module")
            continue
        found = arch.facts(arch.parse(RULE, folder, owner), table["package"], modules)
        if not any(covers(dotted, key) for dotted in found["externals"]):
            faults.append(f"{RULE}: {owner} does not import {key}")
    assert not faults, "\n".join(faults)
