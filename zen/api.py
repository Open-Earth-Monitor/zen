"""
This module implement low level classes to access Zenodo API. The only class intended to
users use is APIResponseError, that can be used to capture errors from API requests.

Examples:
    Make sure to run the examples in Zenodo's sandbox::

        from zen import Zenodo
        # Create an instance of Zenodo with a base URL and token
        zen = Zenodo(url=Zenodo.sandbox_url, token='your_access_token')

        # Create a deposition with empty metadata
        new_dep = zen.depositions.create()

        # List the depositions of the authenticated user
        deps = zen.depositions.list(sort="bestmatch", size=10)

        # Retrieve a deposition by its id, and discard it
        dep = zen.depositions.retrieve(new_dep.id)
        dep.discard()

Note:
    - Before using this submodule, make sure you have a valid Zenodo account and access token.
    - Always refer to the Zenodo API documentation for detailed information about available
      endpoints and parameters.
    - For more information, visit: https://developers.zenodo.org/

"""

from __future__ import annotations

import builtins
import os
from collections.abc import Iterator
from typing import Any, Self
from urllib.parse import quote, urlsplit

from .dataset import Deposition
from .errors import InvenioRDMError, can_be_done
from .http import Response, add_params, send
from .invenioRDM import InvenioRDM
from .metadata import Metadata
from .utils import FileReader, deprecated, logger


class APIResponseError(InvenioRDMError):
    """Exception for Zenodo API response errors.

    This class encapsulates API response errors and provides a structured way to handle them.

    Args:
        response (Response): The response object received from the API.

    Examples:

        >>> from zen import Zenodo
        >>> from zen.api import APIResponseError

        1. Create an instance of Zenodo with a base URL and token

        >>> zen = Zenodo(url=Zenodo.sandbox_url, token='wrong_token')

        2. Catch APIResponseError

        >>> # Will generate an error - Wrong token
        >>> try:
        ...     zen.depositions.list()
        ... except APIResponseError as e:
        ...     print('Invalid operation')
        Invalid operation

    """

    def get_response_description(self, response: Response) -> str:
        """The description of the error. An answer with status below 400 is one that is not JSON."""
        if response.status_code < 400:
            return (
                'The service did not answer as expected: the answer is not JSON. Look at the '
                + 'deposition on the website before trying again.'
            )
        return super().get_response_description(response)

    bad_status_codes = {
        400: {"name": "Bad Request", "description": "Request failed."},
        401: {
            "name": "Unauthorized",
            "description": "Request failed, due to an invalid access token.",
        },
        403: {
            "name": "Forbidden",
            "description": "Request failed, due to missing authorization (e.g. deleting an already "
            + "submitted upload or missing scopes for your access token).",
        },
        404: {
            "name": "Not Found",
            "description": "Request failed, due to the resource not being found.",
        },
        405: {
            "name": "Method Not Allowed",
            "description": "Request failed, due to unsupported HTTP method.",
        },
        409: {
            "name": "Conflict",
            "description": "Request failed, due to the current state of the resource (e.g. edit "
            + "a deposition which is not fully integrated).",
        },
        415: {
            "name": "Unsupported Media Type",
            "description": "Request failed, due to missing or invalid request header Content-Type.",
        },
        422: {
            "name": "Unprocessable Entity",
            "description": "Resumption tokens are only valid for 2 minutes.",
        },
        429: {"name": "Too Many Requests"},
        500: {
            "name": "Internal Server Error",
            "description": "Request failed, due to an internal server error.",
        },
    }


def _json(response: Response) -> Any:
    """The JSON of an answer. An empty body raises `json.JSONDecodeError`, as the callers expect.
    Any other body that is not JSON raises `APIResponseError`."""
    try:
        return response.json()
    except ValueError:
        if response.text.strip():
            raise APIResponseError(response) from None
        raise


def _thesis(body: dict[str, Any]) -> dict[str, Any]:
    """The body of a request with the name that the vocabulary of Zenodo has for a thesis."""
    metadata = body.get('metadata')
    if not isinstance(metadata, dict) or metadata.get('publication_type') != 'thesis':
        return body
    return {**body, 'metadata': {**metadata, 'publication_type': 'dissertation'}}


def _origin(url: str) -> tuple[str, str]:
    parts = urlsplit(url)
    return parts.scheme, parts.netloc


