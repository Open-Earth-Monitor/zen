"""
This module implements the records and drafts of any InvenioRDM service, such as Zenodo.

A `Draft` is a record that can still be changed. A `Record` is a published one. Both are created by
the methods of `InvenioRDM` (or `Zenodo`), or by the functions of `zen.draft`.

Examples:
    Make sure to run the examples in Zenodo's sandbox::

        from zen import Zenodo
        zen = Zenodo(url=Zenodo.sandbox_url, token='your_access_token')

        # Create the draft, or get it again if it was already created
        draft = zen.load_or_create_draft('draft.json')

        # Change its metadata and send it
        draft.metadata.title = 'My dataset'
        draft.metadata.resource_type = 'dataset'
        draft.metadata.publication_date = '2021-06-30'
        draft.metadata.creators.add('Silva, Ana')
        draft.update()

        # Upload a file
        draft.upload_file('examples/file1.csv')

        # Publish the draft. A published record cannot be deleted.
        draft.publish()

"""

from __future__ import annotations

import os
import unicodedata
import warnings
from collections.abc import Iterator
from copy import deepcopy
from random import uniform
from time import monotonic, sleep
from typing import Any, Self
from urllib.parse import urlsplit

from . import settings
from .description import CustomFields, Metadata
from .errors import UploadError, is_transient
from .http import Client, content_chunks, identity
from .utils import (
    FileReader,
    checksum,
    download_file,
    file_name,
    local_name,
    logger,
    save_chunks,
    save_json,
    size_text,
    temp_path,
    upload_rules,
    valid_schemas,
)


def _composed(name: str) -> str:
    return unicodedata.normalize('NFC', name)


def _make_folders(folder: str) -> list[str]:
    """Creates the missing folders. Gives the ones it made, the deepest first."""
    missing = []
    while folder and not os.path.isdir(folder):
        missing.append(folder)
        folder = os.path.dirname(folder)
    made = []
    try:
        for item in reversed(missing):
            try:
                os.mkdir(item)
            except FileExistsError:  # Another download made it
                continue
            made.insert(0, item)
    except BaseException:
        _remove_folders(made)
        raise
    return made


def _remove_folders(folders: list[str]) -> None:
    for folder in folders:
        try:
            os.rmdir(folder)
        except OSError:
            pass


def _trimmed(value: Any) -> Any:
    """A copy of the value, with no None, empty list or empty dict in its dicts."""
    if isinstance(value, dict):
        items = {key: _trimmed(item) for key, item in value.items()}
        return {
            key: item for key, item in items.items() if item is not None and item not in ([], {})
        }
    if isinstance(value, list):
        return [_trimmed(item) for item in value]
    return value


# The parts of a draft that `update()` sends and `publish()` compares
_TRACKED = ('metadata', 'custom_fields', 'access')

# Tries that fail with the same error after the same time do not work by trying again. The
# options `upload.same_error_tries` and `upload.same_error_seconds` say how many, and how long.


def _cut_after(lengths: list[float], errors: list[str], tries: int, seconds: float) -> float | None:
    """The seconds after which the last `tries` were all cut, or None. A try counts only when it
    ran `seconds` or more."""
    if len(lengths) < tries or len(set(errors[-tries:])) != 1:
        return None
    last = lengths[-tries:]
    if min(last) < seconds or max(last) - min(last) > max(2, min(last) / 10):
        return None
    return sum(last) / len(last)


