"""
This module provides a convenient way to programmatically work with Zenodo, facilitating the
publication and management of research data on this platform. Researchers can create datasets,
associate local files, upload data to Zenodo, and keep the dataset metadata up-to-date, all
using Python code. This can streamline the process of sharing research data and integrating
it with Zenodo's services.

Examples:
    Make sure to run the examples in Zenodo's sandbox::

        # Import Dataset and Zenodo classes
        from zen import LocalFiles, Zenodo

        # Add local files to the dataset
        local_file_paths = ['examples/file1.csv', 'examples/file2.csv']
        ds = LocalFiles(local_file_paths, dataset_path='examples/dataset.json')

        # Setup a Zenodo deposition for the dataset. If there is no deposition
        # associated with dataset, creates a new one. You can also pass an existing
        # deposition to associate with your local files dataset.
        # Replace `token` by your actual access token.
        zen = Zenodo(url=Zenodo.sandbox_url, token='your_access_token')
        ds.set_deposition(api=zen, create_if_not_exists=True)
        ds.save()

        # The LocalFiles object is a container for local files
        len(ds)  # Number of files in the dataset
        ds.storage_size
        ds.filenames  # Show the list of file names
        ds[0]  # Access the first local file in the dataset

        # Accessing the deposition associated with your local files
        dep = ds.deposition
        dep.data  # Dictionary representing Zenodo Deposition raw data
        dep.id  # Deposition ID
        dep.files  # DepositionFiles class to interact with remote files
        dep.metadata  # Metadata class to interact with deposition metadata

        # Upload the local files not already uploaded to Zenodo
        ds.upload()

        # To open the dataset in a later Python session, use `from_file()` method
        ds = LocalFiles.from_file('examples/dataset.json')

        # If some local files has been changed, `upload()` method will detect it.
        # It uploads just those local files not updated in Zenodo.
        # Calling `set_deposition()` method again just retrieves the existing deposition
        # already linked to the current dataset from Zenodo.
        ds.set_deposition(api=zen)
        ds.upload()

        # Adding additional files to the dataset
        new_local_file_paths = ['./examples/file3.csv']
        ds.add(new_local_file_paths)

        # Save to persist changes in local dataset
        ds.save()

        # Interacting with files in Zenodo
        dep.files  # Access API endpoints to interact with files
        dep.files.create('./examples/file3.csv')  # Upload a new file
        # The above code does not produce any side effect in ds dataset
        dep.refresh()  # Refresh deposition object to reflect Zenodo files

        # Lists all modified local files or not uploaded to Zenodo deposition
        [f for f in ds if f not in dep]

        # Lists all files in Zenodo deposition not present in the local dataset
        [f for f in dep if f not in ds]

        # Upload only new/modified files to Zenodo deposition
        ds.upload()
        dep.refresh()  # A file that is sent again has another id

        # Delete a file from Zenodo deposition
        # This does not affect the local files dataset
        dep.files[2].delete()
        dep.refresh()

        # Update the deposition metadata
        dep.metadata.upload_type = 'dataset'
        dep.metadata.title = 'My title'
        dep.metadata.description = 'My description'
        dep.metadata.creators.clear()
        dep.metadata.creators.add('Doe, John', 'Zenodo')
        dep.metadata.license = 'cc-by-4.0'
        dep.update()

        # Publish the deposition
        # After publication, you cannot add, remove, or update any files
        dep.publish()
        # Open the published deposition to edit its metadata, and discard the edition
        # If a deposition was never published, `discard()` deletes it from Zenodo
        dep.edit()
        dep.discard()
        # Create a new version of the deposition to add more files
        dep.new_version()


Note:
    - Before using this submodule, make sure you have a valid Zenodo account and access token.
    - Always refer to the Zenodo API documentation for detailed information about available
      endpoints and parameters.
    - For more information, visit: https://developers.zenodo.org/

"""

from __future__ import annotations

import builtins
import json
import os
import random
import re
import time
import warnings
from collections.abc import Callable, Iterator
from copy import copy, deepcopy
from datetime import datetime
from typing import Any, Protocol, Self
from urllib.parse import unquote

from . import utils as __utils__
from .errors import UploadError, is_transient
from .http import content_chunks, identity, read_chunks, read_headers
from .metadata import Metadata


def _record_name(url: str) -> str | None:
    """The name in a link to the content of a file of a record, '.../files/<name>/content'."""
    found = re.search(r'/files/([^/?#]+)/content(?:[?#]|$)', url)
    return unquote(found.group(1)) if found else None


def _url_name(url: str) -> str | None:
    """The name of a file at a URL: what is after the last '/' and before '?' or '#', decoded."""
    return _record_name(url) or unquote(re.split('[?#]', os.path.basename(url))[0]) or None


class DepositionClient(Protocol):
    """What a dataset or a deposition needs from its client. `Zenodo` is one."""

    @property
    def api(self) -> Any:
        """The calls of the deposition API."""

    @property
    def depositions(self) -> Any:
        """Creates and retrieves depositions."""


class BaseFile(dict):
    """Base Class for Representing Files with Associated Metadata.

    This class represents a file, whether it's local or remote, and includes associated metadata.
    It serves as the foundation for the LocalFile and ZenodoFile classes.

    The `BaseFile` class is designed to encapsulate file-related information and metadata. It can
    be instantiated with either a dictionary representing file information or a file path as a
    string. When given a file path, it automatically extracts the filename and creates download
    links. For dictionary input, the required 'filename' and 'links' entries must be present.

    Subclasses of `BaseFile` provide specific functionality for handling local and remote files.

    Args:
        file (Union[Dict[str,Any],str]): The dictionary representing a file or a file path.

    """

    def __init__(self, file: dict[str, Any] | str) -> None:
        if isinstance(file, str):
            if len(file) == 0:
                raise ValueError("Invalid file parameter. Value can't be empty.")
            name = _record_name(file) if file.startswith(__utils__.valid_schemas) else None
            data = dict(
                filename=name or os.path.basename(file),
                links=dict(download=copy(file)),
                properties=dict(),
            )
        elif isinstance(file, dict):
            data = deepcopy(file)
            if 'filename' not in data:
                raise ValueError("Invalid file parameter. Value must have entry 'filename'.")
            if 'links' not in data:
                raise ValueError("Invalid file parameter. Value must have entry 'links'.")
        else:
            raise TypeError(
                'Invalid `file` parameter. Expecting a `str` but got a '
                + f'`{type(file)}` instead.'
            )
        super().__init__(**data)

    @property
    def filename(self) -> str:
        """The base name of the file."""
        if 'filename' not in self:
            raise ValueError("File has not a 'filename' attribute.")
        return self['filename']

    @property
    def links(self) -> dict[str, dict[str, str]]:
        """Links to various aspects of the file, such as download links."""
        if 'links' not in self:
            raise ValueError("File has not a 'links' attribute.")
        return self['links']

    @property
    def url(self) -> str:
        """The URL to access the file data."""
        if 'download' not in self.links:
            raise ValueError("File has not a 'links.download' attribute.")
        return self.links['download']

    @property
    def checksum(self) -> str | None:
        """The checksum value of the file, if available."""
        if 'checksum' in self:
            return self['checksum']

    @property
    def filesize(self) -> int | None:
        """The size of the file in bytes."""
        if 'filesize' in self:
            return self['filesize']

    @property
    def filedate(self) -> str | None:
        """The last modification date of the file."""
        if 'filedate' in self:
            return self['filedate']

    @property
    def is_local(self) -> bool:
        """Indicates whether the file is stored locally (on the user's machine)."""
        return os.path.isfile(self.url)

    @property
    def is_remote(self) -> bool:
        """Indicates whether the file is stored remotely (accessible via a URL).

        The supported URL schemas are defined in `utils.valid_schemas` variable.
        """
        return self.url.startswith(__utils__.valid_schemas)


