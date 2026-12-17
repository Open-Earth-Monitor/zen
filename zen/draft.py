"""
This module offers the methods of the `InvenioRDM` client as functions, for scripts that work with
one draft and need no client object. Each function creates the client and calls its method, so the
two forms do the same.

The functions that need a token also need the address of the service, so that no draft is created in
the wrong one. To work with many drafts, prefer the client: it takes both only once.

Examples:
    These two scripts are equal::

        from zen import Zenodo
        zen = Zenodo(url=Zenodo.sandbox_url, token='your_access_token')
        draft = zen.load_or_create_draft('draft.json')

        from zen import Zenodo, load_or_create_draft
        draft = load_or_create_draft('draft.json', 'your_access_token', Zenodo.sandbox_url)

"""

from __future__ import annotations

from typing import Any

from .api import Zenodo
from .invenioRDM import InvenioRDM
from .record import Draft, Record


def list_drafts(
    token: str,
    base_url: str,
    q: str | None = None,
    sort: str | None = None,
    size: int = 10,
    page: int = 1,
    all_versions: bool = False,
    params: dict[str, str] | None = None,
    headers: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Lists the drafts and records of the user. See `InvenioRDM.list_drafts()`."""
    return InvenioRDM(base_url, token, params, headers).list_drafts(
        q, sort, size, page, all_versions
    )


def create_draft(
    token: str,
    base_url: str,
    params: dict[str, str] | None = None,
    headers: dict[str, str] | None = None,
    quietly: bool = False,
) -> Draft:
    """Creates a draft. See `InvenioRDM.create_draft()`."""
    return InvenioRDM(base_url, token, params, headers).create_draft(quietly=quietly)


def get_draft(
    id: str,
    token: str,
    base_url: str,
    params: dict[str, str] | None = None,
    headers: dict[str, str] | None = None,
) -> Draft:
    """Gets a draft from the service. See `InvenioRDM.get_draft()`."""
    return InvenioRDM(base_url, token, params, headers).get_draft(id)


def load_draft(
    filename: str,
    token: str,
    base_url: str,
    params: dict[str, str] | None = None,
    headers: dict[str, str] | None = None,
    quietly: bool = False,
) -> Draft:
    """Loads the draft of a JSON file. See `InvenioRDM.load_draft()`."""
    return InvenioRDM(base_url, token, params, headers).load_draft(filename, quietly=quietly)


def load_or_create_draft(
    filename: str,
    token: str,
    base_url: str,
    params: dict[str, str] | None = None,
    headers: dict[str, str] | None = None,
    quietly: bool = False,
) -> Draft:
    """Loads the draft of a JSON file, or creates both. See `InvenioRDM.load_or_create_draft()`."""
    return InvenioRDM(base_url, token, params, headers).load_or_create_draft(
        filename, quietly=quietly
    )


def get_record(
    id: str,
    base_url: str = Zenodo.url,
    token: str | None = None,
    params: dict[str, str] | None = None,
    headers: dict[str, str] | None = None,
) -> Record:
    """Gets a published record from the service. See `InvenioRDM.get_record()`."""
    return InvenioRDM(base_url, token, params, headers).get_record(id)


def search_records(
    q: str | None = None,
    sort: str | None = None,
    size: int = 10,
    page: int = 1,
    all_versions: bool = False,
    base_url: str = Zenodo.url,
    token: str | None = None,
    params: dict[str, str] | None = None,
    headers: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Searches the published records. See `InvenioRDM.search_records()`."""
    return InvenioRDM(base_url, token, params, headers).search_records(
        q, sort, size, page, all_versions
    )


def vocabulary(
    name: str,
    q: str | None = None,
    base_url: str = Zenodo.url,
    token: str | None = None,
    params: dict[str, str] | None = None,
    headers: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Gets the entries of a vocabulary of the service. See `InvenioRDM.vocabulary()`."""
    return InvenioRDM(base_url, token, params, headers).vocabulary(name, q)