class RecordFile:
    """Represents a file of a record.

    Args:
        data (Dict[str,Any]): The file entry, including 'key' and 'links' entries.
        api (InvenioRDM): The client used to access the service.

    """

    def __init__(self, data: dict[str, Any], api: Client) -> None:
        self._data = data
        self._api = api

    def __repr__(self) -> str:
        return repr(self._data)

    def download(self, filename: str | None = None) -> str:
        """Downloads the file.

        The size and the checksum that the record tells are checked before the file is saved.
        If they differ, an `UploadError` is raised and nothing is saved: a file that was already
        at `filename` stays as it was.

        Args:
            filename (Optional[str]=None): Where to save the file. Defaults to the name of the file
                in the record, in the current directory. A name with folders is saved in them, and
                they are created. An absolute name, or one with '..', is saved by its base name.

        Returns:
            str: The path of the downloaded file.

        """
        default = filename is None
        if filename is None:
            filename = local_name(self.key)
        made: list[str] = []
        with self.api.http_get(self.links['content'], stream=True, headers=identity) as response:
            try:
                if default:
                    made = _make_folders(os.path.dirname(filename))
                return save_chunks(content_chunks(response), filename, self._check)
            except BaseException:
                _remove_folders(made)
                raise

    def _check(self, path: str) -> None:
        """Raises an `UploadError` if the downloaded file is not the one that the record tells."""
        size = os.path.getsize(path)
        algorithm, _, expected = (self.checksum or '').partition(':')
        received = None
        if expected:
            try:
                received = checksum(path, algorithm)
            except ValueError:  # An algorithm that this system does not have
                expected = ''
        if (self.size is None or self.size == size) and (
            not expected or expected.lower() == received
        ):
            return
        got = f'{size} bytes' + (f', checksum {algorithm}:{received}' if received else '')
        wanted = ', '.join(
            ([f'{self.size} bytes'] if self.size is not None else [])
            + ([f'checksum {self.checksum}'] if expected else [])
        )
        raise UploadError(
            f"File '{self.key}' was not saved: it came with {got}, but the record tells {wanted}. "
            + 'Nothing was saved. Try again.'
        )

    @property
    def key(self) -> str:
        """The name of the file in the record."""
        return self._data['key']

    @property
    def size(self) -> int | None:
        """The size of the file in bytes."""
        return self._data.get('size')

    @property
    def checksum(self) -> str | None:
        """The checksum of the file, such as ``md5:<hash>``."""
        return self._data.get('checksum')

    @property
    def status(self) -> str | None:
        """The status of the upload, 'pending' or 'completed'."""
        return self._data.get('status')

    @property
    def links(self) -> dict[str, Any]:
        """The links of the file."""
        return self._data['links']

    @property
    def data(self) -> dict[str, Any]:
        """The file entry, as given by the service."""
        return self._data

    @property
    def api(self) -> Client:
        """The client used to access the service."""
        return self._api


class DraftFile(RecordFile):
    """Represents a file of a draft.

    An upload has three steps: `DraftFiles.create()`, `upload()` and `commit()`.
    `Draft.upload_file()` does the three.
    """

    def upload(self, filename: str, quietly: bool = False) -> Self:
        """Sends the content of a local file. Call `commit()` after it.

        Args:
            filename (str): The local file.
            quietly (bool=False): Hide the progress bar?

        Returns:
            DraftFile: The current object.

        """
        headers = {'Content-Type': 'application/octet-stream'}
        with FileReader(filename, progress=not quietly) as reader:
            # An empty body has no length to announce, so it is sent as plain bytes
            data = reader if len(reader) > 0 else b''
            self.api.http_put(self.links['content'], data=data, headers=headers)
        return self

    def commit(self, quietly: bool = False) -> Self:
        """Completes the upload of the file.

        Returns:
            DraftFile: The current object, with the size and checksum computed by the service.

        """
        self._data = self.api.http_post(self.links['commit']).json()
        if not quietly:
            logger.info(f"File '{self.key}' uploaded.")
        return self

    def delete(self, quietly: bool = False) -> None:
        """Deletes the file from the draft."""
        self.api.http_delete(self.links['self'])
        if not quietly:
            logger.info(f"File '{self.key}' deleted.")