class LocalFile(BaseFile):
    """Represents a local file within a Dataset.

    This class represents a local file that is part of a dataset. It extends the functionality of
    the `BaseFile` class to provide methods for updating file metadata, uploading the file to a
    Zenodo deposition, and managing local files.

    The `LocalFile` class is specifically designed to represent and manage local files within a
    dataset. It inherits the core functionality from the `BaseFile` class and can be instantiated
    with either a dictionary representing file information or a file path as a string.

    Args:
        file (Union[Dict[str,Any], str]): The file information or file path. If the last component
            of the provided path (i.e. the basename of the path) identifies the file uniquely, the
            path can be passed as a path string, otherwise the file have to be passed as a
            dictionary.

    Example:

        >>> from zen.dataset import LocalFile
        >>> local_file = LocalFile('examples/file1.csv')
        >>> local_file.update_metadata()  # Get the file date and size
        >>> print(local_file.filename)
        file1.csv


    """

    def __init__(self, file: dict[str, Any] | str) -> None:
        super().__init__(file)

    def update(self, other: LocalFile) -> None:
        """Update current file metadata with metadata from other file.

        Args:
            other (LocalFile): The file from which values will be taken to merge.

        Raises:
            ValueError: if merging files have not the same filename

        """
        if self.filename != other.filename:
            raise ValueError('Invalid file merge. Files must have the same filename.')
        url = other.links.get('download')
        old, new = self._told(), other._told()
        if url != self.links.get('download'):
            # At another address, only the same size and date tell the same content
            if None in (new['size'], new['date']) or not __utils__.same_content(old, new):
                self._move(url)
        if other.checksum is not None:
            # Its size and date come with it, and not the ones that were here
            for key in ('filesize', 'filedate', 'etag'):
                self.pop(key, None)
        else:
            old = self._told()
            differs = any(None not in (old[key], new[key]) and old[key] != new[key] for key in new)
            dated = new['date'] is not None or new['etag'] is not None
            if differs or (dated and not __utils__.same_content(old, new)):
                self.pop('checksum', None)
        super().update(other)

    def _told(self) -> dict[str, Any]:
        """What tells if the content of the file changed."""
        return {'size': self.filesize, 'date': self.filedate, 'etag': self.get('etag')}

    def _move(self, url: str | None) -> None:
        """Gives the file another address. The size, the date and the checksum are of the address
        before: they are kept apart, and come back with it."""
        keys = ('filesize', 'filedate', 'etag', 'checksum')
        before = self.pop('before', None)
        now = {key: self.pop(key) for key in keys if key in self}
        if before is not None and before['url'] == url:
            super().update({key: before[key] for key in keys if key in before})
        elif before is not None and 'checksum' not in now:
            self['before'] = before
        if 'checksum' in now:
            self['before'] = {'url': self.links.get('download'), **now}
        self.links['download'] = url

    def update_metadata(self) -> None:
        """Update the current file metadata.

        Retrieves and updates the file's metadata, such as size and modification date.
        It automatically detects whether the file is stored locally or accessible remotely via URL.
        If file size or file last modification date change, the checksum is erased and a new
        one will be recomputed during upload. For a file at a URL whose server gives no date and no
        ETag, the checksum is always erased, so the file is downloaded to see if it changed.

        Raises:
            ValueError: if the file is not accessible.

        """
        if not self.is_local and not self.is_remote:
            raise ValueError(f"Invalid file value. File '{self['filename']}' is invalid.")
        if self.is_local:
            filesize = os.path.getsize(self.url)
            filedate = datetime.fromtimestamp(os.path.getmtime(self.url)).isoformat()
        etag = None
        if self.is_remote:
            filesize = None
            filedate = None
            headers = read_headers(self.url)
            etag = headers.get('ETag')
            content_length = headers.get('Content-Length')
            if content_length:
                filesize = int(content_length)
            last_modified = headers.get('Last-Modified')
            if last_modified:
                filedate = datetime.strptime(last_modified, '%a, %d %b %Y %H:%M:%S %Z').isoformat()
        new = {'size': filesize, 'date': filedate, 'etag': etag}
        if not __utils__.same_content(self._told(), new):
            self.pop('checksum', None)
        for key, value in (('filesize', filesize), ('filedate', filedate), ('etag', etag)):
            if value is not None:
                self[key] = value

    def _name_to_send(self) -> str:
        """The name of the file in a deposition."""
        own = name = self.filename
        if self.is_remote:
            of_url = _url_name(self.url)
            if own == os.path.basename(self.url) or _url_name(own) == of_url:
                name = of_url or own
            elif f'/{own}' in self.url:  # The name came from the URL, which has now a suffix
                name = _url_name(own) or own
        for text in (own, name):
            if os.path.basename(text) != text:
                raise ValueError(
                    f"The name '{text}' has a folder, and the old API takes no '/' in a name. Give "
                    + 'the file a `filename` with no folder.'
                )
        return name

    def upload(
        self,
        deposition: Deposition,
        progress: bool = True,
        force: bool = False,
        max_retries: int | None = None,
        min_delay: float | None = None,
        max_delay: float | None = None,
    ) -> Self:
        """Uploads the local file to a Zenodo deposition.

        Uploads the local file to a Zenodo deposition, updating its metadata in the process. If the
        file is remote, it will be temporarily downloaded for uploading. The checksum is calculated
        before upload, and the file's metadata is updated accordingly. If parameter `force` is
        `False`, this method will not upload if the file is already present in the deposition with
        the same checksum.

        Args:
            deposition (Deposition): The deposition to where upload the file.
            progress (bool=True): Whether to display a progress bar. Defaults to True.
            force (bool=False): Should the file be uploaded regardless it already been uploaded?
            max_retries (Optional[int]=None): Maximum number of tries if the upload fails.
              Defaults to the option `upload.max_tries`.
            min_delay (Optional[float]=None): Minimum delay in seconds between tries.
              Defaults to the option `upload.min_delay`.
            max_delay (Optional[float]=None): Maximum delay in seconds between tries.
              Defaults to the option `upload.max_delay`.

        Returns:
            LocalFile: The uploaded file with its updated metadata.

        """
        if not isinstance(deposition, Deposition):
            raise TypeError(
                'Invalid `deposition` parameter. Expecting a `Deposition` but got a '
                + f'`{type(deposition)}` instead.'
            )
        url = self.url
        name = self._name_to_send()
        # The rules are read once, so a change of the options does not reach an upload that runs
        max_retries, min_delay, max_delay = __utils__.upload_rules(
            max_retries, min_delay, max_delay
        )
        tempfile = None
        try:
            self.update_metadata()
            if progress:
                print(f'Processing: {url}')
            if self.is_remote and self.checksum is None:
                tempfile = __utils__.temp_path(name)
                url = __utils__.download_file(url, tempfile)
            if self.checksum is None:
                # checksum is erased whenever self.update_metadata() is called and the local
                # file has been changed since last time the metadata was retrieved.
                self.checksum = __utils__.checksum(url, 'md5')
            if force or LocalFile({**self, 'filename': name}) not in deposition.files:
                # upload only if forced, not in the deposition, or with another checksum
                retries = 0
                while True:
                    try:
                        deposition.files.create(url, bucket_filename=name, progress=progress)
                        break
                    except Exception as e:
                        if not is_transient(e):
                            raise
                        print(f"Attempt {retries + 1} failed:", e)
                        if retries < max_retries - 1:
                            # Generate a random time delay between min_delay and max_delay seconds
                            random_delay = random.uniform(min_delay, max_delay)
                            shown = f'{random_delay:.1f}'.removesuffix('.0')
                            print(f"Retrying in {shown} seconds...")
                            time.sleep(random_delay)  # Wait for the random delay
                        else:
                            raise RuntimeError("Max retries exceeded") from e
                        retries += 1
        finally:
            if tempfile is not None and os.path.isfile(tempfile):
                os.remove(tempfile)
        return self

    def parse_template(self, template: str) -> dict:
        """Parses and extract properties from file name.

        Parses the filename using a string template. Any template substring passed outside
        curly braces have to match exactly that portion on the filename. The template strings
        inside curly braces, i.e., string placeholders, have to match at least one character
        in the filename. A template matches a filename when all characters of the filename
        matches the template substrings and placeholders at the same exact order.

        Args:
            template (str): The template used to parse the filename and extract file properties.

        Returns:
            dict: A dictionary containing the parsed properties.

        """
        properties = dict()
        if template is None:
            return properties
        placeholders = __utils__.find_placeholders(template, None)
        try:
            template = f'^{template}$'.replace('.', r'\.')
            template = template.replace('{', r'(?P<').replace('}', '>.*?)')
            matches = re.match(template, self['filename'])
            if matches:
                for placeholder in placeholders:
                    properties[placeholder] = matches.group(placeholder)
        except Exception as e:
            raise ValueError(
                "Error while extracting placeholders' values. "
                + "Check for duplicated placeholder names in template string."
            ) from e
        return properties

    @property
    def placeholders(self):
        return __utils__.find_placeholders(self.filename)

    @property
    def url(self) -> str:
        """The URL to access the file data."""
        return super().url

    @url.setter
    def url(self, value: str) -> None:
        if not isinstance(value, str):
            raise TypeError(
                'Invalid `url` value. Expecting a `str` but got a ' + f'{type(value)} instead.'
            )
        if value != self.links.get('download'):
            self._move(value)

    @property
    def checksum(self) -> str | None:
        """The checksum value of the file, if available."""
        return super().checksum

    @checksum.setter
    def checksum(self, value: str) -> None:
        if not isinstance(value, str):
            raise TypeError(
                'Invalid `checksum` value. Expecting a `str` but got a ' + f'{type(value)} instead.'
            )
        self['checksum'] = value

    @property
    def filesize(self) -> int | None:
        """The size of the file in bytes."""
        return super().filesize

    @filesize.setter
    def filesize(self, value: int) -> None:
        if not isinstance(value, int):
            raise TypeError(
                'Invalid `filesize` value. Expecting an `int` but got a '
                + f'{type(value)} instead.'
            )
        self['filesize'] = value

    @property
    def filedate(self) -> str | None:
        """The last modification date of the file."""
        return super().filedate

    @filedate.setter
    def filedate(self, value: str) -> None:
        if not isinstance(value, str):
            raise TypeError(
                'Invalid `filedate` value. Expecting a `str` but got a ' + f'{type(value)} instead.'
            )
        if not __utils__.is_iso8601_datetime(value):
            raise ValueError(
                f"Invalid `filedate` value. Value '{value}' is not in "
                + "the format '%Y-%m-%d %H:%M:%S.%f%z'."
            )
        self['filedate'] = value

    @property
    def properties(self) -> dict[str, Any] | None:
        """Additional properties or metadata associated with the file.

        This is mainly used to store values used in file template expansion.
        For more details, please, see `LocalFiles.expand()` method.

        """
        if 'properties' in self:
            return self['properties']

    @properties.setter
    def properties(self, value: dict[str, Any]) -> None:
        if not isinstance(value, dict):
            raise TypeError(
                'Invalid `property` value. Expecting a `dict` but got a '
                + f'{type(value)} instead.'
            )
        self['properties'] = value


