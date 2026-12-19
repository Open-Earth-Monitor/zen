"""
This module sends the HTTP requests of the package. It is the only one that uses `requests`.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator, Mapping
from time import sleep, time
from typing import Any, Protocol

import requests
from requests import Response

logger = logging.getLogger('zen')
max_waits = 5
max_wait = 3700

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


def wait_time(headers: Mapping[str, str]) -> int:
    """The seconds to wait after a 429: `Retry-After`, else `X-RateLimit-Reset`, else 60."""
    try:
        seconds = int(headers['Retry-After'])
    except (KeyError, ValueError):
        try:
            seconds = int(float(headers['X-RateLimit-Reset']) - time()) + 1
        except (KeyError, ValueError, OverflowError):
            seconds = 60
    return max(seconds, 1)


def say_wait(seconds: int) -> None:
    """Tells in the log that zen waits, in seconds or, from 120 seconds, in minutes."""
    text = f'{seconds} s' if seconds < 120 else f'{-(-seconds // 60)} min'
    logger.warning(f'The service limits the requests: waiting {text}.')


def send(method: str, url: str, **kwargs) -> Response:
    """Sends a request. When the service limits the requests (status 429), it says so in the log,
    waits the time that the service tells and sends the request again, for any method: a refused
    request was not done.

    It waits at most 5 times for a request. A wait longer than 3700 seconds is not done. A body
    that was read cannot be sent again: with `files`, or with `data` that is an iterator or has
    `read()`, such as a generator or an open file, the 429 is returned at once.

    Args:
        method (str): The HTTP method, such as 'GET'.
        url (str): The address.
        **kwargs: Other arguments of `requests.request()`.

    Returns:
        Response: The response, with any status. It is a 429 when the waits did not help.

    """
    data = kwargs.get('data')
    again = kwargs.get('files') is None and not (
        isinstance(data, Iterator) or hasattr(data, 'read')
    )
    for waits in range(max_waits + 1):
        response = requests.request(method, url, **kwargs)
        if response.status_code != 429 or not again or waits == max_waits:
            return response
        seconds = wait_time(response.headers)
        if seconds > max_wait:
            return response
        say_wait(seconds)
        response.close()
        sleep(seconds)
    raise AssertionError('unreachable')


def read_headers(url: str) -> dict[str, str]:
    """Reads the headers of an address, without its content.

    Args:
        url (str): The address.

    Returns:
        Dict[str,str]: The headers. The case of their names makes no difference.

    Raises:
        requests.HTTPError: If the status is 400 or above.

    """
    response = send('HEAD', url, allow_redirects=False)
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
    response = send('GET', url, stream=True)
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
