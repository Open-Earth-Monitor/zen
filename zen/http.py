"""
This module sends the HTTP requests of the package. It is the only one that uses `requests`.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator, Mapping
from time import sleep, time
from typing import Any, Protocol
from urllib.parse import unquote, urlsplit

import requests
from requests import Response

from . import settings

logger = logging.getLogger('zen')
identity = {'Accept-Encoding': 'identity'}
"""The header that asks for the bytes of a file as they are."""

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


def wait_time(headers: Mapping[str, str]) -> float:
    """The seconds to wait after a 429: `Retry-After`, else `X-RateLimit-Reset`, else the option
    `rate_limit.default_wait`."""
    try:
        seconds = int(headers['Retry-After'])
    except (KeyError, ValueError):
        try:
            seconds = int(float(headers['X-RateLimit-Reset']) - time()) + 1
        except (KeyError, ValueError, OverflowError):
            return settings.get('rate_limit.default_wait')
    return max(seconds, 1)


def say_wait(seconds: float) -> None:
    """Tells in the log that zen waits, in seconds or, from 120 seconds, in minutes."""
    text = f'{seconds:g} s' if seconds < 120 else f'{int(-(-seconds // 60))} min'
    logger.warning(f'The service limits the requests: waiting {text}.')


def send(method: str, url: str, **kwargs) -> Response:
    """Sends a request. When the service limits the requests (status 429), it says so in the log,
    waits the time that the service tells and sends the request again, for any method: a refused
    request was not done.

    It waits at most the times of the option `rate_limit.max_waits` for a request. A wait longer
    than the option `rate_limit.max_wait` is not done. A body that was read cannot be sent again:
    with `files`, or with `data` that is an iterator or has `read()`, such as a generator or an
    open file, the 429 is returned at once.

    A request with no `timeout` gets the times of the options `requests.connect_timeout` and
    `requests.read_timeout`. With `data`, it gets `requests.send_timeout` and
    `requests.read_timeout`, because the first one also limits the time to send each piece.

    A server that refuses `Accept-Encoding: identity` (status 406) is asked again without it.

    Args:
        method (str): The HTTP method, such as 'GET'.
        url (str): The address.
        **kwargs: Other arguments of `requests.request()`.

    Returns:
        Response: The response, with any status. It is a 429 when the waits did not help.

    """
    data = kwargs.get('data')
    if 'timeout' not in kwargs:
        first = 'requests.connect_timeout' if data is None else 'requests.send_timeout'
        kwargs['timeout'] = (settings.get(first), settings.get('requests.read_timeout'))
    max_waits = settings.get('rate_limit.max_waits')
    max_wait = settings.get('rate_limit.max_wait')
    again = kwargs.get('files') is None and not (
        isinstance(data, Iterator) or hasattr(data, 'read')
    )
    for waits in range(max_waits + 1):
        response = requests.request(method, url, **kwargs)
        headers = kwargs.get('headers') or {}
        if response.status_code == 406 and headers.get('Accept-Encoding') == 'identity':
            response.close()
            kwargs['headers'] = {k: v for k, v in headers.items() if k != 'Accept-Encoding'}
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


def read_headers(url: str) -> Mapping[str, str]:
    """Reads the headers of an address, without its content.

    Redirects are followed, so the headers are of the file. If the first answer was a redirect and
    the last address refuses the request (status 400 or above), the size and date are not known
    and the result is empty.

    Args:
        url (str): The address.

    Returns:
        Mapping[str,str]: The headers. The case of their names makes no difference.

    Raises:
        requests.HTTPError: If the status is 400 or above, with no redirect.

    """
    response = send('HEAD', url, headers=identity, allow_redirects=True)
    if response.status_code >= 400 and response.history:
        return {}
    response.raise_for_status()
    return response.headers


def read_chunks(url: str, chunk_size: int | None = None) -> Iterator[bytes]:
    """Reads the content of an address, one piece at a time.

    The request is sent by the call, before the first piece is read. The bytes are asked as they
    are, with no encoding. If the content ends before its `Content-Length`, a piece raises an
    error of `connection_errors`.

    Args:
        url (str): The address.
        chunk_size (Optional[int]=None): The size of each piece, in bytes. Defaults to the option
            `files.chunk_size`.

    Returns:
        Iterator[bytes]: The pieces.

    Raises:
        requests.HTTPError: If the status is 400 or above.

    """
    response = send('GET', url, stream=True, headers=identity)
    try:
        response.raise_for_status()
    except BaseException:
        response.close()
        raise
    return content_chunks(response, chunk_size)


def _packed_name(response: Response) -> bool:
    """Does the address of a response name a packed file, such as '.gz' or '.tgz'?"""
    urls = [response.url, *(item.url for item in response.history)]
    for url in urls:
        parts = [unquote(part) for part in urlsplit(url or '').path.split('/') if part]
        if len(parts) >= 3 and parts[-1] == 'content' and parts[-3] == 'files':
            parts = parts[:-1]
        if parts and parts[-1].lower().endswith(('.gz', '.tgz')):
            return True
    return False


def _raw_chunks(response: Response, chunk_size: int) -> Iterator[bytes]:
    """The bytes of a response as they came, with the errors of urllib3 as those of requests."""
    exceptions = requests.exceptions
    urllib3_errors = requests.packages.urllib3.exceptions
    try:
        if hasattr(response.raw, 'stream'):
            yield from response.raw.stream(chunk_size, decode_content=False)
        else:
            yield from iter(lambda: response.raw.read(chunk_size), b'')
    except urllib3_errors.ProtocolError as error:
        raise exceptions.ChunkedEncodingError(error) from error
    except urllib3_errors.ReadTimeoutError as error:
        raise exceptions.ConnectionError(error) from error
    except urllib3_errors.SSLError as error:
        raise exceptions.SSLError(error) from error
    except urllib3_errors.HTTPError as error:
        raise exceptions.ConnectionError(error) from error


def _check_length(response: Response) -> None:
    """Raises an error of `connection_errors` if fewer raw bytes came than `Content-Length`."""
    length = response.headers.get('Content-Length')
    if not length or 'chunked' in response.headers.get('Transfer-Encoding', '').lower():
        return
    try:
        expected, received = int(length), response.raw.tell()
    except (ValueError, AttributeError, OSError):
        return
    if received < expected:
        raise requests.exceptions.ChunkedEncodingError(
            f'The connection ended after {received} of {expected} bytes. Try again.'
        )


def content_chunks(response: Response, chunk_size: int | None = None) -> Iterator[bytes]:
    """The content of a streamed response, one piece at a time.

    The content is unpacked if the server sends it with `Content-Encoding`, except for an address
    that names a '.gz' or '.tgz' file: its bytes stay as they came. If the server told a
    `Content-Length` and fewer bytes came, it raises an error of `connection_errors`. The response
    is closed at the end, also after an error.

    Args:
        response (Response): A response of a request with `stream=True`.
        chunk_size (Optional[int]=None): The size of each piece, in bytes. Defaults to the option
            `files.chunk_size`.

    Returns:
        Iterator[bytes]: The pieces.

    """
    if chunk_size is None:
        chunk_size = settings.get('files.chunk_size')
    try:
        if 'gzip' in response.headers.get('Content-Encoding', '').lower() and _packed_name(
            response
        ):
            yield from _raw_chunks(response, chunk_size)
        else:
            yield from response.iter_content(chunk_size=chunk_size)
        _check_length(response)
    finally:
        response.close()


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