class ZenodoFile(BaseFile):
    """Represents a File Associated with a Zenodo Deposition.

    This class is designed to represent a file that is associated with a Zenodo deposition. It
    extends the functionality of the `BaseFile` class and provides methods for refreshing file
    data from Zenodo, deleting the file from Zenodo, and retrieving the checksum of the file.

    The `ZenodoFile` class is tailored for files that are part of a Zenodo deposition. It is
    instantiated with a dictionary representing file information and the corresponding Zenodo
    deposition to which the file is linked.

    This class offers methods to interact with Zenodo's API, allowing you to refresh file data,
    delete files from a Zenodo deposition, and retrieve checksums.

    Args:
        file (Dict[str,Any]): The file dictionary.
        deposition (Deposition): The Zenodo deposition to which this Zenodo file belongs.

    Example:

        1. Create a new Zenodo deposition and upload a file:

        >>> from zen import Zenodo
        >>> zen = Zenodo(url=Zenodo.sandbox_url, token='your_api_token')
        >>> dep = zen.depositions.create()
        >>> dep.files.create('examples/file1.csv')

        2. Download a file from deposition to current directory

        >>> zenodo_file = dep.files[0]
        >>> zenodo_file.download()

        Discard the deposition example.

        >>> dep.discard()


    """

    def __init__(self, file: dict[str, Any], deposition: Deposition) -> None:
        if not isinstance(file, dict):
            raise TypeError(
                'Invalid `file` parameter. Expecting a `dict` but got a '
                + f'`{type(file)}` instead.'
            )
        super().__init__(file)
        self._deposition = deposition

    def download(self, dirname: str | None = None) -> str:
        """Downloads a file to a local directory.

        Args:
            dirname (Optional[str]=None): The local path to download the file (default to
                current directory).

        A file name with a folder is saved in that folder inside `dirname`, which is created. A name
        that is absolute or has `..` is saved under its base name. When the deposition has a
        checksum for the file, the content is checked before it takes the place of a file that was
        there.

        Returns:
            str: The path of downloaded file.

        Raises:
            ValueError: If directory does not exist or file has not a valid download link.
            APIResponseError: If the service refuses the download of a draft file.
            UploadError: If the content has another checksum than the one of the deposition.

        """
        if dirname is None:
            dirname = os.getcwd()
        if not os.path.isdir(dirname):
            raise ValueError(f"Invalid `dirname` parameter. Directory '{dirname}' is invalid.")
        name = self['filename']
        dest_file = os.path.join(dirname, __utils__.local_name(name))
        if 'draft/files' not in self.url:
            chunks = read_chunks(self.url)
        else:
            # The files of a draft need the token, which the client sends in the header
            response = self._deposition.api.api.request.get(self.url, stream=True, headers=identity)
            chunks = content_chunks(response)
        expected = self.get('checksum')
        os.makedirs(os.path.dirname(dest_file), exist_ok=True)
        if not expected:
            return __utils__.save_chunks(chunks, dest_file)

        def check(path: str) -> None:
            if __utils__.checksum(path, 'md5') != expected.removeprefix('md5:'):
                raise UploadError(
                    f"The download of '{name}' has another checksum than the one of the "
                    + 'deposition. The file was not saved. Run `refresh()` on the deposition, '
                    + 'and try again.'
                )

        return __utils__.save_chunks(chunks, dest_file, check)

    def refresh(self) -> Self:
        """Refresh the file data from Zenodo."""
        file = self._deposition.api.api.retrieve_deposition_file(self)
        self.__init__(file, self._deposition)
        return self

    def delete(self) -> None:
        """Delete the file from Zenodo."""
        self._deposition.api.api.delete_deposition_file(self)

    @property
    def checksum(self) -> str:
        """The checksum of the Zenodo file."""
        return self._deposition.api.api.checksum_deposition_file(self)


class _BaseDataset:
    def __init__(self, data: Any | None) -> None:
        self._data = data
        self._invalidated = False

    def __repr__(self) -> str:
        return str(self._data)

    def _revalidate(self) -> None:
        self._invalidated = False

    def invalidate(self) -> None:
        """Flags the dataset as not synchronized."""
        self._invalidated = True


class _FileDataset(_BaseDataset):
    def __init__(self, files: list[dict[str, Any] | str] | None = None) -> None:
        # Default
        if files is None:
            files = list()
        # Check params
        if not isinstance(files, list):
            raise TypeError(
                'Invalid `files` parameter. Expecting a `list` but got a '
                + f'`{type(files)}` instead.'
            )
        # Check duplication
        data = [self._new_file(file) for file in files]
        if len(data) != len(set([file.filename for file in data])):
            raise ValueError('Duplicated filenames in the file list.')
        # Initialize files
        super().__init__(data)
        self._data: list[BaseFile] = self._data
        self._index = {file.filename: file for file in self._data}

    def __repr__(self):
        return f'<Files: {len(self._data)} file(s)>'

    def __len__(self):
        return len(self._data)

    def __getitem__(self, key: int) -> BaseFile:
        return self._data[key]

    def __iter__(self) -> Iterator[BaseFile]:
        yield from self._data

    def __contains__(self, item: BaseFile):
        if isinstance(item, BaseFile):
            return item.filename in self._index and (
                self._index[item.filename].checksum is None
                or item.checksum is None
                or item.checksum == self._index[item.filename].checksum
            )
        if isinstance(item, str):
            return os.path.basename(item) in self._index
        raise ValueError('Invalid file or file name.')

    def _new_file(self, file: dict[str, Any] | str) -> BaseFile:
        return BaseFile(file)

    def _for_each(self, fn_foreach: Callable[[BaseFile], None], progress: bool = True) -> None:
        for file in __utils__.track(self._data, progress and len(self._data) > 1):
            fn_foreach(file)

    def _filter(self, fn_filter: Callable[[BaseFile], bool] | None = None) -> list[BaseFile]:
        # Check params
        if fn_filter.__code__.co_argcount < 1:
            raise ValueError(
                'Invalid `fn_filter` parameter. Function must be able to receive '
                + 'at least one argument.'
            )
        # Filter files
        return [file for file in self._data if fn_filter(self._new_file(file))]


