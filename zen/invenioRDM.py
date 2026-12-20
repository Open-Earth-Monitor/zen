"""
This module implements the client of the InvenioRDM API. It works with Zenodo and with any other
service that runs InvenioRDM.

Examples:
    Make sure to run the examples in a test service, such as Zenodo's sandbox::

        from zen import InvenioRDM
        rdm = InvenioRDM('https://sandbox.zenodo.org', token='your_access_token')

        # Create a draft
        draft = rdm.create_draft()

        # Get a published record
        record = rdm.get_record('1234')

Note:
    - For more information, visit: https://inveniordm.docs.cern.ch/reference/rest_api_index/

"""

from __future__ import annotations

import os
from time import sleep
from typing import Any
from urllib.parse import urlsplit

from . import settings
from .errors import InvenioRDMError, can_be_done, is_transient
from .http import Response, send
from .record import Draft, DraftFiles, Record, RecordFiles
from .utils import load_json, logger, merge


class NoNextPageError(Exception):
    """There is no next page to get."""


def access(
    record: str,
    files: str,
    embargo_active: bool | None = None,
    embargo_until: str | None = None,
    embargo_reason: str | None = None,
) -> dict[str, Any]:
    """The access of a record and its files, each one 'public' or 'restricted'.

    Args:
        record (str): The access of the record.
        files (str): The access of the files.
        embargo_active (Optional[bool]=None): Is there an embargo? With a date and no value, it is
            active. With no date and no value, there is no embargo in the data.
        embargo_until (Optional[str]=None): The last day of the embargo (YYYY-MM-DD).
        embargo_reason (Optional[str]=None): The reason of the embargo.

    """
    data = dict(record=record, files=files)
    if embargo_active is None and embargo_until is not None:
        embargo_active = True
    if embargo_active is not None:
        data['embargo'] = dict(active=embargo_active)
        if embargo_until is not None:
            data['embargo']['until'] = embargo_until
        if embargo_reason is not None:
            data['embargo']['reason'] = embargo_reason
    return data


def access_public() -> dict[str, Any]:
    """The access of a public record with public files."""
    return access(record='public', files='public')


def access_restricted(
    embargo_active: bool | None = None, until: str | None = None, reason: str | None = None
) -> dict[str, Any]:
    """The access of a restricted record with restricted files.

    With a date `until` and no `embargo_active`, the embargo is active. With neither, the embargo
    is not active.
    """
    if embargo_active is None and until is None:
        embargo_active = False
    return access(
        record='restricted',
        files='restricted',
        embargo_active=embargo_active,
        embargo_until=until,
        embargo_reason=reason,
    )


def _merged(base: dict[str, str], extra: dict[str, str] | None) -> dict[str, str]:
    """Merges headers. The names are compared in any case, and `extra` wins."""
    names = {name.lower() for name in extra or {}}
    return {**{k: v for k, v in base.items() if k.lower() not in names}, **(extra or {})}


def _origin(url: str) -> tuple:
    parts = urlsplit(url)
    return parts.scheme, parts.netloc


