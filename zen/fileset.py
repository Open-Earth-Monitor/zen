"""
The files of a dataset, named by a convention: `FileSet` and its `SourceFile` entries.

The name of a file says what it holds. A template, such as 'lc_{year}.tif', makes the names, and
each file keeps the values of its name as properties. They select the files of a part, and fill
the placeholders of a metadata. A file can be local or at a URL.

`FileSet` is `LocalFiles` without the deposition: the same template, `expand()`, `filter()`,
`merge()` and `summary()`. `upload()` sends the files to a draft.

Examples:
    ::

        from zen import FileSet, Metadata

        files = FileSet.from_template('lc_{year}.tif', root='maps/')
        files.expand(year=list(range(2000, 2021)))
        part = files.filter(year=range(2000, 2011))

        meta = Metadata(title='Land cover, {year_min} to {year_max}').render(part.summary())
        part.upload(draft)

"""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Collection, Iterator
from datetime import datetime
from numbers import Real
from typing import Any, Protocol, Self

from .http import read_headers
from .utils import (
    checksum,
    download_file,
    file_name,
    find_placeholders,
    load_json,
    logger,
    same_content,
    temp_path,
    valid_schemas,
)


class DraftLike(Protocol):
    """What `FileSet.upload()` needs of a draft."""

    @property
    def files(self) -> Any: ...

    def upload_file(self, filename: str, key: str | None = None, **kwargs) -> Any: ...


def _join(root: str, name: str) -> str:
    if root.startswith(valid_schemas):
        return root.rstrip('/') + '/' + name
    return os.path.join(root, name)


def _parse(template: str, name: str) -> dict[str, str]:
    """The values of the placeholders of a template in a name."""
    pattern = ''
    for text, placeholder in re.findall(r'([^{]*)(?:\{([A-Za-z_][A-Za-z0-9_]*)\})?', template):
        pattern += re.escape(text)
        if placeholder:
            pattern += f'(?P<{placeholder}>.+?)'
    found = re.fullmatch(pattern, name)
    return found.groupdict() if found else {}


_PLAIN_NUMBER = re.compile(r'-?[0-9]+(\.[0-9]+)?')


def _number(value: Any) -> Any:
    """A number, or a text of a plain number such as '-2', '05' or '1.5'. None for the rest."""
    if isinstance(value, Real):
        return value
    if isinstance(value, str) and _PLAIN_NUMBER.fullmatch(value):
        return float(value) if '.' in value else int(value)
    return None


def _in_range(value: Any, first: Any, last: Any) -> bool:
    if isinstance(value, str) and isinstance(first, str) and isinstance(last, str):
        return first <= value <= last
    number, low, high = _number(value), _number(first), _number(last)
    if number is not None and low is not None and high is not None:
        return low <= number <= high
    if isinstance(value, str):
        return str(first) <= value <= str(last)
    if isinstance(value, Real) and (isinstance(first, str) or isinstance(last, str)):
        raise ValueError(
            f'The value {value!r} is a number, but the ends {(first, last)!r} are not both numbers.'
        )
    return first <= value <= last


def _matches(value: Any, condition: Any) -> bool:
    if callable(condition):
        return bool(condition(value))
    if isinstance(condition, (str, bytes)):
        return str(value) == str(condition)
    if isinstance(condition, tuple) and len(condition) == 2:
        return _in_range(value, *condition)
    if isinstance(condition, Collection):
        return str(value) in {str(item) for item in condition}
    return str(value) == str(condition)


def _extreme(function: Callable, values: list[Any]) -> Any:
    """The `min` or `max` of the values. Numbers and texts of plain numbers compare as numbers,
    and the original value is given back."""
    if all(_number(value) is not None for value in values):
        return function(values, key=_number)
    return function(values)


def _min(values: list[Any]) -> Any:
    return _extreme(min, values)


def _max(values: list[Any]) -> Any:
    return _extreme(max, values)