class _DatasetFile:
    @classmethod
    def from_file(cls, file: str) -> _DatasetFile:
        if file is None:
            raise TypeError(
                'Invalid `file` parameter. Expecting a `str` but got a '
                + f'`{type(file)}` instead.'
            )
        if not os.path.isfile(file):
            raise ValueError(f"Invalid `file` parameter. File '{file}' is invalid.")
        data = __utils__.load_json(file)
        if 'localfiles' not in data:
            raise ValueError("Invalid dataset JSON file. No 'localfiles' entry found.")
        if 'zenodo' in data and data['zenodo'] is not None and 'id' not in data['zenodo']:
            raise ValueError("Invalid dataset JSON file. Dataset must have 'zenodo.id' value.")
        dataset = cls(data['localfiles'], data['zenodo'])
        dataset.file = file
        return dataset

    def __init__(
        self,
        localfiles: LocalFiles | list[dict[str, Any], str] | None,
        zenodo: dict[str, Any] | int | None = None,
    ) -> None:
        if localfiles is not None and isinstance(localfiles, LocalFiles):
            localfiles = localfiles._data
        if zenodo is not None and isinstance(zenodo, Deposition):
            zenodo = zenodo.data
        self.localfiles = localfiles
        self.zenodo = zenodo
        self.file = None

    def save(self, file: str) -> None:
        data = dict(zenodo=self.zenodo, localfiles=self.localfiles)
        __utils__.save_json(data, file)