class _APIRequest:
    """Internal class for handling API

    This class prepares HTTP requests and handles responses. The token goes only in the header, and
    only to the host of `base_url`. Without a `base_url`, no request has the token.
    """

    def __init__(
        self,
        token: str | None = None,
        params: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
        base_url: str | None = None,
    ) -> None:
        if token is not None:
            headers = _APIRequest._merge_dicts(headers, {'Authorization': f'Bearer {token}'})
        self._token = token
        self._params = params
        self._headers = headers
        self._base_url = base_url

    @staticmethod
    def _merge_dicts(
        params1: dict[str, Any] | None, params2: dict[str, Any] | None
    ) -> dict[str, Any] | None:
        if params1 is None:
            params1 = {}
        merged_params = params1.copy()
        if params2 is not None:
            merged_params.update(params2)
        return merged_params

    def _prepare_params_headers(self, url: str, **kwargs) -> tuple[dict, dict, dict]:
        """Prepares the parameters and headers for the API request.

        Args:
            url (str): The URL of the request. For another host than the one of the service, the
                headers have no `Authorization`.
            **kwargs: Additional keyword arguments for the API request.

        Returns:
            Tuple[Dict,Dict,Dict]: A tuple containing the parameters, headers, and remaining
                keyword arguments.

        Raises:
            None

        """
        params = self._params
        if 'params' in kwargs:
            params = _APIRequest._merge_dicts(params, kwargs['params'])
            del kwargs['params']
        headers = self._headers
        if 'headers' in kwargs:
            headers = _APIRequest._merge_dicts(headers, kwargs['headers'])
            del kwargs['headers']
        if headers and (self._base_url is None or _origin(url) != _origin(self._base_url)):
            headers = {k: v for k, v in headers.items() if k.lower() != 'authorization'}
        return params, headers, kwargs

    def url_token(self, url: str, **kwargs) -> str:
        """Returns a provided base url with the Zenodo API token as a query string parameter.

        The address then holds the token: do not show it and do not share it. It is for old
        scripts. The requests of zen do not need it: they send the token in the header.

        Args:
            url (str): The URL to send the GET request to.
            **kwargs: Additional keyword arguments for the GET request.

        Returns:
            str: The URL with 'access_token=<token>' parameter in the query string.

        """
        params = self._params
        if self._token is not None:
            params = _APIRequest._merge_dicts(params, {'access_token': f'{self._token}'})
        return add_params(url, _APIRequest._merge_dicts(params, kwargs.get('params')))

    def get(self, url: str, **kwargs) -> Response:
        """Performs a GET request to the specified URL.

        Args:
            url (str): The URL to send the GET request to.
            **kwargs: Additional keyword arguments for the GET request.

        Returns:
            Response: The response object received from the GET request.

        Raises:
            APIResponseError: If the response status code indicates an error.

        """
        params, headers, kwargs = self._prepare_params_headers(url, **kwargs)
        response = send('GET', url, params=params, headers=headers, **kwargs)
        if response.status_code >= 400:
            raise APIResponseError(response)
        return response

    def post(self, url: str, **kwargs) -> Response:
        """Performs a POST request to the specified URL.

        Args:
            url (str): The URL to send the POST request to.
            **kwargs: Additional keyword arguments for the POST request.

        Returns:
            Response: The response object received from the POST request.

        Raises:
            APIResponseError: If the response status code indicates an error.

        """
        params, headers, kwargs = self._prepare_params_headers(url, **kwargs)
        response = send('POST', url, params=params, headers=headers, **kwargs)
        if response.status_code >= 400:
            raise APIResponseError(response)
        return response

    def put(self, url: str, **kwargs) -> Response:
        """Performs a PUT request to the specified URL.

        Args:
            url (str): The URL to send the PUT request to.
            **kwargs: Additional keyword arguments for the PUT request.

        Returns:
            Response: The response object received from the PUT request.

        Raises:
            APIResponseError: If the response status code indicates an error.

        """
        params, headers, kwargs = self._prepare_params_headers(url, **kwargs)
        response = send('PUT', url, params=params, headers=headers, **kwargs)
        if response.status_code >= 400:
            raise APIResponseError(response)
        return response

    def delete(self, url: str, **kwargs) -> Response:
        """Performs a DELETE request to the specified URL.

        Args:
            url (str): The URL to send the DELETE request to.
            **kwargs: Additional keyword arguments for the DELETE request.

        Returns:
            Response: The response object received from the DELETE request.

        Raises:
            APIResponseError: If the response status code indicates an error.

        """
        params, headers, kwargs = self._prepare_params_headers(url, **kwargs)
        response = send('DELETE', url, params=params, headers=headers, **kwargs)
        if response.status_code >= 400:
            raise APIResponseError(response)
        return response