class SourceFile(dict):
    """A file of a `FileSet`: its name in the record, where it is read, and its properties.

    It also keeps the size, date and checksum of the file. The checksum is computed again only
    when the size or the date change.

    Args:
        file (Union[str,Dict[str,Any]]): A path or URL, or the dict of a file. The dict of a
            `LocalFile` of the old API is also taken.

    Examples:

        >>> from zen import SourceFile
        >>> file = SourceFile('maps/lc_2000.tif')
        >>> file.name, file.size, file.checksum

    """

    def __init__(self, file: str | dict[str, Any]) -> None:
        if isinstance(file, str):
            if not file:
                raise ValueError('A file needs a path or a URL.')
            data = {'name': file_name(file), 'source': file, 'properties': {}}
        elif isinstance(file, dict):
            data = dict(file)
            if 'filename' in data:  # A LocalFile of the old API
                old = data
                data = {
                    'name': old['filename'],
                    'source': (old.get('links') or {}).get('download', old['filename']),
                    'properties': old.get('properties') or {},
                    'size': old.get('filesize'),
                    'date': old.get('filedate'),
                    'etag': old.get('etag'),
                    'checksum': old.get('checksum'),
                }
                data = {key: value for key, value in data.items() if value is not None}
            if 'name' not in data or 'source' not in data:
                raise ValueError("A file needs 'name' and 'source'.")
            data['properties'] = dict(data.get('properties') or {})
        else:
            raise TypeError(f'A file is a `str` or a `dict`, but got `{type(file).__name__}`.')
        super().__init__(data)

    def __repr__(self) -> str:
        return f'SourceFile({self.source!r})'

    @property
    def name(self) -> str:
        """The name of the file in the record."""
        return self['name']

    @property
    def source(self) -> str:
        """Where the file is read, a path or a URL."""
        return self['source']

    @property
    def properties(self) -> dict[str, Any]:
        """The values of the placeholders of its name."""
        return self['properties']

    @property
    def placeholders(self) -> set[str]:
        """The placeholders still in its name."""
        return find_placeholders(self.name, None)

    @property
    def is_remote(self) -> bool:
        """Is the file at a URL?"""
        return self.source.startswith(valid_schemas)

    @property
    def size(self) -> int | None:
        """The size in bytes. None for a URL that does not tell it."""
        if 'size' not in self:
            self.refresh()
        return self.get('size')

    @property
    def date(self) -> str | None:
        """The date of the last change. None for a URL that does not tell it."""
        if 'date' not in self:
            self.refresh()
        return self.get('date')

    @property
    def checksum(self) -> str:
        """The MD5 checksum. A file at a URL is downloaded to compute it."""
        if 'checksum' not in self:
            self.refresh()
            if self.is_remote:
                path = temp_path(self.name)
                try:
                    download_file(self.source, path)
                    self['checksum'] = checksum(path, 'md5')
                finally:
                    os.remove(path)
            else:
                self['checksum'] = checksum(self.source, 'md5')
        return self['checksum']

    def refresh(self) -> Self:
        """Reads the size and the date of the file again, and the ETag of a file at a URL. If one
        changed, the checksum is dropped. It is dropped too when the server gives no date and no
        ETag that tell the same content: then the file is downloaded to compute it."""
        etag = None
        if self.is_remote:
            headers = read_headers(self.source)
            length, modified = headers.get('Content-Length'), headers.get('Last-Modified')
            size = int(length) if length else None
            date, etag = None, headers.get('ETag')
            if modified:
                date = datetime.strptime(modified, '%a, %d %b %Y %H:%M:%S %Z').isoformat()
        elif os.path.isfile(self.source):
            size = os.path.getsize(self.source)
            date = datetime.fromtimestamp(os.path.getmtime(self.source)).isoformat()
        else:
            raise ValueError(f"File '{self.source}' is not found.")
        new = {'size': size, 'date': date, 'etag': etag}
        if not same_content(self, new):
            self.pop('checksum', None)
        self.update({key: value for key, value in new.items() if value is not None})
        return self

    def _expanded(self, values: dict[str, Any]) -> SourceFile:
        file = SourceFile(self)
        for key, value in values.items():
            file['name'] = file['name'].replace('{' + key + '}', str(value))
            file['source'] = file['source'].replace('{' + key + '}', str(value))
            file['properties'][key] = value
        return file