class LocalFiles(_FileDataset):
    """Represents a dataset associating local files to a Zenodo deposition.

    This class provides methods for creating, updating, and managing local and Zenodo datasets.
    As your local dataset changes, this class simplifies the process of updating and maintaining
    it on Zenodo. You can quickly push updates without manually managing the complexities of
    Zenodo's API.

    The `LocalFiles` class provides access to the local files associated with the dataset. It
    can be initialized with a list of local files or a template file name that can be expanded
    into a set of file paths using string placeholders. During template expansion, properties
    are extracted from the filenames and stored in the respective file in the 'properties' key.
    Call `save()` method to make sure that any local update is saved in the dataset JSON file.

    The `deposition` property represents the Zenodo deposition associated with the dataset. It
    provides access to the Zenodo deposition object for the dataset, which is important for
    managing the dataset on the Zenodo platform. After creating a new dataset, you can bind it
    to a specific Zenodo deposition using `set_deposition()` method.

    Args:
        files (Optional[List[Union[Dict[str,Any],str]]]=None): The list of local files or
            file paths.
        template (Optional[str]=None): The filename template to extract properties from the list
            of file names.
        dataset_path (Optional[str]=None): The filename of the dataset.

    Example:

        1. Create a local dataset:

        >>> from zen import Zenodo, LocalFiles
        >>> local_file_paths = ['examples/file1.csv', 'examples/file2.csv']
        >>> ds = LocalFiles(local_file_paths, dataset_path='examples/dataset.json')

        2. Create or retrieve a deposition:

        >>> zen = Zenodo(url=Zenodo.sandbox_url, token='your_api_token')
        >>> ds.set_deposition(api=zen, create_if_not_exists=True)
        >>> dep = ds.deposition

        At the first run, this will create the deposition. After that it
        just load saved deposition from local dataset file.

        3. Save to a file:

        >>> ds.save()

        4. Upload files to Zenodo deposition

        >>> ds.upload()  # upload files

        5. Add and upload additional files

        >>> ds.add(['examples/file3.csv'])
        >>> ds.upload()  # upload just new/modified files
        >>> ds.upload(force=True)  # upload everything again

        Discard the deposition example.

        >>> dep.discard()

    """

    @staticmethod
    def _expand(file: LocalFile, **kwargs) -> LocalFile:
        for k, v in kwargs.items():
            file['filename'] = file.filename.replace('{' + k + '}', str(v))
            file.properties[k] = v
            file.url = file.url.replace('{' + k + '}', str(v))
        return file

    @classmethod
    def from_template(cls, template: str, dataset_path: str | None = None) -> Self:
        """Create a New Dataset Based on a File Name Template.

        This method imports files to the current dataset based on a provided file name template. The
        template is expanded into a list of files, and these files are associated with the current
        dataset.

        The `from_template()` method allows you to create a dataset using a file name template.
        This template is used to generate a list of files that are then associated with the current
        dataset.

        Placeholders within the template, enclosed in curly braces (e.g., '{index}'), are replaced
        with specific values, allowing you to create a set of files with structured names. For
        example, if the template is 'file{index}.csv', expanding it, for example, calling
        `expand(index=list(range(12)))` would result in file names like 'file0.csv', 'file1.csv',
        ... and 'file11.csv'. After expansion, each expanded placeholder value is stored in
        'properties' key entry of each file.

        Args:
            template (str): The file name template to be expanded as a list of files.
            dataset_path (Optional[str]=None): The filename of the dataset.

        Returns:
            LocalFiles: The dataset with the template.

        Example:
            >>> ds = LocalFiles.from_template('file{index}_{year}.csv')
            >>> print(sorted(ds.placeholders))
            ['index', 'year']
            >>> ds.expand(index=[10, 20, 30])
            >>> ds.expand(year=['2019', '2020'])
            >>> print(len(ds))
            6

        """
        files = cls([template], dataset_path=dataset_path)
        files._placeholders = __utils__.find_placeholders(template, None)
        return files

    @classmethod
    def from_file(cls, dataset_path: str) -> LocalFiles:
        """Loads the dataset metadata.

        Loads the deposition and the local files metadata on a local file.

        Args:
            dataset_path (str): The filename to read the dataset.

        Returns:
            LocalFiles: A new object with the dataset loaded from file.

        Example:
            >>> new = LocalFiles(['land_cover.tif'], dataset_path='dataset.json')
            >>> saved = new.save()
            >>> ds = LocalFiles.from_file('dataset.json')
            >>> ds.filenames
            ['land_cover.tif']

        """
        warnings.warn(
            "The 'from_file' method is superseded and will be deprecated in future versions. "
            "Please LocalFiles(dataset_path=<path.json>).",
            DeprecationWarning,
            stacklevel=2,
        )
        dataset = _DatasetFile.from_file(dataset_path)
        ds = cls(files=dataset.localfiles, dataset_path=dataset_path)
        return ds

    def __init__(
        self,
        files: list[dict[str, Any] | str] | None = None,
        template: str | None = None,
        dataset_path: str | None = None,
    ) -> None:
        __utils__.deprecated('LocalFiles', "FileSet and DatasetRecord('dataset.json', files)")
        if template is not None:
            if not isinstance(template, str):
                raise TypeError(
                    'Invalid `template` parameter. Expecting a `str` but got a '
                    + f'`{type(template)}` instead.'
                )
            template = template.strip()
            if len(template) == 0:
                raise ValueError('Invalid `template` parameter. Value is empty.')
        super().__init__(files)
        self._data: list[LocalFile] = self._data
        self._index: dict[str, LocalFile] = self._index
        self._file = dataset_path
        self._placeholders = set()
        if template is not None:
            for file in self._data:
                file.properties.update(file.parse_template(template))
        self._deposition = None

    def __getitem__(self, key: int) -> LocalFile:
        return super().__getitem__(key)

    def __iter__(self) -> Iterator[LocalFile]:
        return super().__iter__()

    def _new_file(self, file: dict[str, Any] | str) -> LocalFile:
        return LocalFile(file)

    def update_metadata(self) -> LocalFile:
        """Update the metadata for all files in the dataset.

        Iterates over all files in the dataset and updates their metadata. This ensures that
        each file's metadata (e.g. size and date) is current based on the latest available
        information.

        Returns:
            LocalFile: The current dataset with updated metadata for each file.

        """
        if self._file is not None:
            if os.path.isfile(self._file):
                dataset = _DatasetFile.from_file(self._file)
                # merge files before update metadata
                # this is useful to recover the checksum
                files = LocalFiles(dataset.localfiles)
                files.merge(self, remove_unmatched=True)
                self.merge(files, remove_unmatched=False)
        for file in self:
            file.update_metadata()
        return self

    def set_dataset_path(self, dataset_path: str):
        """Set the dataset file path.

        Set the dataset JSON file to persist the dataset's metadata.

        Args:
            dataset_path (str): The filename of the dataset.

        Returns:
            LocalFiles: The current dataset with the updated dataset file path.

        """
        self._file = dataset_path
        return self

    def set_deposition(
        self,
        api: DepositionClient,
        metadata: Metadata | dict[str, Any] | None = None,
        deposition: Deposition | dict[str, Any] | int | None = None,
        create_if_not_exists: bool = False,
    ) -> Deposition:
        """Set the dataset deposition.

        Set the deposition of the dataset. If the dataset has no linked deposition, the `deposition`
        parameter is `None` and the `create_if_not_exists` parameter is `True`, it creates a
        new deposition. The linked deposition is saved into dataset file.

        Args:
            api (Zenodo): Zenodo object to access Zenodo's API.
            metadata (Optional[Union[MetaGeneric,Dict[str,Any]]]=None): The metadata for the new
                deposition. Ignored if `deposition` is informed or the dataset already has a
                deposition.
            deposition (Optional[Union[Deposition,Dict[str,Any],int]]=None): An existing deposition
                to bind with the current dataset.
            create_if_not_exists (bool=False): If there is no deposition linked to the current
                dataset, it creates a new deposition on Zenodo. Ignored if `deposition` parameter
                is informed.

        Returns:
            LocalFiles: The current dataset with the updated deposition.

        Raises:
            ValueError: If the dataset already has an deposition and a different deposition has
                been passed to the function.
            ValueError: If the dataset does not have a deposition, no deposition has been passed
                to `deposition` parameter, and parameter `create_if_not_exists` is `False`.

        """
        if self._file is None:
            raise ValueError(
                'Invalid operation. Please, inform the dataset path (e.g. `save()`) '
                + 'before assigning a deposition.'
            )
        if not os.path.isfile(self._file):
            dataset = _DatasetFile(self, self._deposition)
        else:
            dataset = _DatasetFile.from_file(self._file)
        if deposition is None:
            if dataset.zenodo is None:
                if not create_if_not_exists:
                    raise ValueError(
                        'No deposition is linked with current dataset. Please, '
                        + 'inform `create_if_not_exists=True` to create a new '
                        + 'deposition.'
                    )
                deposition = api.depositions.create(metadata)
            else:
                deposition = api.depositions.retrieve(dataset.zenodo)
        else:
            if not isinstance(deposition, Deposition):
                deposition = api.depositions.retrieve(deposition)
            if dataset.zenodo is not None:
                saved_deposition_id = dataset.zenodo['id']
                if (
                    dataset.zenodo['conceptrecid'] != deposition.concept_id
                    and saved_deposition_id != deposition.id
                ):
                    raise ValueError(
                        'Invalid deposition assignment. The saved deposition '
                        + f'({saved_deposition_id}) differs from the provided one '
                        + f'({deposition.id}). Please, consider creating a new dataset.'
                    )
        self._deposition = deposition
        return self

    def save(self, file: str | None = None) -> LocalFiles:
        """Saves the dataset metadata.

        Saves the deposition and the local files metadata on a local file to be loaded
        later using `LocalFiles.from_file()` class method.

        Args:
            file (Optional[str]=None): The filename to save the dataset.

        Returns:
            LocalFiles: The current dataset object.

        Examples:

            >>> from zen import LocalFiles, Zenodo
            >>> local_file_paths = ['examples/file1.csv', 'examples/file2.csv']
            >>> ds = LocalFiles(local_file_paths, dataset_path='examples/dataset.json')
            >>> ds.save()

        """
        if len(self._placeholders) > 0:
            raise ValueError(
                'Cannot save datasets with non-evaluated placeholders. '
                + 'Please, use `expand()` function to expand all placeholders.'
            )
        if file is None:
            file = self._file
        if file is None:
            raise TypeError(
                'Invalid `file` parameter. Expecting a `str` but got a '
                + f'`{type(file)}` instead.'
            )
        self._file = file
        deposition = self._deposition
        if os.path.isfile(self._file):
            dataset = _DatasetFile.from_file(self._file)
            if dataset.zenodo is not None:
                if deposition is None or (
                    deposition.id != dataset.zenodo['id']
                    and deposition.concept_id != dataset.zenodo.get('conceptrecid')
                ):
                    raise ValueError('The deposition of a dataset cannot be changed.')
            if deposition is not None:
                dataset.zenodo = deposition.data
            # merge files and save
            files = LocalFiles(dataset.localfiles)
            files.merge(self, remove_unmatched=True)
            self.merge(files, remove_unmatched=False)
            dataset.localfiles = self._data
        else:
            dataset = _DatasetFile(self, deposition)
        # update file date and size
        self.update_metadata()
        dataset.save(self._file)
        return self

    def filter(self, fn_filter: Callable[[LocalFile], bool]) -> LocalFiles:
        """Filter Files Based on Custom Criteria.

        This method filters the files in the dataset based on a filter function (`fn_filter`). Any
        modifications made to the files using the `fn_filter` function will not have a side effect
        on the resulting dataset.

        The `filter()` method allows you to filter files in the dataset based on custom criteria.
        The filter function receives as argument the files to be tested from the current object. If
        the function returns True, the file will be in the returned dataset, otherwise the file will
        be removed from the returned dataset.

        Args:
            fn_filter (Callable[[LocalFile], bool]): A matching criteria function
                that determines whether a file matches the filter or not. The function must be able
                to receive one argument, a file from the object being filtered, and return a
                boolean.

        Returns:
            LocalFiles: A copy of the dataset with the filtered files.

        Example:

            >>> from zen import LocalFiles
            >>> def custom_filter(file):
            ...     file.update_metadata()
            ...     return file.filesize > 34250  # Only keep files larger than ~34 KB.
            ...
            >>> ds = LocalFiles(['examples/file1.csv', 'examples/file2.csv'])
            >>> filtered_ds = ds.filter(custom_filter)
            >>> print(len(filtered_ds))
            1

        """
        if len(self._placeholders) > 0:
            raise ValueError(
                'Cannot filter datasets with non-evaluated placeholders. '
                + 'Please, use `expand()` function to expand all placeholders.'
            )
        return LocalFiles(self._filter(fn_filter))

    def merge(self, other: _FileDataset, remove_unmatched: bool = False) -> Self:
        """Merge Files into the Current Dataset.

        This method merges files from another dataset into the current dataset. You can choose to
        remove unmatched files from the current dataset.

        The `merge()` method allows you to merge files from another dataset (`other`) into the
        current dataset. If a file with the same name already exists in the current dataset, it
        will be updated with the data from the other dataset.

        You can choose to remove unmatched files from the current dataset by setting
        `remove_unmatched` to `True`. This means that any files in the current dataset that do not
        exist in the `other` dataset will be removed.

        If there are placeholders in the dataset that have not been evaluated, merging will not be
        allowed. Use the `expand()` function to expand placeholders before merging.

        Args:
            other (_FileDataset): The _FileDataset object from witch files have to be imported.
            remove_unmatched (bool=False): Should the unmatched files in the current dataset be
                removed?

        Returns:
            LocalFiles: The dataset with the new imported/updated/deleted files.

        Example:

            >>> ds = LocalFiles(['examples/file1.csv', 'examples/file2.csv'])
            >>> other_ds = LocalFiles(['examples/file2.csv', 'examples/file3.csv'])
            >>> ds.merge(other_ds, remove_unmatched=False)
            >>> print(len(ds))
            3

        """
        # TODO: optimize merge() method! Maybe create an internal _merge() where there is
        # no need to create a copy of file metadata
        if len(self._placeholders) > 0:
            raise ValueError(
                'Cannot merge datasets with non-evaluated placeholders. '
                + 'Please, use `expand()` function to expand all placeholders.'
            )
        for file in other._data:
            if file.filename in self._index:
                self._index[file.filename].update(self._new_file(file))
            else:
                self._index[file.filename] = self._new_file(file)
                self._data.append(self._index[file.filename])
        if remove_unmatched:
            for file in list(self._data):
                if file.filename not in other._index:
                    del self._index[file.filename]
                    self._data.remove(file)
        return self

    def add(self, files: list[dict[str, Any] | str], template: str | None = None) -> Self:
        """Add or Update Files in the Current Dataset.

        This method allows you to add new files to the current dataset. If a file with the same name
        already exists, it will be updated in the dataset. You can also provide a filename template
        to extract properties from the list of filenames.

        The `add()` method is used to add new files to the current dataset. If any of the provided
        files have the same name as an existing file in the dataset, the existing file is updated
        with the new data.

        You can also specify a `template` to extract properties from the filenames in the list. This
        template is used to associate properties with the respective files in the dataset.

        Args:
            files (List[Union[Dict[str,Any],str]]): The list of files to be added.
            template (Optional[str]=None): The filename template to extract properties from the list
                of filenames.

        Returns:
            LocalFiles: The dataset with the added or updated files.

        Example:

            >>> ds = LocalFiles(['examples/file1.csv', 'examples/file3.csv'])
            >>> new_file_list = ['examples/file1.csv', 'examples/file2.csv']
            >>> ds.add(new_file_list, template='file{index}.csv')
            >>> print(len(ds))
            3

        """
        if len(self._placeholders) > 0:
            raise ValueError(
                'Cannot add files on datasets with non-evaluated placeholders. '
                + 'Please, use `expand()` function to expand all placeholders.'
            )
        local = LocalFiles(files, template)
        self.merge(local, remove_unmatched=False)
        return self

    def remove(self, index: int):
        """Remove Files in the Current Dataset.

        This method allows you to remove files from the current dataset.

        Args:
            index (int): The index of the file to be removed.

        Returns:
            LocalFiles: The dataset with the removed file.

        Example:

            >>> ds = LocalFiles(['examples/file1.csv', 'examples/file3.csv'])
            >>> ds.remove(1)
            >>> print(len(ds))
            1

        """
        if index >= len(self._data):
            raise ValueError('Invalid index parameter. Value out of bounds.')
        del self._index[self._data[index].filename]
        del self._data[index]
        return self

    def expand(self, **kwargs) -> Self:
        """Expand the Placeholders in the Dataset.

        This method expands the dataset by replacing placeholders in the filenames (templates) with
        provided keyword arguments. Placeholders are special tokens enclosed in curly braces within
        the template string, e.g., '{placeholder}'. They represent values that can vary, and by
        replacing them with specific values, you can generate a list of files in the dataset.

        The `expand()` method is used to replace placeholders in the dataset with provided values,
        effectively creating multiple versions of the dataset. Placeholders are identified by their
        names and should match the keyword arguments provided. If more than one keyword arguments
        is passed at same time, the expansion is done simultaneously using the first value of each
        argument, then the second value, and so on. Hence, the number of expanded files is the same
        as the length of values passed to a keyword argument. In this case, all keywords arguments
        must have the same length of values.

        By calling the `expand()` method multiple times with different sets of values for the
        placeholders, you take a different approach. Instead of simultaneous expansion, this method
        focuses on exploring all possible combinations of values for each placeholder. In other
        words, each time you invoke `expand()`, it systematically combines the values you provide
        for the placeholders to create a unique set of filenames for the dataset. Once all
        placeholders in the filename templates are expanded, you arrive at the list of unique files
        within the dataset. At this point, further expansion is no longer possible.

        The `expand()` method is a versatile tool for customizing filenames in the dataset and to
        associate properties to each file. All expanded placeholder becomes a property in the file
        object. A list of all properties can be seen by `properties` class member.

        Args:
            **kwargs: Keyword arguments that represent the values used to replace placeholders in
                the file template. Each keyword argument should correspond to a placeholder in the
                file template, and the value should be a list of replacement values. When providing
                multiple keyword arguments, all of them must have the same number of elements to
                ensure consistent replacement across all placeholders.

        Raises:
            ValueError: If there are no placeholders to be expanded or if a placeholder is
                not found.
            ValueError: If input lists have different lengths.

        Returns:
            LocalFiles: The expanded LocalFiles object.

        Examples:

            1. Simultaneously Expanding Placeholders:

            >>> from zen import LocalFiles
            >>> template = 'file{index}_{year}.csv'
            >>> ds = LocalFiles.from_template(template)
            >>> ds.expand(index=[10, 20], year=['1990', '2000'])
            >>> # Multiple files: 'file10_1990.csv', 'file20_2000.csv', ...
            >>> len(ds)
            2

            2. Sequentially Expanding Placeholders:

            >>> ds = LocalFiles.from_template(template)
            >>> ds.expand(index=[10, 20])
            >>> # Multiple files: 'file10_{year}.csv', 'file20_{year}.csv'
            >>> # applies each value to each previously expanded list.
            >>> ds.expand(year=['1990', '2000'])
            >>> # Multiple files: 'file10_1990.csv', 'file20_1990.csv',
            >>> #     'file10_2000.csv', 'file20_2000.csv'
            >>> len(ds)
            4

        """
        # Check params
        if not len(self._placeholders):
            raise ValueError('There is no placeholder to be expanded')
        for k in kwargs.keys():
            if k not in self._placeholders:
                raise ValueError(f"Placeholder '{k}' not found.")
            if not isinstance(kwargs[k], list):
                kwargs[k] = [kwargs[k]]
        len_args = list(set(len(arg) for arg in kwargs.values()))
        if len(len_args) > 1:
            raise ValueError('All input lists must have the same length.')
        if len(len_args) == 0 or len_args[0] == 0:
            return self
        # Expand files
        args = [
            dict(zip(kwargs.keys(), values, strict=True))
            for values in zip(*kwargs.values(), strict=True)
        ]
        files = [
            LocalFiles._expand(self._new_file(file), **arg) for file in self._data for arg in args
        ]
        super().__init__(files)
        # Post process
        for k in set(kwargs.keys()):
            self._placeholders.remove(k)
        return self

    def modify_url(
        self,
        fn_modifier: Callable[[str], str] | None = None,
        prefix: str | None = None,
        suffix: str | None = None,
    ) -> Self:
        """Modify URLs in the dataset using various methods.

        You can modify URLs in one of the following ways:

        - Using a modifier function: Pass a function (`fn_modifier`) that takes a URL as input and
          returns a modified URL.
        - Adding a prefix: Use the `prefix` parameter to insert a common prefix at the beginning
          of each URL.
        - Adding a suffix: Utilize the `suffix` parameter to append a common suffix at the end of
          each URL.

        Args:
            fn_modifier (Optional[Callable[[str],str]]=None): A function to modify URLs. If not
                provided, URLs remain unchanged.
            prefix (Optional[str]=None): The prefix to insert at the beginning of URLs.
            suffix (Optional[str]=None): The suffix to insert at the end of URLs.

        Returns:
            LocalFiles: The current LocalFiles with updated URLs based on the
                specified modifications.

        Examples:

            >>> from zen import LocalFiles
            >>> ds = LocalFiles(['file1.csv', 'file2.csv'])
            >>> ds.modify_url(prefix='http://example.com/')

            This adds the prefix 'https://example.com/' to the beginning of all URLs in the dataset.

            >>> def custom_modifier(url):
            ...     return url.replace('http://', 'https://')
            ...
            >>> ds.modify_url(fn_modifier=custom_modifier)

            This example modifies all URLs in the dataset by replacing 'http://' with 'https://'.

            >>> ds.modify_url(suffix='/download')

            This appends the suffix '/download' to the end of all URLs in the dataset.

        """
        if len(self._placeholders) > 0:
            raise ValueError(
                'Cannot change files on datasets with non-evaluated placeholders. '
                + 'Please, use `expand()` function to expand all placeholders.'
            )
        if fn_modifier is None:

            def fn_modifier(x):
                return x

        for file in self._data:
            file.url = (
                ('' if prefix is None else prefix)
                + fn_modifier(file.url)
                + ('' if suffix is None else suffix)
            )
        return self

    def upload(
        self,
        progress: bool = True,
        force: bool = False,
        max_retries: int | None = None,
        min_delay: float | None = None,
        max_delay: float | None = None,
    ) -> None:
        """Upload files to a Zenodo deposition and update files' metadata.

        This method enables you to upload files to a Zenodo deposition, ensuring that their metadata
        is up-to-date.

        Args:
            progress (bool=True): Whether to display a progress bar. Defaults to True.
            force (bool=False): Should all files be uploaded regardless they already been
                uploaded or not?
            max_retries (Optional[int]=None): Maximum number of tries if the upload fails.
              Defaults to the option `upload.max_tries`.
            min_delay (Optional[float]=None): Minimum delay in seconds between tries.
              Defaults to the option `upload.min_delay`.
            max_delay (Optional[float]=None): Maximum delay in seconds between tries.
              Defaults to the option `upload.max_delay`.

        Returns:
            None

        Examples:

            1. Upload files to a Zenodo deposition:

            >>> from zen import LocalFiles, Zenodo
            >>> zen = Zenodo(Zenodo.sandbox_url, 'your_api_token')
            >>> ds = LocalFiles(['land_cover.tif'], dataset_path='dataset.json')
            >>> ds = ds.set_deposition(zen, create_if_not_exists=True)
            >>> ds.upload()

            This example creates a deposition in the sandbox, links it to the dataset and uploads
            the files. It shows a progress bar during the upload. It won't re-upload files that
            already exist in the deposition.

            2. Forcefully re-upload all files to a Zenodo deposition:

            >>> ds.upload(force=True)

            In this case, the `force` parameter is set to `True`, which ensures that all files are
            re-uploaded, even if they exist in the deposition. A progress bar is displayed during
            the process.

        """
        if len(self._placeholders) > 0:
            raise ValueError(
                'Cannot upload files on datasets with non-evaluated placeholders. '
                + 'Please, use `expand()` function to expand all placeholders.'
            )

        if self._deposition is None:
            raise ValueError(
                'Deposition not defined for this dataset. Please, use '
                + '`set_deposition()` method or provide a `deposition` '
                + 'parameter to define a deposition for this dataset.'
            )

        if not isinstance(self._deposition, Deposition):
            raise TypeError(
                'Invalid `deposition` value. Expecting a `Deposition` but got a '
                + f'{type(self._deposition)} instead.'
            )

        names: dict[str, str] = {}
        for file in self._data:
            name = file._name_to_send()
            if name in names:
                raise ValueError(
                    f"The files '{names[name]}' and '{file.filename}' would both be sent as "
                    + f"'{name}'. Remove one of them, or give each one its own `filename`, with "
                    + 'no folder.'
                )
            names[name] = file.filename

        def _upload(file: LocalFile) -> None:
            file.upload(
                self._deposition,
                progress=progress,
                force=force,
                max_retries=max_retries,
                min_delay=min_delay,
                max_delay=max_delay,
            )

        try:
            self._for_each(_upload, progress=False)
        finally:
            self.save()
        self._deposition.refresh()

    def summary(self, properties: list[str] | None = None, **kwargs):
        """Summarizes the file properties of the current dataset

        To list all properties present in the dataset's files, use `properties` class member.
        This method can be used to generated personalized metadata description of the
        dataset.

        Args:
            properties (Optional[List[str]]=None): A list of properties to be summarized.
            **kwargs: Alternative summarizing functions to generate the resulting dictionary.
                By default, `min` and `max` values are computed. The name of summarizing
                function becomes part of the name of the summarized property value.

        Returns:
            dict: The dictionary with summarized values by property and function.

        Examples:

            1. Generate file list and summary

            >>> from zen import LocalFiles
            >>> ds = LocalFiles.from_template('file{index}.csv')
            >>> ds.expand(index=[1, 2, 3])
            >>> ds.summary()
            {'index_min': 1, 'index_max': 3}

            2. Create a templated metadata and render personalized description

            >>> from zen.metadata import Dataset
            >>> meta = Dataset(
            ...     title='My title',
            ...     description='Dataset index from {index_min} to {index_max}'
            ... )
            >>> meta.render(ds.summary())
            {'upload_type': 'dataset',
             'title': 'My title',
             'description': 'Dataset index from 1 to 3',
             'prereserve_doi': True}

        """
        if properties is None:
            properties = list(self.properties)

        def _min(values: list[Any]):
            return min([v for v in values if v is not None and v != ''])

        def _max(values: list[Any]):
            return max([v for v in values if v is not None and v != ''])

        if 'min' not in kwargs:
            kwargs['min'] = _min
        if 'max' not in kwargs:
            kwargs['max'] = _max
        data = dict()
        for p in properties:
            values = [file.properties[p] for file in self._data if p in file.properties]
            for k, fn in kwargs.items():
                data[f'{p}_{k}'] = fn(values)
        return data

    @property
    def storage_size(self) -> int:
        """The total size of the files, in bytes, as far as it is known."""
        return sum(file.filesize or 0 for file in self._data)

    @property
    def placeholders(self) -> set[str]:
        """List of the placeholders given in the file name template."""
        return self._placeholders

    @property
    def dataset_path(self) -> str | None:
        """File path of the current dataset."""
        return self._file

    @property
    def properties(self) -> set[str]:
        """List with all properties present in the dataset's files."""
        keys = set()
        for f in self._data:
            keys.update([k for k in f.properties.keys()])
        return list(keys)

    @property
    def deposition(self) -> Deposition:
        """Deposition associated with the dataset."""
        return self._deposition

    @property
    def filenames(self) -> list[str]:
        """List with all file names in the dataset."""
        return [file.filename for file in self._data]


