"""
This module sends the HTTP requests of the package. It is the only one that uses `requests`.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any, Protocol

import requests
from requests import Response

connection_errors = (
    requests.exceptions.ConnectionError,
    requests.exceptions.Timeout,
    requests.exceptions.ChunkedEncodingError,
)
"""The errors of a connection that fails or stops in the middle."""


class Client(Protocol):
    """What a record or a draft needs from its client. `InvenioRDM` is one."""

    def http_get(self, url: str, **kwargs) -> Response: ...

    def http_post(self, url: str, **kwargs) -> Response: ...

    def http_put(self, url: str, **kwargs) -> Response: ...

    def http_delete(self, url: str, **kwargs) -> Response: ...


def send(method: str, url: str, **kwargs) -> Response:
    """Sends a request.

    Args:
        method (str): The HTTP method, such as 'GET'.
        url (str): The address.
        **kwargs: Other arguments of `requests.request()`.

    Returns:
        Response: The response, with any status.

    """
    return requests.request(method, url, **kwargs)


def read_headers(url: str) -> dict[str, str]:
    """Reads the headers of an address, without its content.

    Args:
        url (str): The address.

    Returns:
        Dict[str,str]: The headers. The case of their names makes no difference.

    Raises:
        requests.HTTPError: If the status is 400 or above.

    """
    response = requests.head(url)
    response.raise_for_status()
    return response.headers


def read_chunks(url: str, chunk_size: int = 4096) -> Iterator[bytes]:
    """Reads the content of an address, one piece at a time.

    The request is sent by the call, before the first piece is read.

    Args:
        url (str): The address.
        chunk_size (int=4096): The size of each piece, in bytes.

    Returns:
        Iterator[bytes]: The pieces.

    Raises:
        requests.HTTPError: If the status is 400 or above.

    """
    response = requests.get(url, stream=True)
    response.raise_for_status()
    return response.iter_content(chunk_size=chunk_size)


def add_params(url: str, params: dict[str, Any] | None) -> str:
    """Adds parameters to the query of an address.

    Args:
        url (str): The address.
        params (Optional[Dict[str,Any]]): The parameters.

    Returns:
        str: The address with the parameters.

    """
    request = requests.models.PreparedRequest()
    request.prepare_url(url, params=params)
    return request.url
