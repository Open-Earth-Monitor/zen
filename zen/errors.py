"""
This module implements the errors raised when a service refuses a request.
"""

from __future__ import annotations

from http.client import responses

from .http import Response, connection_errors

limit_text = 'The service limits the requests. Try again later: what was sent stays there.'


class InvenioRDMError(Exception):
    """Exception for error responses of an InvenioRDM service.

    It is raised for any response with status 400 or above.

    Args:
        response (Response): The response received from the service.

    Examples:

        >>> from zen import Zenodo
        >>> from zen.errors import InvenioRDMError
        >>> zen = Zenodo(url=Zenodo.sandbox_url, token='wrong_token')
        >>> try:
        ...     zen.create_draft()
        ... except InvenioRDMError as e:
        ...     print('Invalid operation')
        Invalid operation

    """

    bad_status_codes = {}

    def __init__(self, response: Response) -> None:
        self.status_code = response.status_code
        known = self.bad_status_codes.get(self.status_code, {})
        self.name = known.get('name') or responses.get(self.status_code, 'Unknown Error')
        self.description = self.get_response_description(response)
        super().__init__(f"Status code {self.status_code} ({self.name}): {self.description}")

    def get_response_description(self, response: Response) -> str:
        """Returns the description of the error.

        Args:
            response (Response): The response received from the service.

        Returns:
            str: The message of the service and its invalid fields. When the service gives no
                message, a general description of the status.

        """
        known = self.bad_status_codes.get(self.status_code, {})
        try:
            content = response.json()
        except ValueError:
            content = None
        if not isinstance(content, dict) or not content.get('message'):
            if self.status_code == 429:
                return limit_text
            return known.get('description', 'Request failed.')
        description = [str(content['message'])]
        for error in content.get('errors') or []:
            if isinstance(error, dict):
                messages = error.get('messages') or [error.get('message', '')]
                description.append(f"Field '{error.get('field')}'. {' '.join(map(str, messages))}")
        return ' '.join(description)


class UploadError(Exception):
    """A file was not sent: the service stored other content, or every try failed. Also a download
    whose content is not the one of the record. The message says which file and what to do."""


def can_be_done(error: Exception) -> bool:
    """Can the service have done a request that gave this error? `True` when the request was sent
    and the answer of the service did not come."""
    if isinstance(error, InvenioRDMError):
        return error.status_code in (502, 504)
    not_sent = (
        'NewConnectionError',
        'NameResolutionError',
        'ConnectTimeout',
        'ProxyError',
        'CERTIFICATE_VERIFY_FAILED',
        'WRONG_VERSION_NUMBER',
    )
    return isinstance(error, connection_errors) and not any(
        name in repr(error) for name in not_sent
    )


def is_transient(error: Exception) -> bool:
    """Can the same request work if it is sent again?

    Args:
        error (Exception): The error raised by the request.

    Returns:
        bool: `True` for a connection failure, a server failure or a wrong upload. `False` for a
            request that the service refuses, such as one with a wrong token. `False` also for a
            429: `zen/http.py` waited and sent the request again before the error was raised.

    """
    if isinstance(error, InvenioRDMError):
        return error.status_code in (408, 425) or error.status_code >= 500
    return isinstance(error, (*connection_errors, UploadError))