class RecordFiles:
    """Represents the files of a record. A file is found by its name, as `files['file1.csv']`."""

    _file_class = RecordFile

    def __init__(self, data: dict[str, Any], api: Client) -> None:
        self._data = data
        self._api = api

    @property
    def _entries(self) -> list[dict[str, Any]]:
        entries = self._data.get('entries') or []
        # A record has its entries in a dict; the files endpoint has them in a list
        return list(entries.values()) if isinstance(entries, dict) else entries

    def __getitem__(self, key: str) -> RecordFile:
        # A name with accents can be kept in either Unicode form: compare the composed ones
        wanted = _composed(key)
        for entry in self._entries:
            if _composed(entry['key']) == wanted:
                return self._file_class(entry, self._api)
        raise KeyError(key)

    def __contains__(self, key: str) -> bool:
        return _composed(key) in {_composed(name) for name in self.keys()}

    def __len__(self) -> int:
        return len(self._entries)

    def __iter__(self) -> Iterator[RecordFile]:
        for entry in self._entries:
            yield self._file_class(entry, self._api)

    def __repr__(self) -> str:
        return repr(self._entries)

    def keys(self) -> list[str]:
        """The names of the files."""
        return [entry['key'] for entry in self._entries]

    @property
    def links(self) -> dict[str, Any]:
        """The links of the list of files."""
        return self._data['links']

    @property
    def data(self) -> dict[str, Any]:
        """The list of files, as given by the service."""
        return self._data

    @property
    def api(self) -> Client:
        """The client used to access the service."""
        return self._api


class DraftFiles(RecordFiles):
    """Represents the files of a draft."""

    _file_class = DraftFile

    def create(self, key: str) -> DraftFile:
        """Starts the upload of a file.

        Args:
            key (str): The name of the file in the draft.

        Returns:
            DraftFile: The new file, with no content.

        """
        response = self.api.http_post(self.links['self'], json=[{'key': key}])
        self._data = response.json()
        return self[key]