class DepositionFiles(_FileDataset):
    """Represents the files associated with a Zenodo deposition.

    This class provides methods for managing files, such as listing and refreshing files, creating
    and deleting files, and querying specific files within the deposition.

    Args:
        deposition (Deposition): The Deposition object to which these files are associated.
        files (Optional[List[Dict,str]]=None): Optional initial list of file data or file paths
            (default is None).

    """

    def __init__(
        self, deposition: Deposition, files: builtins.list[dict, str] | None = None
    ) -> None:
        self._deposition = deposition
        super().__init__(files)
        self._data: list[ZenodoFile] = self._data

    def __repr__(self) -> str:
        self._revalidate()
        return super().__repr__()

    def __getitem__(self, key: int) -> ZenodoFile:
        self._revalidate()
        return super().__getitem__(key)

    def __len__(self) -> int:
        self._revalidate()
        return super().__len__()

    def __iter__(self) -> Iterator[ZenodoFile]:
        self._revalidate()
        return super().__iter__()

    def __contains__(self, item: BaseFile) -> bool:
        self._revalidate()
        return super().__contains__(item)

    def _new_file(self, file: dict[str, Any] | str) -> ZenodoFile:
        return ZenodoFile(file, self._deposition)

    def _revalidate(self) -> None:
        if self._invalidated:
            try:
                self.list()
                super()._revalidate()
            except json.JSONDecodeError:
                pass

    def list(self) -> Self:
        """Lists and refresh the file list of the Zenodo deposition.

        Args:
            None

        Returns:
            DepositionFiles: The list of files of the Zenodo deposition.

        """
        self.__init__(
            self._deposition, self._deposition.api.api.list_deposition_files(self._deposition.id)
        )
        return self

    def create(self, file: str, bucket_filename: str | None = None, progress: bool = True) -> Self:
        """Uploads a file to the deposition on the Zenodo API.

        Args:
            file (str): The local file path of the file to upload.
            bucket_filename (Optional[str]=None): The desired filename for the file in the
                deposition's bucket.
            progress (bool=True): Whether to display a progress bar. Defaults to True.

        Returns:
            DepositionFiles: The current object.

        """
        tempfile = None
        if not os.path.isfile(file):
            if not file.startswith(__utils__.valid_schemas):
                raise ValueError(f"Invalid `file` parameter. File '{file}' is invalid.")
        try:
            if file.startswith(__utils__.valid_schemas):
                if bucket_filename is None:
                    bucket_filename = _url_name(file) or __utils__.file_name(file)
                tempfile = __utils__.temp_path(bucket_filename)
                file = __utils__.download_file(file, tempfile)
            answer = self._deposition.api.api.create_deposition_file(
                self._deposition.id, file, bucket_filename, progress
            )
            stored = answer.get('checksum') if isinstance(answer, dict) else None
            # The file is read again: if it changed while it was sent, the next try sends it again
            if stored and stored.removeprefix('md5:') != __utils__.checksum(file, 'md5'):
                raise UploadError(
                    f"The service stored '{bucket_filename or os.path.basename(file)}' of "
                    + f'deposition {self._deposition.id} with another checksum than the file '
                    + 'sent. Send the file again.'
                )
        finally:
            if tempfile is not None and os.path.isfile(tempfile):
                os.remove(tempfile)
            self.invalidate()
        return self

    def delete(self, file: ZenodoFile) -> None:
        """Deletes a file of the Zenodo deposition.

        Args:
            file (ZenodoFile): The file to be deleted from Zenodo.

        """
        try:
            self._deposition.api.api.delete_deposition_file(file)
        except json.JSONDecodeError:
            pass
        finally:
            self.invalidate()

    @property
    def data(self) -> builtins.list[ZenodoFile]:
        """List of files stored by the dataset."""
        self._revalidate()
        return self._data

    @property
    def index(self) -> dict[str, ZenodoFile]:
        """List of files stored by the dataset."""
        self._revalidate()
        return self._index

    @property
    def storage_size(self) -> int:
        """Calculate the total data size of the files."""
        self._revalidate()
        return sum(file.filesize or 0 for file in self._data)