class APIZenodo:
    """Interact with Zenodo API.

    This class provides methods to interact with various aspects of the Zenodo API, such as
    licenses, records, depositions, and more.

    Args:
        base_url (str): The base URL of the Zenodo API.
        token (Optional[str]=None): The access token for authorization.
        params (Optional[Dict[str,str]]=None): Additional params to be included in the
            API requests.
        headers (Optional[Dict[str,str]]=None): Additional headers to be included in the
            API requests.

    """

    def __init__(
        self,
        base_url: str,
        token: str | None = None,
        params: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        self.base_url = base_url.rstrip('/')
        self._req = _APIRequest(token, params, headers, self.base_url)

    def url_token(self, url: str, **kwargs) -> str:
        """Returns a provided base url with the Zenodo API token as a query string parameter.

        The address then holds the token: do not show it and do not share it. It is for old
        scripts. The requests of zen do not need it: they send the token in the header.

        Args:
            url (str): The URL to send the GET request to.
            **kwargs: Additional keyword arguments for the GET request.

        Returns:
            str: The URL with 'access_token=<token>' parameter in the query string.

        """
        return self._req.url_token(url, **kwargs)

    def list_licenses(self, query_args: dict[str, Any] | None = None, **kwargs) -> dict:
        """Retrieves a list of licenses entries.

        Args:
            query_args (Optional[Dict[str,Any]]=None): Additional query arguments for the API
                request.
            **kwargs: Additional keyword arguments for the API request.

        Returns:
            dict: The response JSON containing the list of licenses entries.

        Raises:
            TypeError: If the `query_args` parameter is not a dictionary.
            APIResponseError: If the response status code indicates an error during the API request.

        """
        if query_args is not None and not isinstance(query_args, dict):
            raise TypeError(
                'Invalid `query_args` parameter. Value must be `dict` but got '
                + f'`{type(query_args)}`.'
            )
        url = f"{self.base_url}/api/licenses"
        response = self._req.get(url, params=query_args, **kwargs)
        return _json(response)

    def retrieve_license(self, license_id: str, **kwargs) -> dict:
        """Retrieves a specific license entry from the Zenodo API.

        Args:
            license_id (str): The ID of the license to retrieve.
            **kwargs: Additional keyword arguments for the API request.

        Returns:
            dict: The response JSON containing the license entry information.

        Raises:
            APIResponseError: If the response status code indicates an error during the API request.

        """
        if isinstance(license_id, dict):
            license_id = license_id['id']
        # Zenodo has the list at /api/licenses, but no address there for one license
        url = f"{self.base_url}/api/vocabularies/licenses/{license_id}"
        response = self._req.get(url, **kwargs)
        return _json(response)

    def list_records(self, query_args: dict[str, Any] | None = None, **kwargs) -> dict:
        """Retrieves a list of records from the Zenodo API.

        Args:
            query_args (Optional[Dict[str,Any]]=None): Additional query arguments for the API
                request.
            **kwargs: Additional keyword arguments for the API request.

        Returns:
            dict: The response JSON containing the list of records.

        Raises:
            TypeError: If the query_args parameter is not a dictionary.
            APIResponseError: If the response status code indicates an error during the API request.
        """
        if query_args is not None and not isinstance(query_args, dict):
            raise TypeError(
                'Invalid `query_args` parameter. Value must be `dict` but got '
                + f'`{type(query_args)}` instead.'
            )
        url = f"{self.base_url}/api/records"
        response = self._req.get(url, params=query_args, **kwargs)
        return _json(response)

    def retrieve_record(self, record_id: int | dict, **kwargs) -> dict:
        """Retrieves a specific record from the Zenodo API.

        Args:
            record_id (Union[int,Dict]): The ID of the record to retrieve, or a dictionary
                containing the record information.
            **kwargs: Additional keyword arguments for the API request.

        Returns:
            dict: The response JSON containing the record information.

        Raises:
            APIResponseError: If the response status code indicates an error during the API request.
        """
        if isinstance(record_id, dict):
            record_id = record_id['id']
        url = f"{self.base_url}/api/records/{record_id}"
        response = self._req.get(url, **kwargs)
        return _json(response)

    def iter_pagination(
        self, data: dict[str, Any], limit: int | None = None, **kwargs
    ) -> Iterator[dict[str, Any]]:
        """Iterates over paginated data from the Zenodo API.

        Args:
            data (Dict[str,Any]): The initial page of data from the API response.
            limit (Optional[int]=None): The maximum number of pages to retrieve.
            **kwargs: Additional keyword arguments for the API request.

        Returns:
            Iterator[Dict[str,Any]]: An iterator that yields each page of data.

        Raises:
            APIResponseError: If the response status code indicates an error during the API request.
        """
        page = data
        yield page
        i = 0
        while 'links' in page and 'next' in page['links'] and (limit is None or i < limit):
            url = page['links']['next']
            response = self._req.get(url, **kwargs)
            page = _json(response)
            yield page
            i += 1

    def list_depositions(self, query_args: dict[str, Any] | None = None, **kwargs) -> dict:
        """Retrieves a list of depositions from the Zenodo API.

        Args:
            query_args (Optional[Dict[str,Any]]=None): Additional query arguments for the API
                request.
            **kwargs: Additional keyword arguments for the API request.

        Returns:
            dict: The response JSON containing the list of depositions.

        Raises:
            TypeError: If the query_args parameter is not a dictionary.
            APIResponseError: If the response status code indicates an error during the API request.
        """
        if query_args is not None and not isinstance(query_args, dict):
            raise TypeError(
                'Invalid `query_args` parameter. Value must be `dict` but got '
                + f'`{type(query_args)}` instead.'
            )
        url = f"{self.base_url}/api/deposit/depositions"
        response = self._req.get(url, params=query_args, **kwargs)
        return _json(response)

    def create_deposition(self, metadata: dict[str, Any] | None = None, **kwargs) -> dict:
        """Creates a new deposition on the Zenodo API.

        Args:
            metadata (Optional[Dict[str,Any]]=None): The metadata for the new deposition.
            **kwargs: Additional keyword arguments for the API request.

        Returns:
            dict: The response JSON containing the newly created deposition.

        Raises:
            ValueError: If the metadata parameter is not a dictionary.
            APIResponseError: If the response status code indicates an error during the API request.
        """
        if metadata is None:
            metadata = dict()
        if not isinstance(metadata, dict):
            raise TypeError(
                'Invalid `metadata` parameter. Value must be `dict` but got '
                + f'`{type(metadata)}` instead.'
            )
        if len(metadata) > 0 and 'metadata' not in metadata:
            metadata = dict(metadata=metadata)
        url = f"{self.base_url}/api/deposit/depositions"
        try:
            response = self._req.post(url, json=_thesis(metadata), **kwargs)
        except Exception as error:
            if can_be_done(error):
                logger.warning(
                    'No answer came when the deposition was created. An empty draft can be on the '
                    + 'service: look at your uploads on the website, and delete it there.'
                )
            raise
        return _json(response)

    def retrieve_deposition(self, deposition_id: int | dict, **kwargs) -> dict:
        """Retrieves a specific deposition from the Zenodo API.

        Args:
            deposition_id (Union[int,Dict]): The ID of the deposition to retrieve, or a dictionary
                containing the deposition information.
            **kwargs: Additional keyword arguments for the API request.

        Returns:
            dict: The response JSON containing the deposition information.

        Raises:
            APIResponseError: If the response status code indicates an error during the API request.

        """
        if isinstance(deposition_id, dict):
            deposition_id = deposition_id['id']
        if not isinstance(deposition_id, int):
            raise TypeError(
                'Invalid `deposition_id` parameter. Value must be `int` but got '
                + f'`{type(deposition_id)}`.'
            )
        url = f"{self.base_url}/api/deposit/depositions/{deposition_id}"
        response = self._req.get(url, **kwargs)
        return _json(response)

    def update_deposition(
        self, deposition_id: int | dict, metadata: dict[str, Any], **kwargs
    ) -> dict:
        """Updates a specific deposition on the Zenodo API.

        Args:
            deposition_id (Union[int,Dict]): The ID of the deposition to update, or a dictionary
                containing the deposition information.
            metadata (Dict[str,Any]): The updated metadata for the deposition.
            **kwargs: Additional keyword arguments for the API request.

        Returns:
            dict: The response JSON containing the updated deposition.

        Raises:
            ValueError: If the metadata parameter is not a dictionary.
            APIResponseError: If the response status code indicates an error during the API request.

        """
        if isinstance(deposition_id, dict):
            deposition_id = deposition_id['id']
        if not isinstance(metadata, dict):
            raise TypeError(
                'Invalid `metadata` parameter. Value must be `dict` but got '
                + f'`{type(metadata)}` instead.'
            )
        if 'metadata' not in metadata:
            metadata = dict(metadata=metadata)
        url = f"{self.base_url}/api/deposit/depositions/{deposition_id}"
        response = self._req.put(url, json=_thesis(metadata), **kwargs)
        return _json(response)

    def delete_deposition(self, deposition_id: int | dict, **kwargs) -> None:
        """Deletes a specific deposition from the Zenodo API.

        Args:
            deposition_id (Union[int,Dict]): The ID of the deposition to delete, or a dictionary
                containing the deposition information.
            **kwargs: Additional keyword arguments for the API request.

        Returns:
            None

        Raises:
            APIResponseError: If the response status code indicates an error during the API request.

        """
        if isinstance(deposition_id, dict):
            deposition_id = deposition_id['id']
        url = f"{self.base_url}/api/deposit/depositions/{deposition_id}"
        self._req.delete(url, **kwargs)

    def get_deposition_bucket(self, deposition_id: int | dict) -> str:
        """Retrieves the bucket URL for a specific deposition on the Zenodo API.

        Args:
            deposition_id (Union[int,Dict]): The ID of the deposition, or a dictionary containing
                the deposition information.

        Returns:
            str: The URL of the deposition's bucket.

        Raises:
            APIResponseError: If the response status code indicates an error during the API request.

        """
        if (
            not isinstance(deposition_id, dict)
            or 'links' not in deposition_id
            or 'bucket' not in deposition_id['links']
        ):
            deposition_id = self.retrieve_deposition(deposition_id)
        return deposition_id['links']['bucket']

    def list_deposition_files(self, deposition_id: int | dict, **kwargs) -> dict:
        """Retrieves a list of files for a specific deposition from the Zenodo API.

        Args:
            deposition_id (Union[int,Dict]): The ID of the deposition, or a dictionary containing
                the deposition information.
            **kwargs: Additional keyword arguments for the API request.

        Returns:
            dict: The response JSON containing the list of files.

        Raises:
            APIResponseError: If the response status code indicates an error during the API request.

        """
        if isinstance(deposition_id, dict):
            deposition_id = deposition_id['id']
        url = f"{self.base_url}/api/deposit/depositions/{deposition_id}/files"
        response = self._req.get(url, **kwargs)
        return _json(response)

    def publish_deposition(self, deposition_id: int | dict, **kwargs) -> dict:
        """Publishes a specific deposition on the Zenodo API.

        Args:
            deposition_id (Union[int,Dict]): The ID of the deposition to publish, or a dictionary
                containing the deposition information.
            **kwargs: Additional keyword arguments for the API request.

        Returns:
            dict: The response JSON containing the published deposition.

        Raises:
            APIResponseError: If the response status code indicates an error during the API request.

        """
        if isinstance(deposition_id, dict):
            deposition_id = deposition_id['id']
        url = f"{self.base_url}/api/deposit/depositions/{deposition_id}/actions/publish"
        response = self._req.post(url, **kwargs)
        return _json(response)

    def edit_deposition(self, deposition_id: int | dict, **kwargs) -> dict:
        """Sets a specific deposition to the "edit" state on the Zenodo API.

        Args:
            deposition_id (Union[int,Dict]): The ID of the deposition to set to "edit", or a
                dictionary containing the deposition information.
            **kwargs: Additional keyword arguments for the API request.

        Returns:
            dict: The response JSON containing the edited deposition.

        Raises:
            APIResponseError: If the response status code indicates an error during the API request.

        """
        if isinstance(deposition_id, dict):
            deposition_id = deposition_id['id']
        url = f"{self.base_url}/api/deposit/depositions/{deposition_id}/actions/edit"
        response = self._req.post(url, **kwargs)
        return _json(response)

    def discard_deposition(self, deposition_id: int | dict, **kwargs) -> dict:
        """Discards changes of a specific deposition on the Zenodo API.

        Args:
            deposition_id (Union[int,Dict]): The ID of the deposition to discard changes, or a
                dictionary containing the deposition information.
            **kwargs: Additional keyword arguments for the API request.

        Returns:
            dict: The response JSON containing the deposition with the discarded changes.

        Raises:
            APIResponseError: If the response status code indicates an error during the API request.

        """
        if isinstance(deposition_id, dict):
            deposition_id = deposition_id['id']
        url = f"{self.base_url}/api/deposit/depositions/{deposition_id}/actions/discard"
        response = self._req.post(url, **kwargs)
        return _json(response)

    def new_version_deposition(self, deposition_id: int | dict, **kwargs) -> dict:
        """Creates a new version of a specific deposition on the Zenodo API. Unlike Zenodo API, this
        function returns the new version of the deposition.

        Args:
            deposition_id (Union[int,Dict]): The ID of the deposition to create a new version of, or
                a dictionary containing the deposition information.
            **kwargs: Additional keyword arguments for the API request.

        Returns:
            dict: The response JSON containing the newly created version of the deposition.

        Raises:
            APIResponseError: If the response status code indicates an error during the API request.

        """
        if isinstance(deposition_id, dict):
            deposition_id = deposition_id['id']
        url = f"{self.base_url}/api/deposit/depositions/{deposition_id}/actions/newversion"
        response = _json(self._req.post(url, **kwargs))
        last_draft_url = response['links']['latest_draft']
        response = self._req.get(last_draft_url, **kwargs)
        return _json(response)

    def create_deposition_file(
        self,
        deposition_id: int | dict,
        filename: str,
        bucket_filename: str | None = None,
        progress: bool = True,
        **kwargs,
    ) -> dict:
        """Creates a new file for a specific deposition on the Zenodo API.

        Args:
            deposition_id (Union[int,Dict]): The ID of the deposition to create the file for, or a
                dictionary containing the deposition information.
            filename (str): The local file path of the file to upload.
            bucket_filename (str or None): The desired filename for the file in the deposition's
                bucket.
            progress (bool): Show a progress bar to track the upload?
            **kwargs: Additional keyword arguments for the API request.

        Returns:
            dict: The response JSON containing the newly created file.

        Raises:
            ValueError: If the specified file does not exist.
            APIResponseError: If the response status code indicates an error during the API request.

        """
        if not os.path.isfile(filename):
            raise ValueError(f"File '{filename}' does not exist")
        bucket_url = self.get_deposition_bucket(deposition_id)
        if bucket_filename is None:
            bucket_filename = os.path.basename(filename)
        url = f"{bucket_url}/{quote(bucket_filename)}"
        with FileReader(filename, progress=progress) as reader:
            # An empty body has no length to announce, so it is sent as plain bytes
            response = self._req.put(url, data=reader if len(reader) > 0 else b'', **kwargs)
        return _json(response)

    def sort_deposition_files(
        self, deposition_id: int | dict, file_id_list: list[str | dict], **kwargs
    ) -> dict:
        """Sorts the files of a specific deposition on the Zenodo API.

        Args:
            deposition_id (Union[int,Dict]): The ID of the deposition to sort the files for, or a
                dictionary containing the deposition information.
            file_id_list (list): The list of file IDs in the desired order.
            **kwargs: Additional keyword arguments for the API request.

        Returns:
            dict: The response JSON containing the sorted deposition files.

        Raises:
            ValueError: If the file_id_list parameter is not a list.
            APIResponseError: If the response status code indicates an error during the API request.

        """
        if not isinstance(file_id_list, list):
            raise ValueError('Invalid file_id_list parameter: value should be a list')
        if isinstance(deposition_id, dict):
            deposition_id = deposition_id['id']
        file_id_list = [{'id': v['id']} for v in file_id_list]
        url = f"{self.base_url}/api/deposit/depositions/{deposition_id}/files"
        response = self._req.put(url, json=file_id_list, **kwargs)
        return _json(response)

    def retrieve_deposition_file(self, file_id: str | dict, **kwargs) -> dict:
        """Retrieves a specific file of a deposition from the Zenodo API.

        Args:
            file_id (Union[str,Dict]): The ID of the file to retrieve, or a dictionary containing
                the file information.
            **kwargs: Additional keyword arguments for the API request.

        Returns:
            dict: The response JSON containing the file information.

        Raises:
            APIResponseError: If the response status code indicates an error during the API
                request.

        """
        if isinstance(file_id, dict):
            file_id = file_id['links']['self']
        response = self._req.get(file_id, **kwargs)
        return _json(response)

    def delete_deposition_file(self, file_id: str | dict, **kwargs) -> None:
        """Deletes a specific file of a deposition from the Zenodo API.

        Args:
            file_id (Union[str,Dict]): The ID of the file to delete, or a dictionary containing the
                file information.
            **kwargs: Additional keyword arguments for the API request.

        Returns:
            None

        Raises:
            APIResponseError: If the response status code indicates an error during the
                API request.

        """
        if isinstance(file_id, dict):
            file_id = file_id['links']['self']
        self._req.delete(file_id, **kwargs)

    def checksum_deposition_file(self, file_id: str | dict, **kwargs) -> str:
        """Retrieves the checksum of a specific file of a deposition from the Zenodo API.

        Args:
            file_id (Union[str,Dict]): The ID of the file to retrieve the checksum for, or a
                dictionary containing the file information.
            **kwargs: Additional keyword arguments for the API request.

        Returns:
            str: The checksum of the file.

        Raises:
            APIResponseError: If the response status code indicates an error during the
                API request.

        """
        if not isinstance(file_id, dict) or 'checksum' not in file_id:
            file_id = self.retrieve_deposition_file(file_id, **kwargs)
        if file_id['checksum'].startswith('md5:'):
            return file_id['checksum'][4:]
        return file_id['checksum']

    @property
    def request(self) -> _APIRequest:
        return self._req


class Depositions:
    """Managing depositions on the Zenodo API.

    The Depositions class simplifies interactions with the Zenodo API. It is utilized to give
    an intuitive way to explore Zenodo API depositions, making it easier to retrieve, filter,
    and work with deposition data.

    It is used by the Zenodo class to perform various Zenodo API operations, such as listing
    depositions, retrieving specific depositions, and facilitating advanced searches based on
    different criteria.

    Args:
        api (Zenodo): The Zenodo instance used to interact with Zenodo API.

    Examples:

        1. Accessing the instance of the Deposition class:

        >>> from zen import Zenodo
        >>> zen = Zenodo(url=Zenodo.sandbox_url, token='your_api_token')
        >>> zen.depositions  # Instance of class Depositions

        2. Retrieving a list of depositions that match a specific query:

        >>> zen.depositions.list(q="title:(My title)", sort="bestmatch", size=10)

        3. Creating a new deposition on Zenodo:

        >>> new_dep = zen.depositions.create()  # Empty metadata

        4. Retrieving an existing Zenodo deposition by ID:

        >>> existing_dep = zen.depositions.retrieve(new_dep.id)
        >>> new_dep.discard()  # Cancel deposition creation

    """

    status_options = ['draft', 'published']

    sort_options = ['bestmatch', '-bestmatch', 'mostrecent', '-mostrecent']

    def __init__(self, api: Zenodo) -> None:
        self._api = api

    def list(
        self,
        q: str | None = None,
        status: str | None = None,
        sort: str | None = None,
        size: int | None = None,
        all_versions: bool | None = None,
    ) -> builtins.list[Deposition]:
        """Retrieve a list of depositions from Zenodo.

        This method searches depositions associated with current Zenodo account (determined by
        the Zenodo token). It provides a streamlined way to query and filter depositions based
        on specific criteria, including search terms, status, sorting options, and the maximum
        number of depositions to retrieve.

        Args:
            q (Optional[str]=None): The Elasticsearch query to filter the depositions.
            status (Optional[str]=None): The status of the depositions to filter. See
                `status_options` attribute for supported options.
            sort (Optional[str]=None): The field to sort the depositions by. See `sort_options`
                attribute for supported options.
            size (Optional[int]=None): The number of depositions in each page. All the pages are
                read, so the list has every deposition that matches.
            all_versions (Optional[bool]=None): Whether to include all versions of the
                depositions.

        Returns:
            List[Deposition]: A list of Deposition objects representing the retrieved depositions.

        """
        if status is not None and status not in Depositions.status_options:
            raise ValueError(
                'Invalid `status` parameter. Please, see `Depositions.status_options` '
                + 'attribute for supported options.'
            )
        if sort is not None and sort not in Depositions.sort_options:
            raise ValueError(
                'Invalid `sort` parameter. Please, see `Depositions.sort_options` '
                + 'attribute for supported options.'
            )
        # Builds the query
        query = dict(q=q, status=status, sort=sort, size=size, all_versions=all_versions)
        query = {k: v for k, v in query.items() if v is not None}
        # Prepare for pagination
        items = []
        page_results = self._api.api.list_depositions(query)
        while len(page_results) > 0:
            items.extend(page_results)
            if 'page' not in query:
                query['page'] = 1
            query.update(dict(page=query['page'] + 1))
            page_results = self._api.api.list_depositions(query)
        return [Deposition(self._api, item) for item in items]

    def create(self, metadata: Metadata | dict[str, Any] | None = None) -> Deposition:
        """Creates a new deposition on the Zenodo API.

        Args:
            metadata (Optional[Union[MetaGeneric,Dict[str,Any]]]=None): The metadata for the
                new deposition.

        Returns:
            Deposition: A Deposition object representing the newly created deposition.

        """
        if isinstance(metadata, Metadata):
            metadata = metadata.render()
        data = self._api.api.create_deposition(metadata)
        return Deposition(self._api, data)

    def retrieve(self, deposition: Deposition | dict[str, Any] | int) -> Deposition:
        """Retrieves a specific deposition from the Zenodo API.

        Args:
            deposition (Union[Deposition,Dict[str,Any],int]): The ID of the deposition to
                retrieve, or a dictionary containing the deposition information.

        Returns:
            Deposition: A Deposition object representing the retrieved deposition.

        """
        if isinstance(deposition, Deposition):
            deposition = deposition.id
        data = self._api.api.retrieve_deposition(deposition)
        return Deposition(self._api, data)


class License(dict):
    def __init__(self, data: dict[str, Any]) -> None:
        super().__init__(data)

    def __repr__(self) -> str:
        return str(self['id'])


class _PagedData:
    def __init__(
        self,
        page: dict[str, Any],
        api: Zenodo,
        size: int | None = None,
        page_number: int | None = None,
    ) -> None:
        self._start_page = page
        self._api = api
        self._pages_iter: Iterator[dict[str, Any]] = None
        self._page: dict[str, Any] = None
        self._num_pages = 0
        self.first_page()
        if len(self) > 0:
            if 'next' in self.links:
                size = len(self)
            elif page_number is not None and page_number > 1:
                # The last page can have fewer items than the ones before it
                size = (self.total - len(self)) // (page_number - 1)
            self._num_pages = -(-self.total // max(size or 0, len(self)))

    def __repr__(self) -> str:
        items = [item['id'] for item in self.data['hits']['hits']]
        return str(dict(total=self.total, items=items))

    def __len__(self):
        return len(self.data['hits']['hits'])

    def __getitem__(self, key: int) -> dict[str, Any]:
        return self._item(self.data['hits']['hits'][key])

    def __iter__(self) -> Iterator[dict[str, Any]]:
        for license in self.data['hits']['hits']:
            yield self._item(license)

    def _item(self, item: dict[str, Any]) -> dict[str, Any]:
        return item

    def first_page(self) -> Self:
        self._pages_iter = self._api.api.iter_pagination(self._start_page)
        self._page = next(self._pages_iter)
        return self

    def next_page(self) -> Self:
        if self._pages_iter is None:
            self._pages_iter = self._api.api.iter_pagination(self._start_page)
        self._page = next(self._pages_iter)
        return self

    @property
    def data(self) -> dict[str, Any]:
        if self._page is None:
            self.next_page()
        return self._page

    @property
    def total(self) -> int:
        return self.data['hits']['total']

    @property
    def links(self) -> dict[str, str]:
        return self.data['links']

    @property
    def pages(self) -> Iterator[dict[str, Any]]:
        yield self.first_page()
        for page in self._pages_iter:
            self._page = page
            yield self

    @property
    def num_pages(self) -> int:
        return self._num_pages


class LicensesPage(_PagedData):
    def __init__(
        self,
        page: dict[str, Any],
        api: Zenodo,
        size: int | None = None,
        page_number: int | None = None,
    ) -> None:
        super().__init__(page, api, size, page_number)

    def _item(self, item: dict[str, Any]) -> License:
        return License(item)


class Licenses:
    """Interacting with licenses on the Zenodo API.

    The Licenses class implements the `licenses` endpoint of the Zenodo API. This class is
    used by the `Zenodo` class to perform license queries on Zenodo API.

    Args:
        api (Zenodo): The Zenodo instance used to interact with Zenodo API.

    Examples:

        1. Accessing the instance of the Licenses class:

        >>> from zen import Zenodo
        >>> zen = Zenodo(url=Zenodo.sandbox_url, token='your_api_token')
        >>> zen.licenses  # Instance of class Licenses

        2. Retrieving a list of licenses that match a specific query:

        >>> zen.licenses.list(q='cc', size=25, page=2)

        3. Retrieving a Zenodo license:

        >>> zen.licenses.retrieve('cc0-1.0')

    """

    def __init__(self, api: Zenodo) -> None:
        self._api = api

    def list(
        self, q: str | None = None, page: int | None = None, size: int | None = None
    ) -> LicensesPage:
        """Retrieve a list of licenses from Zenodo.

        This method searches licenses registered in Zenodo. It provides a streamlined way to
        query and filter licenses based on specific criteria, including search terms, and the
        maximum number of licenses per page, and the page number to retrieve.

        Args:
            q (Optional[str]=None): The Elasticsearch query to filter the licenses.
            page (Optional[int]=None): The page number of pagination.
            size (Optional[int]=None): The maximum number of licenses to retrieve per page.

        Returns:
            LicensesPage: The first page of the licenses list.

        """
        # Builds the query
        query = dict(q=q, page=page, size=size)
        query = {k: v for k, v in query.items() if v is not None}
        # Prepare for pagination
        page_results = self._api.api.list_licenses(query)
        return LicensesPage(page_results, self._api, size, page)

    def retrieve(self, license: dict[str, Any] | int) -> License:
        """Retrieves a specific license from the Zenodo API.

        Args:
            license (Union[Dict[str,Any],str]): The ID of the license to retrieve, or a
                dictionary with the license information, which has the key `id`.

        Returns:
            License: A License object representing the retrieved license.

        """
        if isinstance(license, dict):
            license = license['id']
        data = self._api.api.retrieve_license(license)
        return License(data)


class Zenodo(InvenioRDM):
    """Interact with the Zenodo API.

    The `Zenodo` class provides a Python interface for interacting with the Zenodo API, allowing
    the user to create and manage depositions, access records, and retrieve license information.
    The class organization resembles the API endpoints, making it easy to work with various Zenodo
    functionalities:

    - `depositions` property: Access the depositions endpoint. This is represented by `Depositions`
      class. Using this instance, users can manage depositions, create new ones, and retrieve
      existing ones.
    - `records` property: Retrieve detailed information about Zenodo records, making it easy to
      access, update, and manipulate metadata and content of records.
    - `licenses` property: Access information about licenses available on Zenodo vocabulary.

    Zenodo runs on InvenioRDM, so this class also has the methods of `InvenioRDM`, such as
    `create_draft()` and `get_record()`. They use the current API of Zenodo. The `depositions`
    property uses the old one.

    Args:
        url (str): The base URL of the Zenodo API.
        token (Optional[str]=None): The access token for making authenticated requests to the
            Zenodo API.
        headers (Optional[Dict[str,str]]=None): Additional headers to include in API requests.

    Examples:
        You can use the `Zenodo` class to interact with the Zenodo API:

        1. Initialize `Zenodo` with your access token:

        >>> zen = Zenodo(url=Zenodo.sandbox_url, token='your_access_token')

        2. Access the `depositions` endpoint to list depositions:

        >>> deposition_list = zen.depositions.list(status='published')

    """

    url = 'https://zenodo.org'
    sandbox_url = 'https://sandbox.zenodo.org'
    publisher = 'Zenodo'
    max_storage_size = int(5e10)
    max_deposition_files = 100

    def __init__(
        self,
        url: str = 'https://zenodo.org',
        token: str | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        if not isinstance(url, str):
            raise TypeError(
                'Invalid `url` parameter. Expecting a `str` but got a ' + f'{type(url)} instead.'
            )
        if token is not None and not isinstance(token, str):
            raise TypeError(
                'Invalid `token` parameter. Expecting a `str` but got a '
                + f'{type(token)} instead.'
            )
        if headers is not None and not isinstance(headers, dict):
            raise TypeError(
                'Invalid `headers` parameter. Expecting a `dict` but got a '
                + f'{type(headers)} instead.'
            )
        super().__init__(url, token, headers=headers)
        self._api = APIZenodo(url, token, headers=headers)
        self._depositions = Depositions(self)
        self._records = None
        self._licenses = Licenses(self)

    @property
    def api(self) -> APIZenodo:
        """The internal API object."""
        return self._api

    @property
    def depositions(self) -> Depositions:
        """The depositions endpoint, of the old API. Use `create_draft()` and `get_draft()`."""
        deprecated('zen.depositions', 'zen.create_draft(), zen.get_draft() or zen.get_record()')
        return self._depositions

    @property
    def records(self):
        """The records endpoint, of the old API. Use `get_record()` and `search_records()`."""
        deprecated('zen.records', 'zen.get_record() or zen.search_records()')
        return self._records

    @property
    def licenses(self):
        """The licenses endpoint, of the old API. Use `vocabulary('licenses')`."""
        deprecated('zen.licenses', "zen.vocabulary('licenses')")
        return self._licenses