class Record:
    """Represents a published record.

    Args:
        data (Dict[str,Any]): The record, including 'id' and 'links' entries.
        api (InvenioRDM): The client used to access the service.

    Examples:

        >>> from zen import Zenodo
        >>> record = Zenodo().get_record('19341175')
        >>> record.title
        'Annual Land Use and Land Cover maps for the Brazilian Amazon (2000 - 2024)'
        >>> record.files.keys()
        ['rp-amazon-lulc-v3.zip']

    """

    _files_class = RecordFiles

    def __init__(self, data: dict[str, Any], api: Client) -> None:
        self._api = api
        self._set_data(data)

    def _set_data(self, data: dict[str, Any]) -> None:
        if not isinstance(data, dict):
            raise TypeError(
                'Invalid `data` parameter. Expecting a `dict` but got a '
                + f'`{type(data)}` instead.'
            )
        for entry in ('id', 'links'):
            if entry not in data:
                raise ValueError(f'Invalid `data` parameter. `{entry}` entry not found.')
        self._data = data
        self._files = None
        # The metadata and the custom fields that were put in the data together. Before the first
        # time, the custom fields are the ones that came with the data
        metadata, fields = data.get('metadata'), data.get('custom_fields')
        if (
            isinstance(metadata, Metadata)
            and not metadata.custom_fields
            and fields is not metadata.custom_fields
        ):
            fields = None  # They are not in the metadata, so they count as given
        self._linked: tuple[Metadata | None, dict[str, Any] | None] = (None, fields)
        self._join_custom_fields()

    def __repr__(self) -> str:
        return f"{type(self).__name__}(id={self.id!r}, title={self.title!r})"

    def refresh(self) -> Self:
        """Gets the data from the service again. It discards the changes that were not sent."""
        self._set_data(self.api.http_get(self.links['self']).json())
        return self

    def refresh_files(self) -> Self:
        """Gets the list of files from the service again."""
        data = self.api.http_get(self.links['files']).json()
        self._files = self._files_class(data, self.api)
        return self

    def to_json(self, filename: str) -> None:
        """Saves the data to a JSON file. The token is never saved.

        Args:
            filename (str): The name of the JSON file.

        """
        save_json(self.data, filename)

    def edit(self, quietly: bool = False) -> Draft:
        """Creates a draft to edit the published record.

        Returns:
            Draft: The draft of the same record.

        """
        draft = Draft(self.api.http_post(self.links['draft']).json(), self.api)
        if not quietly:
            logger.info(f"Draft (id={draft.id}) opened to edit the published record.")
        return draft

    def new_version(self, quietly: bool = False) -> Draft:
        """Creates a draft of a new version of the record. The new version has no files.

        Returns:
            Draft: The draft of the new version.

        """
        draft = Draft(self.api.http_post(self.links['versions']).json(), self.api)
        if not quietly:
            logger.info(f"Draft (id={draft.id}) created.")
        return draft

    @property
    def id(self) -> str:
        """The ID of the record."""
        return self._data['id']

    @property
    def concept_id(self) -> str | None:
        """The ID shared by all the versions of the record."""
        return (self._data.get('parent') or {}).get('id')

    @property
    def doi(self) -> str | None:
        """The DOI of the record. A draft has one only after `reserve_doi()`."""
        return ((self._data.get('pids') or {}).get('doi') or {}).get('identifier')

    @property
    def title(self) -> str:
        """The title of the record."""
        return self.metadata.get('title', '')

    @property
    def access(self) -> dict[str, Any]:
        """Who can access the record and its files."""
        return self._data.setdefault('access', {})

    @property
    def metadata(self) -> Metadata:
        """The metadata, in the format of InvenioRDM, with its fields documented. Its
        `custom_fields` are the ones of the record. `Draft.update()` sends the changes."""
        if not isinstance(self._data.get('metadata'), Metadata):
            self._link(Metadata(self._data.get('metadata')), self._own_fields())
        self._join_custom_fields()
        return self._data['metadata']

    def _own_fields(self) -> CustomFields:
        """The custom fields of the data. The object that the record has stays, and one that was
        given is copied, so it is not shared."""
        fields = self._data.get('custom_fields')
        if self._linked[0] is not None and self._is_linked(fields):
            return fields
        return CustomFields(deepcopy(fields))

    def _is_linked(self, fields: Any) -> bool:
        """Are these the custom fields that the record has, and not new ones given in the data?"""
        last, linked = self._linked
        return fields is linked or (last is not None and fields is last.custom_fields)

    def _link(self, metadata: Metadata, fields: CustomFields) -> None:
        """Puts a metadata and its custom fields in the data, the same object in both."""
        last = self._linked[0]
        if last is not None and last is not metadata:
            # The metadata that leaves is not of the record any more
            last.__dict__.pop('_holder', None)
            if last.custom_fields is fields:
                last.custom_fields = fields
        metadata.__dict__.update(custom_fields=fields, _holder=self._data)
        self._data['metadata'], self._data['custom_fields'] = metadata, fields
        self._linked = (metadata, fields)

    def _join_custom_fields(self) -> None:
        """Keeps the custom fields the same in the metadata and in the data. Both can be changed,
        and both can be given again in the data: a new dict wins over the metadata."""
        metadata, fields = self._data.get('metadata'), self._data.get('custom_fields')
        if not isinstance(metadata, Metadata):
            return
        is_same = fields is metadata.custom_fields
        if metadata._holder is not None and metadata._holder is not self._data:
            metadata = deepcopy(metadata)  # It is of another record
        if is_same or self._is_linked(fields):
            fields = metadata.custom_fields
        else:
            fields = self._own_fields()
        self._link(metadata, fields)

    @property
    def files(self) -> RecordFiles:
        """The files of the record."""
        if self._files is None:
            self.refresh_files()
        return self._files

    @property
    def links(self) -> dict[str, Any]:
        """The links of the record."""
        return self._data['links']

    @property
    def is_published(self) -> bool:
        """Is the record published? It is also true for a draft that edits a published record."""
        return bool(self._data.get('is_published'))

    @property
    def is_editing(self) -> bool:
        """Is it a draft that edits a published record?"""
        return self.is_published and bool(self._data.get('is_draft'))

    @property
    def data(self) -> dict[str, Any]:
        """The record, as given by the service, with the changes not sent yet. After `update()` or
        `refresh()` the record has a new answer: take it again."""
        _ = self.metadata  # So the custom fields given here are the ones that stay
        return self._data

    @property
    def api(self) -> Client:
        """The client used to access the service."""
        return self._api