class InvenioRDM:
    """Interact with the API of an InvenioRDM service.

    The methods accept a `token`, `params` and `headers` that hold for that call and for the object
    it returns. Without them, the ones given to the client are used.

    When the service limits the requests (status 429), the client says so in the log, waits the time
    that the service tells and sends the request again, also for a write. After the waits of the
    option `rate_limit.max_waits`, or at once when the wait is longer than the option
    `rate_limit.max_wait`, it raises `InvenioRDMError`.

    Args:
        base_url (str): The address of the service, such as 'https://zenodo.org'.
        token (Optional[str]=None): The access token.
        params (Optional[Dict[str,str]]=None): Parameters to add to every request.
        headers (Optional[Dict[str,str]]=None): Headers to add to every request.

    """

    # The files endpoints have no InvenioRDM format; without the second type they answer 406
    accept = 'application/vnd.inveniordm.v1+json, application/json;q=0.9'
    # Seconds to connect, and to wait for an answer. None means the options
    # `requests.connect_timeout` and `requests.read_timeout`. A value here wins.
    timeout: tuple[float, float] | None = None
    # The same for a request that sends a file. The first one also limits the sending of each
    # piece. None means `timeout` above, or else the options, with `requests.send_timeout` first
    upload_timeout: tuple[float, float] | None = None
    # Tries of a read (GET) after a server failure or a lost connection. Writes are not repeated.
    # None means the option `requests.read_tries`. A value here wins.
    read_tries: int | None = None
    # The publisher a new draft starts with. A DOI is not registered without one
    publisher: str | None = None

    def __init__(
        self,
        base_url: str,
        token: str | None = None,
        params: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        for name, value, value_type in (
            ('base_url', base_url, str),
            ('token', token, str),
            ('params', params, dict),
            ('headers', headers, dict),
        ):
            if not isinstance(value, value_type) and (value is not None or name == 'base_url'):
                raise TypeError(
                    f'Invalid `{name}` parameter. Expecting a '
                    + f'`{value_type.__name__}` but got a `{type(value)}` instead.'
                )
        self.base_url = base_url.rstrip('/')
        self._params = merge(None, params)
        self._headers = _merged(dict(Accept=self.accept), headers)
        if token is not None:
            self._headers = _merged(self._headers, {'Authorization': f'Bearer {token}'})

    def _client(
        self,
        token: str | None = None,
        params: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
    ) -> InvenioRDM:
        """The client for a call: this one, or a copy with other token, params and headers."""
        if token is None and params is None and headers is None:
            return self
        return InvenioRDM(
            self.base_url, token, merge(self._params, params), _merged(self._headers, headers)
        )

    def _url(self, path: str) -> str:
        return f'{self.base_url}{path}'

    def _request(
        self,
        method: str,
        url: str,
        params: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
        **kwargs,
    ) -> Response:
        headers = _merged(self._headers, headers)
        if _origin(url) != _origin(self.base_url):
            # The links come from the service or from a file; the token goes only to its service
            headers = {k: v for k, v in headers.items() if k.lower() != 'authorization'}
        is_upload = kwargs.get('data') is not None
        own = self.timeout
        if is_upload and self.upload_timeout is not None:
            own = self.upload_timeout
        if own is not None:
            kwargs.setdefault('timeout', own)  # With none, `send()` takes the options
        tries = 1
        if method == 'GET':
            tries = (
                settings.get('requests.read_tries') if self.read_tries is None else self.read_tries
            )
        delay = settings.get('requests.read_delay')
        for attempt in range(1, tries + 1):
            try:
                response = send(
                    method, url, params=merge(self._params, params), headers=headers, **kwargs
                )
                if response.status_code >= 400:
                    raise InvenioRDMError(response)
                return response
            except Exception as error:
                if attempt == tries or not is_transient(error):
                    raise
                sleep(delay * 2 ** (attempt - 1))
        raise AssertionError('unreachable')

    def http_get(self, url: str, **kwargs) -> Response:
        """Sends a GET request. Raises `InvenioRDMError` for an error response."""
        return self._request('GET', url, **kwargs)

    def http_post(self, url: str, **kwargs) -> Response:
        """Sends a POST request. Raises `InvenioRDMError` for an error response."""
        return self._request('POST', url, **kwargs)

    def http_put(self, url: str, **kwargs) -> Response:
        """Sends a PUT request. Raises `InvenioRDMError` for an error response."""
        return self._request('PUT', url, **kwargs)

    def http_delete(self, url: str, **kwargs) -> Response:
        """Sends a DELETE request. Raises `InvenioRDMError` for an error response."""
        return self._request('DELETE', url, **kwargs)

    def list_drafts(
        self,
        q: str | None = None,
        sort: str | None = None,
        size: int = 10,
        page: int = 1,
        all_versions: bool = False,
        token: str | None = None,
        params: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Lists the drafts and records of the user.

        Args:
            q (Optional[str]=None): The search query.
            sort (Optional[str]=None): The sort order, such as 'newest'.
            size (int=10): The number of items in a page.
            page (int=1): The number of the page.
            all_versions (bool=False): List all the versions of each record?

        Returns:
            Dict[str,Any]: A page of results. Use `next_page()` to get the next one.

        """
        query = dict(q=q, sort=sort, size=size, page=page, allversions=str(all_versions).lower())
        api = self._client(token, params, headers)
        return api.http_get(self._url('/api/user/records'), params=query).json()

    def create_draft(
        self,
        token: str | None = None,
        params: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
        quietly: bool = False,
    ) -> Draft:
        """Creates a draft with public access and no metadata, but the `publisher` of the service.

        Returns:
            Draft: The new draft.

        """
        api = self._client(token, params, headers)
        metadata = {} if self.publisher is None else {'publisher': self.publisher}
        body = dict(access=access_public(), files=dict(enabled=True), metadata=metadata)
        try:
            response = api.http_post(self._url('/api/records'), json=body)
        except Exception as error:
            if can_be_done(error):
                logger.warning(
                    'No answer came when the draft was created. An empty draft can be on the '
                    + 'service: look at your uploads on the website, and delete it there.'
                )
            raise
        draft = Draft(response.json(), api)
        if not quietly:
            logger.info(f"Draft (id={draft.id}) created.")
        return draft

    def get_draft(
        self,
        id: str,
        token: str | None = None,
        params: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
    ) -> Draft:
        """Gets a draft from the service.

        Args:
            id (str): The ID of the draft.

        Returns:
            Draft: The draft.

        """
        api = self._client(token, params, headers)
        return Draft(api.http_get(self._url(f'/api/records/{id}/draft')).json(), api)

    def load_draft(
        self,
        filename: str,
        token: str | None = None,
        params: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
        quietly: bool = False,
    ) -> Draft:
        """Loads the draft of a JSON file saved by `Draft.to_json()`.

        The file tells which draft it is. The data comes from the service, so a change made on the
        website is not lost.

        Args:
            filename (str): The name of the JSON file.

        Returns:
            Draft: The draft.

        """
        data = load_json(filename)
        if not isinstance(data, dict) or 'id' not in data:
            raise ValueError(f"Invalid file content. `id` entry not found in '{filename}'.")
        link = (data.get('links') or {}).get('self')
        if link is not None and _origin(link) != _origin(self.base_url):
            raise ValueError(f"The draft of '{filename}' is not from {self.base_url}: {link}")
        draft = self.get_draft(data['id'], token, params, headers)
        if not quietly:
            logger.info(f"Draft (id={draft.id}) loaded from '{filename}'.")
        return draft

    def load_or_create_draft(
        self,
        filename: str,
        token: str | None = None,
        params: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
        quietly: bool = False,
    ) -> Draft:
        """Loads the draft of a JSON file. Without such a file, creates a draft and the file.

        Args:
            filename (str): The name of the JSON file.

        Returns:
            Draft: The draft.

        """
        if os.path.isfile(filename):
            return self.load_draft(filename, token, params, headers, quietly)
        # Fail before the draft exists, not after it
        dirname = os.path.dirname(os.path.abspath(filename))
        if not os.access(dirname, os.W_OK):
            raise ValueError(f"Invalid `filename` parameter. Cannot write in '{dirname}'.")
        draft = self.create_draft(token, params, headers, quietly)
        draft.to_json(filename)
        if not quietly:
            logger.info(f"Draft saved at '{filename}'.")
        return draft

    def list_draft_files(
        self,
        id: str,
        token: str | None = None,
        params: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
    ) -> DraftFiles:
        """Lists the files of a draft."""
        api = self._client(token, params, headers)
        return DraftFiles(api.http_get(self._url(f'/api/records/{id}/draft/files')).json(), api)

    def get_record(
        self,
        id: str,
        token: str | None = None,
        params: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
    ) -> Record:
        """Gets a published record from the service.

        Args:
            id (str): The ID of the record.

        Returns:
            Record: The record.

        """
        api = self._client(token, params, headers)
        return Record(api.http_get(self._url(f'/api/records/{id}')).json(), api)

    def list_record_files(
        self,
        id: str,
        token: str | None = None,
        params: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
    ) -> RecordFiles:
        """Lists the files of a published record."""
        api = self._client(token, params, headers)
        return RecordFiles(api.http_get(self._url(f'/api/records/{id}/files')).json(), api)

    def search_records(
        self,
        q: str | None = None,
        sort: str | None = None,
        size: int = 10,
        page: int = 1,
        all_versions: bool = False,
        token: str | None = None,
        params: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Searches the published records. The parameters are the ones of `list_drafts()`.

        Returns:
            Dict[str,Any]: A page of results. Use `next_page()` to get the next one.

        """
        query = dict(q=q, sort=sort, size=size, page=page, allversions=str(all_versions).lower())
        api = self._client(token, params, headers)
        return api.http_get(self._url('/api/records'), params=query).json()

    def vocabulary(
        self,
        name: str,
        q: str | None = None,
        token: str | None = None,
        params: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
    ) -> list[dict[str, Any]]:
        """Gets the entries of a vocabulary of the service. The `id` of an entry is the value that a
        field of the metadata takes. Its `title` is a dict, with the text in each language.

        Args:
            name (str): The vocabulary, such as 'resourcetypes', 'creatorsroles',
                'contributorsroles', 'relationtypes', 'datetypes', 'descriptiontypes',
                'titletypes', 'languages' or 'licenses'.
            q (Optional[str]=None): Words to search, to get only some entries.

        Returns:
            List[Dict[str,Any]]: All the entries, from all the pages.

        Examples:

            >>> zen.vocabulary('licenses', q='creative commons')

        """
        query: dict[str, Any] = {'size': 25}
        if q is not None:
            query['q'] = q
        api = self._client(token, params, headers)
        # In the format of InvenioRDM an entry has its title in one language only, as `title_l10n`
        asked = api._headers.get('Accept')
        plain = {'Accept': 'application/json'} if asked == self.accept else None
        url = self._url(f'/api/vocabularies/{name}')
        data = api.http_get(url, params=query, headers=plain).json()
        entries = list(data['hits']['hits'])
        while (data.get('links') or {}).get('next'):
            data = api.next_page(data, headers=plain)
            entries.extend(data['hits']['hits'])
        return entries

    def next_page(self, data: dict[str, Any], **kwargs) -> dict[str, Any]:
        """Gets the page after `data`. Raises `NoNextPageError` after the last one."""
        url = (data.get('links') or {}).get('next')
        if url is None:
            raise NoNextPageError("No 'next' link found in the data.")
        return self.http_get(url, **kwargs).json()
