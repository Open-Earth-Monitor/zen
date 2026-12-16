# prumo R07: no site data in files. Copied from prumo; do not edit here.
"""No site IP address, no provider token and no user home path in any file."""

import re

import pytest

from tests.prumo.files import text_lines

pytestmark = pytest.mark.unit

# A quad right after a letter and a slash is a version (Chrome/126.0.0.0), not an address.
IPV4 = re.compile(r"(?<![\w.])(?<![A-Za-z]/)(\d{1,3}(?:\.\d{1,3}){3})(?![\w.])", re.ASCII)
# Not site data: loopback (127/8), the unspecified address, the documentation ranges (RFC 5737),
# link-local (169.254/16), five public DNS resolvers and a netmask (first octet 255).
# Each entry is the leading octets of a range; a full address is exact.
NOT_SITE = (
    (0, 0, 0, 0),
    (192, 0, 2),
    (198, 51, 100),
    (203, 0, 113),
    (169, 254),
    (1, 1, 1, 1),
    (1, 0, 0, 1),
    (8, 8, 8, 8),
    (8, 8, 4, 4),
    (9, 9, 9, 9),
)
# Tokens of known providers (GitHub, PyPI).
SECRETS = re.compile(
    r"gh[pousr]_[A-Za-z0-9]{20,}|github_pat_\w{20,}|pypi-[A-Za-z0-9_-]{20,}", re.ASCII
)
# An absolute home directory of a user: a "home" or "Users" folder, a name, then a slash.
# The pattern is built in two parts so that this file does not match itself.
# A name that starts with <, $ or { is a placeholder, not a user.
HOME_PATH = re.compile("/(?:" + "home|Users" + ")/(?![<${])[^/\\s]+/", re.ASCII)


def is_site_address(octets):
    """True when the four octets are an address of a site, not a loopback, mask or sample."""
    if any(part > 255 for part in octets):
        return False
    if octets[0] in (127, 255):
        return False
    return not any(tuple(octets[: len(head)]) == head for head in NOT_SITE)


def test_no_site_ip_address():
    found = []
    for where, line in text_lines("R07"):
        for match in IPV4.findall(line):
            if is_site_address([int(part) for part in match.split(".")]):
                found.append(f"{where} {match}")
    assert not found, found


def test_no_provider_tokens():
    found = [where for where, line in text_lines("R07") if SECRETS.search(line)]
    assert not found, found


def test_no_absolute_home_path():
    found = [where for where, line in text_lines("R07") if HOME_PATH.search(line)]
    assert not found, found