class Draft(Record):
    """Represents a draft: a record that can still be changed.

    Args:
        data (Dict[str,Any]): The draft, including 'id' and 'links' entries.
        api (InvenioRDM): The client used to access the service.

    Examples:

        1. Create a draft and fill its metadata:

        >>> from zen import Zenodo
        >>> zen = Zenodo(url=Zenodo.sandbox_url, token='your_access_token')
        >>> draft = zen.create_draft()
        >>> draft.metadata.title = 'My dataset'
        >>> draft.metadata.resource_type = 'dataset'
        >>> draft.metadata.publication_date = '2021-06-30'
        >>> draft.metadata.creators.add('Silva, Ana')
        >>> draft.update()

        Or give it a `Metadata`:

        >>> draft.metadata = Metadata(
        ...     resource_type='dataset',
        ...     title='My dataset',
        ...     publication_date='2021-06-30',
        ...     creators=['Silva, Ana'],
        ... )
        >>> draft.update()

        2. Upload a file:

        >>> draft.upload_file('examples/file1.csv')

        3. Delete the draft:

        >>> draft.delete()

    """

    _files_class = DraftFiles

    def _set_data(self, data: dict[str, Any]) -> None:
        super()._set_data(data)
        # What the service has: `publish()` compares the draft with it
        self._answered = {field: _trimmed(data.get(field) or {}) for field in _TRACKED}

    def _set_metadata(self, value: dict[str, Any]) -> None:
        """Gives the draft a copy of a metadata. The custom fields of a `Metadata` go with it.

        A metadata with no publisher keeps the one of the draft. Set `metadata.publisher = None`
        to remove it.
        """
        publisher = self.metadata.get('publisher')
        if not isinstance(value, Metadata):
            copy = Metadata(deepcopy(value))
            if publisher and not copy.get('publisher'):
                copy['publisher'] = publisher
            self._link(copy, self._data['custom_fields'])
            return
        if value.placeholders:
            raise ValueError(
                f"The metadata has placeholders: {', '.join(sorted(value.placeholders))}. "
                + 'Fill them with `render()` first.'
            )
        copy = deepcopy(value)
        if publisher and not copy.get('publisher'):
            copy['publisher'] = publisher
        self._link(copy, copy.custom_fields)

    metadata = Record.metadata.setter(_set_metadata)
    metadata.__doc__ = (
        (Record.metadata.__doc__ or '')  # None with `python -OO`
        + ' A new metadata with no publisher keeps the one of the draft.'
    )

    def update(self, quietly: bool = False) -> Self:
        """Sends the changes made to the draft.

        The service saves the draft even when some fields are missing or invalid. They are listed
        in `errors`, with a warning, and must be fixed before `publish()`. Files not sent yet are
        in `errors` too, with no warning. The preview and the order of the files, if the service
        gave them, are sent back.

        Returns:
            Draft: The current object.

        """
        self._join_custom_fields()
        body = {
            field: self._data[field]
            for field in ('metadata', 'custom_fields', 'pids')
            if field in self._data
        }
        # The service adds to a known license fields that it does not accept back
        if body.get('metadata', {}).get('rights'):
            rights = [
                {'id': right['id']} if 'id' in right else right
                for right in body['metadata']['rights']
            ]
            body['metadata'] = {**body['metadata'], 'rights': rights}
        body['access'] = {
            field: self.access[field]
            for field in ('record', 'files', 'embargo')
            if field in self.access
        }
        kept = self._data.get('files') or {}
        preview, order = kept.get('default_preview'), kept.get('order') or []
        if self._files is not None and (preview or order):
            # The service refuses the name of a file that left, so the list is read again
            names = {_composed(name): name for name in self.refresh_files().files.keys()}
            preview = names.get(_composed(preview or ''))
            order = [names[_composed(name)] for name in order if _composed(name) in names]
        body['files'] = {'enabled': kept.get('enabled', True)}
        if preview:
            body['files']['default_preview'] = preview
        if order:
            body['files']['order'] = order
        files = self._files
        self._set_data(self.api.http_put(self.links['self'], json=body).json())
        self._files = files
        if not quietly:
            logger.info(f"Draft (id={self.id}) updated.")
        # Files are sent after the metadata: their absence is not warned, and publish() refuses it
        invalid = [error for error in self.errors if error.get('field') != 'files.enabled']
        if invalid:
            fields = '; '.join(
                f"{error.get('field')}: {' '.join(error.get('messages') or [])}"
                for error in invalid
            )
            warnings.warn(f"The draft has invalid fields. {fields}", stacklevel=2)
        return self

    @property
    def errors(self) -> list[dict[str, Any]]:
        """The missing or invalid fields found by the service in the last `update()`."""
        return self._data.get('errors') or []

    def reserve_doi(self, quietly: bool = False) -> Self:
        """Reserves a DOI for the draft, before it is published.

        Only the DOI and the links are taken from the answer: changes not sent yet stay.

        Returns:
            Draft: The current object, with its `doi`.

        """
        if self.doi is None:
            answer = self.api.http_post(self.links['reserve_doi']).json()
            for field in ('pids', 'links'):
                if field in answer:
                    self._data[field] = answer[field]
            if not quietly:
                logger.info(f"DOI {self.doi} reserved.")
        return self

    def publish(self, quietly: bool = False) -> Self:
        """Publishes the draft. A published record cannot be deleted.

        Changes to the metadata, the custom fields or the access that were not sent are not
        published: it raises a `ValueError`. Call `update()` to send them, or `refresh()` to leave
        them.

        Returns:
            Draft: The current object, now published.

        """
        self._join_custom_fields()
        changed = [
            field
            for field in _TRACKED
            if _trimmed(self._data.get(field) or {}) != self._answered[field]
        ]
        if changed:
            raise ValueError(
                f"The draft has changes that were not sent: {', '.join(changed)}. Call `update()` "
                + 'to send them, or `refresh()` to leave them.'
            )
        self._set_data(self.api.http_post(self.links['publish']).json())
        if not quietly:
            logger.info(f"Draft (id={self.id}) published.")
        return self

    def import_files(self, quietly: bool = False) -> Self:
        """Brings the files of the version before into this draft of a new version.

        A new version starts with no files. After the import, only the files that changed need to
        be uploaded. The service refuses it for a draft that is not a new version.

        Returns:
            Draft: The current object, with the files.

        """
        self.api.http_post(self.links['self'] + '/actions/files-import')
        self.refresh_files()
        # The preview and the order come with the files, and `update()` sends them back
        listed = self.files.data
        kept = {field: listed[field] for field in ('default_preview', 'order') if listed.get(field)}
        self._data['files'] = {**(self._data.get('files') or {}), **kept}
        if not quietly:
            logger.info(f"Draft (id={self.id}): {len(self.files)} file(s) imported.")
        return self

    def delete(self, quietly: bool = False) -> None:
        """Deletes the draft.

        If the record was never published, its files are deleted too. If the draft edits a published
        record, only the changes are lost.

        """
        self.api.http_delete(self.links['self'])
        if not quietly:
            logger.info(f"Draft (id={self.id}) deleted.")

    def upload_file(
        self,
        filename: str,
        key: str | None = None,
        max_retries: int | None = None,
        min_delay: float | None = None,
        max_delay: float | None = None,
        quietly: bool = False,
    ) -> DraftFile:
        """Uploads a file to the draft.

        A file that is already in the draft with the same content is not sent again. A file with the
        same name and other content is replaced. After the upload, the size and the checksum
        computed by the service must match the local file. The upload is tried again after a
        connection or server failure, always from the start of the file. It is not tried again
        after a 429: `zen.http` waited already, so the error is raised. If the file changes
        during the upload, the next try sends the new content, and a warning tells it.

        Args:
            filename (str): The local file, or its URL.
            key (Optional[str]=None): The name of the file in the draft. Defaults to the name of
                the local file, or to the name in the URL: for a link '.../files/<name>/content',
                the name; else the last part, decoded and with no query.
            max_retries (Optional[int]=None): The maximum number of tries. Defaults to the option
                `upload.max_tries`.
            min_delay (Optional[float]=None): The minimum delay between tries, in seconds. Defaults
                to the option `upload.min_delay`.
            max_delay (Optional[float]=None): The maximum delay between tries, in seconds.
                Defaults to the option `upload.max_delay`. The delay of each wait is a random
                number between the two.
            quietly (bool=False): Hide the messages and the progress bar?

        Returns:
            DraftFile: The uploaded file.

        """
        is_remote = filename.startswith(valid_schemas)
        if not is_remote and not os.path.isfile(filename):
            raise ValueError(f"Invalid `filename` parameter. File '{filename}' is invalid.")
        # The rules are read once, so a change of the options does not reach an upload that runs
        max_retries, min_delay, max_delay = upload_rules(max_retries, min_delay, max_delay)
        same_tries = settings.get('upload.same_error_tries')
        same_seconds = settings.get('upload.same_error_seconds')
        if key is None:
            key = file_name(filename)
        tempfile = None
        try:
            if is_remote:
                tempfile = temp_path(key)
                filename = download_file(filename, tempfile)
            # The date is read before the checksum: a change in between shows at the next try
            stat = os.stat(filename)
            size, date = stat.st_size, stat.st_mtime_ns
            md5 = checksum(filename, 'md5')
            changed = False
            lengths: list[float] = []
            errors: list[str] = []
            while True:
                start = monotonic()
                try:
                    return self._upload_once(filename, key, size, md5, quietly)
                except Exception as error:
                    if not is_transient(error):
                        raise
                    lengths.append(monotonic() - start)
                    errors.append(str(error).rstrip('.'))
                    # A wrong size or checksum may come from a file that changed during the upload
                    stat = os.stat(filename)
                    if isinstance(error, UploadError) or (stat.st_size, stat.st_mtime_ns) != (
                        size,
                        date,
                    ):
                        size, date = stat.st_size, stat.st_mtime_ns
                        new_md5 = checksum(filename, 'md5')
                        if new_md5 != md5:
                            changed = True
                            md5 = new_md5
                            if not quietly:
                                logger.warning(f"The file '{filename}' changed during the upload.")
                    cut = _cut_after(lengths, errors, same_tries, same_seconds)
                    if len(lengths) >= max_retries or cut is not None:
                        failed = UploadError(
                            self._not_sent(key, size, lengths, errors[-1], cut, changed)
                        )
                        failed.error = error  # The last error, kept out of the traceback
                        raise failed from None
                    delay = uniform(min_delay, max_delay)
                    if not quietly:
                        shown = f'{delay:.1f}'.removesuffix('.0')
                        logger.warning(
                            f"'{key}', try {len(lengths)} of {max_retries}, failed after "
                            + f'{lengths[-1]:.0f} s: {errors[-1]}. Trying again in {shown} s.'
                        )
                    sleep(delay)
        finally:
            if tempfile is not None and os.path.isfile(tempfile):
                os.remove(tempfile)

    def _not_sent(
        self,
        key: str,
        size: int,
        lengths: list[float],
        error: str,
        cut: float | None,
        changed: bool = False,
    ) -> str:
        """The message of an upload that failed: what, where, why, and what to do."""
        host = urlsplit(self.links['self']).netloc
        text = (
            f"'{key}' ({size_text(size)}) was not sent to draft {self.id} ({host}): "
            + f'{len(lengths)} tries failed. The last: {error}.'
        )
        if cut is not None and 'timed out' in error:
            text += (
                f' Each try stopped after about {cut:.0f} s with nothing moving: the line, a proxy '
                + 'or the service does not take the data, or does not answer. Try again later.'
            )
        elif cut is not None:
            text += (
                f' With the same error, each try stopped after about {cut:.0f} s: something on '
                + 'the way limits how long a request may take, such as a proxy or the service.'
            )
        if changed:
            text += ' The file changed during the tries.'
        return text + ' Nothing was published, and the draft stays open: run it again to go on.'

    def _upload_once(
        self, filename: str, key: str, size: int, md5: str, quietly: bool
    ) -> DraftFile:
        def matches(file: DraftFile) -> bool:
            return file.size == size and file.checksum == f'md5:{md5}'

        # The list tells what an earlier try, or an earlier run, left in the draft
        self.refresh_files()
        if key in self.files:
            file = self.files[key]
            if file.status == 'completed' and matches(file):
                if not quietly:
                    logger.info(f"File '{key}' is already in the draft.")
                return file
            file.delete(quietly=True)
        file = self.files.create(key)
        file.upload(filename, quietly)
        file.commit(quietly=True)
        if not matches(file):
            raise UploadError(
                f"File '{key}' is stored with size {file.size} and checksum "
                + f"{file.checksum}. Expecting size {size} and checksum md5:{md5}."
            )
        if not quietly:
            logger.info(f"File '{key}' uploaded.")
        self.refresh_files()
        return file