class FileSet:
    """The files of a dataset, named by a convention.

    Args:
        files (Optional[List[Union[str,Dict[str,Any]]]]=None): Paths, URLs or dicts of files.
        template (Optional[str]=None): A template of the names, to read their properties.

    Examples:

        1. From a template, with every combination of the values:

        >>> files = FileSet.from_template('wv_{stat}_{start}_{end}.tif', root='wv/')
        >>> files.expand(stat=['m', 'sd'])
        >>> files.expand(start=['20000101', '20000201'], end=['20000131', '20000229'])
        >>> len(files)
        4

        2. From files that exist:

        >>> import glob
        >>> files = FileSet(sorted(glob.glob('maps/*.tif')), template='lc_{year}.tif')
        >>> len(files)
        21

        3. The files of a part, and the summary of their properties:

        >>> part = files.filter(year=('2000', '2010'))
        >>> len(part)
        11
        >>> part.summary()
        {'year_min': '2000', 'year_max': '2010'}

    """

    @classmethod
    def from_template(cls, template: str, root: str | None = None) -> Self:
        """A set with one name that has placeholders. `expand()` gives their values.

        Args:
            template (str): The name of the files, with placeholders such as '{year}'.
            root (Optional[str]=None): The folder or URL where the files are read. With no root,
                a template that is a URL, an absolute path, or starts with './' or '../' is the
                source, and the name of the file is its last part.

        """
        source = template if root is None else _join(root, template)
        name = template
        if root is None and (
            template.startswith(('./', '../', *valid_schemas)) or os.path.isabs(template)
        ):
            name = file_name(template)
        files = cls([{'name': name, 'source': source}])
        files._placeholders = find_placeholders(template, None)
        return files

    @classmethod
    def from_file(cls, file: str) -> Self:
        """Reads the files from a JSON file: a list of files, or the 'localfiles' of a dataset of
        the old API."""
        data = load_json(file)
        if isinstance(data, dict):
            data = data.get('localfiles', data.get('files'))
        if not isinstance(data, list):
            raise ValueError(f'The file {file} has no list of files.')
        return cls(data)

    def __init__(
        self, files: list[str | dict[str, Any]] | None = None, template: str | None = None
    ) -> None:
        self._placeholders: set[str] = set()
        self._set([SourceFile(file) for file in files or []])
        if template is not None:
            for file in self._files:
                file.properties.update(_parse(template, file.name))

    def _set(self, files: list[SourceFile]) -> None:
        index: dict[str, SourceFile] = {}
        for file in files:
            if file.name in index:
                raise ValueError(f"Two files have the name '{file.name}'.")
            index[file.name] = file
        self._files, self._index = files, index

    def _ready(self) -> None:
        if self._placeholders:
            raise ValueError(
                f"The names still have placeholders: {', '.join(sorted(self._placeholders))}. "
                + 'Use `expand()` first.'
            )

    def __repr__(self) -> str:
        return f'<FileSet: {len(self)} file(s)>'

    def __len__(self) -> int:
        return len(self._files)

    def __iter__(self) -> Iterator[SourceFile]:
        return iter(self._files)

    def __getitem__(self, key: int | str) -> SourceFile:
        return self._index[key] if isinstance(key, str) else self._files[key]

    def __contains__(self, item: str | SourceFile) -> bool:
        return (item.name if isinstance(item, SourceFile) else item) in self._index

    def expand(self, **values: Any) -> Self:
        """Gives values to the placeholders of the names.

        The values given in one call go together: the first of each, then the second, and so on.
        Calls in sequence combine: each file is made with each value.

        Args:
            **values: A list of values for each placeholder, or one value.

        Returns:
            FileSet: This set, with the new files.

        """
        if not self._placeholders:
            raise ValueError('There is no placeholder to expand.')
        unknown = sorted(set(values) - self._placeholders)
        if unknown:
            raise ValueError(
                f"Placeholders not found: {', '.join(unknown)}. "
                + f"The placeholders are: {', '.join(sorted(self._placeholders))}."
            )
        lists = {
            key: list(value) if isinstance(value, (list, tuple, range)) else [value]
            for key, value in values.items()
        }
        if len({len(value) for value in lists.values()}) > 1:
            raise ValueError('The lists of values must have the same length.')
        rows = [dict(zip(lists, row, strict=True)) for row in zip(*lists.values(), strict=True)]
        self._set([file._expanded(row) for file in self._files for row in rows])
        self._placeholders -= set(values)
        return self

    def filter(self, function: Callable[[SourceFile], bool] | None = None, **conditions) -> FileSet:
        """Returns a new set with the files that match. The files are the same objects.

        Args:
            function (Optional[Callable]=None): Takes a file and says if it is in.
            **conditions: For each property, a value; a list, a range or any other collection
                of values (a tuple that does not have two values, a set, the keys of a dict);
                a tuple `(first, last)`; or a function of the value. A value or a list compares as
                texts, so 5 and '5' match. A tuple of texts compares a text as a text. With a
                number in the value or in the ends, texts such as '05' and '1.5' are read as
                numbers. A number with an end that is another text gives a `ValueError`.

        Examples:

            >>> files = FileSet.from_template('lc_{stat}_{year}.tif')
            >>> files = files.expand(stat=['m', 'sd']).expand(year=range(2000, 2021))
            >>> len(files.filter(stat='m', year=(2000, 2002)))
            3
            >>> len(files.filter(year=range(2000, 2011)))
            22
            >>> len(files.filter(lambda file: file.name.endswith('_m_2020.tif')))
            1

        """
        self._ready()

        def selected(file: SourceFile) -> bool:
            if function is not None and not function(file):
                return False
            return all(
                key in file.properties and _matches(file.properties[key], condition)
                for key, condition in conditions.items()
            )

        files = FileSet()
        files._set([file for file in self._files if selected(file)])
        return files

    def merge(self, other: FileSet) -> Self:
        """Adds the files of another set. A file with the same name is replaced."""
        self._ready()
        other._ready()
        files = list(self._files)
        for file in other:
            if file.name in self._index:
                files[files.index(self._index[file.name])] = file
            else:
                files.append(file)
        self._set(files)
        return self

    def add(self, files: list[str | dict[str, Any]], template: str | None = None) -> Self:
        """Adds files: paths, URLs or dicts. A file with the same name is replaced."""
        return self.merge(FileSet(files, template))

    def remove(self, key: int | str) -> Self:
        """Removes a file, by its name or its position."""
        file = self[key]
        self._set([item for item in self._files if item is not file])
        return self

    def summary(self, properties: list[str] | None = None, **functions) -> dict[str, Any]:
        """The smallest and largest value of each property, to fill a metadata.

        Args:
            properties (Optional[List[str]]=None): The properties. Defaults to all.
            **functions: Other summaries, such as `count=len`. Each gives '<property>_<name>'.

        Returns:
            Dict[str,Any]: Such as `{'year_min': 2000, 'year_max': 2010}`.

        """
        self._ready()
        functions = {'min': _min, 'max': _max, **functions}
        summary = {}
        for name in properties or self.properties:
            values = [
                file.properties[name]
                for file in self._files
                if file.properties.get(name) not in (None, '')
            ]
            for function_name, function in functions.items():
                summary[f'{name}_{function_name}'] = function(values) if values else None
        return summary

    def upload(
        self,
        draft: DraftLike,
        quietly: bool = False,
        on_upload: Callable[[SourceFile], Any] | None = None,
        **retries,
    ) -> Self:
        """Sends the files to a draft. A file already there, with the same checksum, is not sent.

        A file at a URL is downloaded just before its upload, and is not downloaded again while
        it does not change. Files in the draft that are not in the set stay there.

        A file at a URL whose server gives no date and no ETag is downloaded each time that it is
        looked at, to see if it changed: more than once in a `sync()`.

        Args:
            draft (Draft): The draft.
            quietly (bool=False): Hide the messages and the progress bars?
            on_upload (Optional[Callable]=None): Called with each file after it is sent, such as
                to save a state.
            **retries: `max_retries`, `min_delay` and `max_delay` of `Draft.upload_file()`.

        Returns:
            FileSet: This set, with the checksums of the files.

        """
        self._ready()
        for file in self._files:
            file.refresh()
            if file.name in draft.files and 'checksum' in file:
                sent = draft.files[file.name]
                if (
                    sent.status == 'completed'
                    and sent.checksum == f"md5:{file['checksum']}"
                    and file.get('size') in (None, sent.size)
                ):
                    if not quietly:
                        logger.info(f"File '{file.name}' is already in the draft.")
                    continue
            sent = draft.upload_file(file.source, key=file.name, quietly=quietly, **retries)
            file['checksum'] = sent.checksum.removeprefix('md5:')
            if on_upload is not None:
                on_upload(file)
        return self

    @property
    def names(self) -> list[str]:
        """The names of the files."""
        return [file.name for file in self._files]

    @property
    def size(self) -> int:
        """The size of all the files, in bytes, as far as it is known."""
        self._ready()
        return sum(file.size or 0 for file in self._files)

    @property
    def placeholders(self) -> set[str]:
        """The placeholders that still need values."""
        return set(self._placeholders)

    @property
    def properties(self) -> list[str]:
        """The names of the properties of the files."""
        return sorted({name for file in self._files for name in file.properties})

    @property
    def data(self) -> list[dict[str, Any]]:
        """The files, as dicts that go to a JSON file and back."""
        return [dict(file, properties=dict(file.properties)) for file in self._files]