class Deposition(_BaseDataset):
    """Represents a Zenodo Deposition.

    This class defines a Zenodo deposition, providing methods to create, retrieve, and interact with
    specific Zenodo depositions using the Zenodo API.

    Args:
        api (Zenodo): The Zenodo instance used to interact with Zenodo API.
        data (Dict[str,Any]): The deposition data, including 'id', 'metadata', 'files',
            and 'links' entries.

    Examples:

        1. Create a new Zenodo deposition:

        >>> from zen import Zenodo
        >>> zen = Zenodo(url=Zenodo.sandbox_url, token='your_api_token')
        >>> meta = {
        ...     'title': 'My New Deposition',
        ...     'description': 'A test deposition for demonstration purposes.'
        ... }
        >>> dep = zen.depositions.create(metadata=meta)
        >>> print(dep.id)  # print the deposition id

        2. Retrieve an existing Zenodo deposition by id:

        >>> deposition_id = dep.id
        >>> existing_dep = zen.depositions.retrieve(deposition_id)

        3. Modifying deposition metadata

        >>> dep.metadata.title = 'New Deposition Title'
        >>> dep.metadata.access_right.set_open('cc-by')
        >>> dep.update()  # Commit changes

        Discard the deposition example.

        >>> dep.discard()

    """

    def __init__(self, api: DepositionClient, data: dict[str, Any]) -> None:
        self._api = api
        if 'id' not in data:
            raise ValueError("Invalid `data` parameter. Value must have 'id' key.")
        if 'files' not in data:
            raise ValueError("Invalid `data` parameter. Value must have 'files' key.")
        super().__init__(data)
        self._data: dict[str, Any] = data
        self._files = DepositionFiles(self, data['files'])

    def __repr__(self) -> str:
        info = dict(id=self._data['id'], title=self._data['title'], state=self._data['state'])
        return f"<Deposition: {info}>"

    def __len__(self):
        return len(self._files)

    def __getitem__(self, key: int) -> BaseFile:
        return self._files[key]

    def __iter__(self) -> Iterator[BaseFile]:
        yield from self._files

    def __contains__(self, item: BaseFile):
        return item.filename in self._files._index and (
            self._files._index[item.filename].checksum is None
            or (
                item.checksum is not None
                and item.checksum == self._files._index[item.filename].checksum
            )
        )

    def refresh(self) -> Self:
        """Refresh the Deposition Data from Zenodo.

        This method sends a request to the Zenodo API to fetch the most up-to-date details
        about the deposition, including metadata, files, and links. It then updates the
        current Deposition object with the refreshed data.

        Returns:
            Deposition: The current refreshed Deposition object.

        """
        self.__init__(self._api, self._api.api.retrieve_deposition(self._data['id']))
        return self

    def update(
        self,
        metadata: Metadata | dict[str, Any] | None = None,
        replacements: dict[str, Any] | None = None,
    ) -> Self:
        """Update the metadata of the deposition on Zenodo.

        This method allows you to update the metadata of the deposition on the Zenodo platform.
        You can provide new metadata as a dictionary. If no metadata is provided, the existing
        metadata of the deposition will be used. The replacement argument is used to render
        the metadata before updating. For more details, see `Metadata.render()` method.

        Args:
            metadata (Optional[Union[Metadata,Dict[str,Any]]]=None): The new metadata to update
                the deposition.
            replacements (Optional[Dict[str,Any]]=None): A dictionary of placeholder replacements.
                If not provided, an empty dictionary is used.

        Returns:
            Deposition: The current Deposition object with updated metadata.

        """
        if metadata is None:
            metadata = self.metadata
        if isinstance(metadata, Metadata):
            metadata = metadata.render(replacements)
        try:
            self.__init__(self._api, self._api.api.update_deposition(self._data['id'], metadata))
        except json.JSONDecodeError:
            self._files.invalidate()
        return self

    def delete(self) -> None:
        """Delete the deposition from Zenodo."""
        try:
            self._api.api.delete_deposition(self._data['id'])
        except json.JSONDecodeError:
            pass

    def publish(self) -> Self:
        """Publish the deposition on Zenodo.

        Returns:
            Deposition: The current Deposition object.

        """
        try:
            self.__init__(self._api, self._api.api.publish_deposition(self._data['id']))
        except json.JSONDecodeError:
            self._files.invalidate()
        return self

    def edit(self) -> Self:
        """Set the deposition to the 'edit' state on Zenodo.

        Returns:
            Deposition: The current Deposition object.

        """
        try:
            self.__init__(self._api, self._api.api.edit_deposition(self._data['id']))
        except json.JSONDecodeError:
            self._files.invalidate()
        return self

    def discard(self) -> Self:
        """Discard any edition of the deposition on Zenodo.

        Returns:
            Deposition: The current Deposition object.

        """
        try:
            self.__init__(self._api, self._api.api.discard_deposition(self._data['id']))
        except json.JSONDecodeError:
            self._files.invalidate()
        return self

    def new_version(self) -> Self:
        """Create a new version of the deposition on Zenodo.

        Returns:
            Deposition: The new version of the current Deposition object.

        """
        try:
            self.__init__(self._api, self._api.api.new_version_deposition(self._data['id']))
        except json.JSONDecodeError:
            self._files.invalidate()
        return self

    @property
    def api(self) -> DepositionClient:
        """The Zenodo object to interact with Zenodo API."""
        return self._api

    @property
    def id(self) -> int:
        """The ID of the deposition."""
        return self._data['id']

    @property
    def doi(self) -> str:
        """The DOI of the deposition, or None if not available."""
        if 'doi' in self._data and self._data['doi'] != '':
            return self._data['doi']
        if 'prereserve_doi' in self._data['metadata']:
            return self._data['metadata']['prereserve_doi']['doi']
        return None

    @property
    def concept_id(self) -> str:
        """The concept ID of the deposition, or None if not available."""
        if 'conceptrecid' in self._data and self._data['conceptrecid'] != '':
            return self._data['conceptrecid']

    @property
    def title(self) -> str:
        """The title of the deposition."""
        if 'title' in self._data:
            return self._data['title']
        return ''

    @property
    def is_editing(self) -> bool:
        """Determines whether the deposition is currently in an editing state."""
        return not self._data['submitted'] or self._data['state'] == 'inprogress'

    @property
    def is_published(self) -> bool:
        """Determines whether the deposition was already published."""
        return self._data['submitted']

    @property
    def files(self) -> DepositionFiles:
        """The files of the deposition."""
        return self._files

    @property
    def data(self) -> dict[str, Any]:
        """The data of the deposition as represented by Zenodo."""
        return self._data

    @property
    def metadata(self) -> Metadata:
        """The metadata of the deposition."""
        return Metadata(self._data)
