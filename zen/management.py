"""
The management of datasets on a service: a `DatasetRecord` is one record and its files, and a
`DatasetCollection` is many records in order, as the parts of one dataset.

A dataset record joins a `FileSet` (your files, local or at URLs) and a `Metadata` to a record on
the service, draft or published. It keeps both in its own state file: the files with their sizes,
dates and checksums, what the service answered about the record, and the last metadata sent.

`plan()` says what `sync()` would do. `sync()` sends what changed, and stops for your review: it
never publishes, and never makes a new version. `publish()` and `new_version()` are always asked
for.

Examples:
    ::

        from zen import DatasetRecord, FileSet, Metadata, Zenodo

        # The sandbox is a Zenodo for tests. Use Zenodo.url for the real one
        zen = Zenodo(Zenodo.sandbox_url, token)
        files = FileSet.from_template('lc_{year}.tif', root='maps/')
        files.expand(year=list(range(2000, 2021)))
        lc = DatasetRecord('lc.json', files, Metadata(
            resource_type='dataset',
            title='Land cover of the Cerrado, {year_min} to {year_max}',
            publication_date='2021-06-30',
            creators=['Silva, Ana'],
        ))
        print(lc.plan(zen))   # what would change, without changing anything
        lc.sync(zen)          # create the draft or open it, send what changed
        lc.publish(zen)       # after your review on the website

"""

from __future__ import annotations

import json
import os
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Protocol

from .description import Metadata
from .errors import InvenioRDMError
from .fileset import FileSet
from .utils import load_json, logger, save_json, size_text


class Client(Protocol):
    """What a dataset record needs of the client of the service."""

    base_url: str

    def create_draft(self, quietly: bool = False) -> Any: ...

    def get_draft(self, id: str) -> Any: ...

    def get_record(self, id: str) -> Any: ...


def _composed(name: str) -> str:
    return unicodedata.normalize('NFC', name)


def _plain(data: Any) -> Any:
    """The data as it comes back from a JSON file."""
    return json.loads(json.dumps(data))


@dataclass
class Plan:
    """What `sync()` would do to a record.

    Attributes:
        name (str): The state file of the record.
        record (str): The record on the service: 'new' (none yet), 'draft' (not published, or a
            new version), 'editing' (a published record with a draft open) or 'published'.
        metadata (bool): Is the metadata to be sent?
        send (List[str]): The files to send.
        remove (List[str]): The files to remove from the record.
        size (int): The bytes to send.

    """

    name: str
    record: str
    metadata: bool = False
    send: list[str] = field(default_factory=list)
    remove: list[str] = field(default_factory=list)
    size: int = 0

    @property
    def changes(self) -> bool:
        """Is there anything to send?"""
        return self.metadata or bool(self.send or self.remove)

    @property
    def blocked(self) -> bool:
        """Did the files of a published record change? Then a new version is needed."""
        return self.record in ('published', 'editing') and bool(self.send or self.remove)

    def __str__(self) -> str:
        record = 'new record' if self.record == 'new' else self.record
        parts = []
        if self.metadata:
            parts.append('metadata')
        if self.send:
            parts.append(f'{len(self.send)} file(s) to send, {size_text(self.size)}')
        if self.remove:
            parts.append(f'{len(self.remove)} file(s) to remove')
        text = f"{self.name}: {record}, {', '.join(parts) if parts else 'nothing to do'}"
        if self.blocked:
            text += '. The files of a published record changed: run new_version() first'
        return text


class DatasetRecord:
    """A record on the service and its files, kept in a state file.

    Args:
        path (str): The state file. It is read if it exists, and written by `sync()`. A
            `dataset.json` of `LocalFiles` of the old API is also read.
        files (Optional[FileSet]=None): The files. Defaults to the ones of the state file. Files
            already in the state keep their checksums, so they are not computed again.
        metadata (Optional[Metadata]=None): The metadata, which can be a template. Its
            placeholders are filled by `files.summary()` and `values`. Without it, the metadata on
            the service is not changed.
        values (Optional[Dict[str,Any]]=None): More values for the placeholders.
        record (Optional[str]=None): The id of a record that exists, when there is no state file.

    """

    def __init__(
        self,
        path: str,
        files: FileSet | None = None,
        metadata: Metadata | None = None,
        values: dict[str, Any] | None = None,
        record: str | None = None,
    ) -> None:
        self.path = path
        self.metadata = metadata
        self.values = dict(values or {})
        state = load_json(path) if os.path.isfile(path) else {}
        if 'localfiles' in state:  # A dataset of LocalFiles, of the old API
            zenodo = state.get('zenodo') or {}
            state = {
                'files': FileSet(state['localfiles']).data,
                'record': {'id': str(zenodo['id'])} if 'id' in zenodo else None,
            }
        if record is not None and not state.get('record'):
            state['record'] = {'id': str(record)}
        self._state = state
        saved = FileSet(state.get('files') or [])
        if files is None:
            files = saved
        else:
            for file in files:
                old = saved[file.name] if file.name in saved else None
                if old is not None and old.source == file.source:
                    for key in ('size', 'date', 'checksum'):
                        if key in old and key not in file:
                            file[key] = old[key]
        self.files = files

    def __repr__(self) -> str:
        return f'DatasetRecord({self.path!r}, {len(self.files)} file(s))'

    @property
    def record_id(self) -> str | None:
        """The id of the record on the service, or None before the first `sync()`."""
        return (self._state.get('record') or {}).get('id')

    @property
    def doi(self) -> str | None:
        """The DOI of the record, once published or reserved with `reserve_doi()`."""
        pids = (self._state.get('record') or {}).get('pids') or {}
        return (pids.get('doi') or {}).get('identifier')

    def rendered(self) -> Metadata | None:
        """The metadata to send: the template with its placeholders filled."""
        if self.metadata is None:
            return None
        values = {**(self.files.summary() if len(self.files) else {}), **self.values}
        metadata = self.metadata.render(values)
        if self._state.get('version'):
            metadata.version = self._state['version']
        return metadata

    def save(self) -> None:
        """Writes the state file. A crash while writing leaves the file before it."""
        temp = self.path + '.tmp'
        save_json({**self._state, 'files': self.files.data}, temp)
        os.replace(temp, self.path)

    def _remember(self, record: Any) -> None:
        self._state['record'] = _plain(record.data)

    def _check_service(self, zen: Client) -> None:
        service = self._state.get('service')
        if service is not None and service != zen.base_url:
            raise ValueError(f"'{self.path}' is of the service {service}, not of {zen.base_url}.")

    def _remote(self, zen: Client) -> Any:
        """The draft of the record, if one is open, else the published record."""
        id = self.record_id
        if id is None:
            return None
        try:
            return zen.get_draft(id)
        except InvenioRDMError as error:
            if error.status_code != 404:
                raise
        try:
            return zen.get_record(id)
        except InvenioRDMError as error:
            if error.status_code == 404:
                raise ValueError(
                    f"The record {id} of '{self.path}' is not found in {zen.base_url}."
                ) from error
            raise

    @staticmethod
    def _status(remote: Any) -> str:
        if remote is None:
            return 'new'
        if not remote.is_published:
            return 'draft'
        return 'editing' if remote.data.get('is_draft') else 'published'

    def _plan(self, zen: Client) -> tuple[Plan, Any]:
        self._check_service(zen)
        remote = self._remote(zen)
        plan = Plan(self.path, self._status(remote))
        rendered = self.rendered()
        if rendered is not None:
            plan.metadata = self._state.get('metadata') != _plain(rendered) or self._state.get(
                'custom_fields'
            ) != _plain(rendered.custom_fields)
        sent = {} if remote is None else {_composed(file.key): file for file in remote.files}
        for file in self.files:
            file.refresh()
            there = sent.get(_composed(file.name))
            if there is not None and 'checksum' not in file and file.is_remote:
                # A file at a URL is not downloaded to compare: the same size takes the checksum
                if file.size is not None and file.size == there.size:
                    file['checksum'] = (there.checksum or '').removeprefix('md5:')
            if there is None or there.checksum != f'md5:{file.checksum}':
                plan.send.append(file.name)
                plan.size += file.size or 0
        names = {_composed(name) for name in self.files.names}
        plan.remove = [file.key for file in sent.values() if _composed(file.key) not in names]
        return plan, remote

    def plan(self, zen: Client) -> Plan:
        """Says what `sync()` would do. It only reads the service.

        Args:
            zen (InvenioRDM): The client of the service.

        """
        return self._plan(zen)[0]

    def sync(self, zen: Client, quietly: bool = False) -> Plan:
        """Sends what changed. It never publishes and never makes a new version.

        A record not yet published gets the metadata and the files. A published record whose
        metadata changed is opened for editing, and gets the metadata: no new version. If the files
        of a published record changed, nothing is sent: run `new_version()` first.

        Args:
            zen (InvenioRDM): The client of the service.
            quietly (bool=False): Hide the messages and the progress bars?

        Returns:
            Plan: What was done.

        """
        plan, remote = self._plan(zen)
        if not quietly:
            logger.info(str(plan))
        if plan.blocked or not plan.changes:
            return plan
        self._state['service'] = zen.base_url
        if plan.record == 'new':
            draft = zen.create_draft(quietly=quietly)
        elif plan.record == 'published':
            draft = remote.edit(quietly=quietly)
        else:
            draft = remote
        self._remember(draft)
        self.save()
        if plan.metadata:
            rendered = self.rendered()
            for key, value in rendered.items():
                draft.metadata[key] = _plain(value)
            for key, value in rendered.custom_fields.items():
                draft.metadata.custom_fields[key] = _plain(value)
            draft.update(quietly=quietly)
            self._state['metadata'] = _plain(rendered)
            self._state['custom_fields'] = _plain(rendered.custom_fields)
            self.save()
        if plan.remove:
            for name in plan.remove:
                draft.files[name].delete(quietly=quietly)
            draft.refresh_files()
        if plan.send:
            self.files.upload(draft, quietly=quietly, on_upload=lambda file: self.save())
        self._remember(draft)
        self.save()
        return plan

    def reserve_doi(self, zen: Client, quietly: bool = False) -> str:
        """Reserves the DOI of the record, before it is published, creating an empty draft if
        there is none. A published record keeps its DOI. Nothing else is sent.

        Returns:
            str: The DOI.

        """
        self._check_service(zen)
        remote = self._remote(zen)
        if remote is None:
            self._state['service'] = zen.base_url
            remote = zen.create_draft(quietly=quietly)
        if remote.doi is None:
            remote.reserve_doi(quietly=quietly)
        self._remember(remote)
        self.save()
        return remote.doi

    def publish(self, zen: Client, quietly: bool = False) -> Any:
        """Publishes the draft of the record, after your review. A published record stays.

        Raises:
            ValueError: When there is no draft, or when something was not sent yet.

        Returns:
            Draft: The published record.

        """
        plan, remote = self._plan(zen)
        if plan.record in ('new', 'published'):
            raise ValueError(f"'{self.path}': there is no draft to publish. Run sync() first.")
        if plan.changes:
            raise ValueError(f'Some changes were not sent. Run sync() first. {plan}')
        remote.publish(quietly=quietly)
        self._remember(remote)
        self.save()
        return remote

    def new_version(self, zen: Client, version: str | None = None, quietly: bool = False) -> Any:
        """Makes a draft of a new version, with the files of the version before.

        Then `sync()` sends only the files that changed, and removes the ones that left. The
        metadata is sent again.

        Args:
            zen (InvenioRDM): The client of the service.
            version (Optional[str]=None): The version, such as 'v20240619'. It goes in the
                metadata.
            quietly (bool=False): Hide the messages?

        Returns:
            Draft: The draft of the new version.

        """
        plan, remote = self._plan(zen)
        if plan.record != 'published':
            raise ValueError(
                f"'{self.path}': only a published record with no draft open gets a new version."
            )
        draft = remote.new_version(quietly=quietly)
        draft.import_files(quietly=quietly)
        if version is not None:
            self._state['version'] = version
        self._state['metadata'] = None
        self._state['custom_fields'] = None
        self._remember(draft)
        self.save()
        return draft


class CollectionPlan(list):
    """What `sync()` would do to each record of a collection: a list of `Plan`."""

    @property
    def changes(self) -> bool:
        """Is there anything to send?"""
        return any(plan.changes for plan in self)

    @property
    def blocked(self) -> bool:
        """Did the files of a published record change?"""
        return any(plan.blocked for plan in self)

    def __str__(self) -> str:
        files = sum(len(plan.send) for plan in self)
        size = sum(plan.size for plan in self)
        lines = [str(plan) for plan in self]
        lines.append(f'{len(self)} record(s), {files} file(s) to send, {size_text(size)}.')
        return '\n'.join(lines)


class DatasetCollection:
    """Many dataset records in order, as the parts of one dataset.

    Each part is a `DatasetRecord`, with its own state file in the folder: `part_01.json`,
    `part_02.json` and so on, in the order of `add()`. The collection links the records in order,
    checks that each part fits in a record, and runs `sync()`, `publish()` and `new_version()` on
    all of them. When the collection is in your way, use its records.

    Args:
        folder (str): The folder of the state files.
        metadata (Optional[Metadata]=None): The metadata of all the parts, which can be a
            template. The placeholder `{part}` gets the name of the part.
        values (Optional[Dict[str,Any]]=None): More values for the placeholders.
        limit (int=50_000_000_000): The most bytes in a record: 50 GB on Zenodo.

    Examples:
        ::

            from zen import DatasetCollection, FileSet, Metadata

            maps = FileSet.from_template('lc_{year}.tif', root='maps/')
            maps.expand(year=list(range(2000, 2021)))
            lc = DatasetCollection('lc/', metadata=Metadata(
                resource_type='dataset',
                title='Land cover: {part} ({year_min}-{year_max})',
                publication_date='2021-06-30',
                creators=['Silva, Ana'],
            ))
            for first in range(2000, 2021, 7):
                lc.add('Maps by year', maps.filter(year=range(first, first + 7)))
            print(lc.plan(zen))
            lc.sync(zen)
            lc.publish(zen)     # after your review on the website

    """

    def __init__(
        self,
        folder: str,
        metadata: Metadata | None = None,
        values: dict[str, Any] | None = None,
        limit: int = 50 * 10**9,
    ) -> None:
        self.folder = folder
        self.metadata = metadata
        self.values = dict(values or {})
        self.limit = limit
        self.parts: list[str] = []
        self.records: list[DatasetRecord] = []
        self._previews: list[set[str]] = []

    def __repr__(self) -> str:
        return f'DatasetCollection({self.folder!r}, {len(self.records)} record(s))'

    def __len__(self) -> int:
        return len(self.records)

    def add(
        self,
        part: str,
        files: FileSet,
        preview: str | None = None,
        values: dict[str, Any] | None = None,
        record: str | None = None,
    ) -> DatasetRecord:
        """Adds a part, as the next record.

        Args:
            part (str): The name of the part, for the placeholder `{part}`.
            files (FileSet): The files of the part.
            preview (Optional[str]=None): A file to add to the record, such as a figure. The same
                preview can go in many parts.
            values (Optional[Dict[str,Any]]=None): More values for the placeholders of this part.
            record (Optional[str]=None): The id of a record that exists, when the part has no
                state file yet.

        Returns:
            DatasetRecord: The record of the part.

        """
        values = {
            **(files.summary() if len(files) else {}),
            'part': part,
            **self.values,
            **(values or {}),
        }
        previews: set[str] = set()
        if preview is not None:
            files = files.filter()
            files.add([preview])
            previews = {files.names[-1]}
        path = os.path.join(self.folder, f'part_{len(self.records) + 1:02d}.json')
        record = DatasetRecord(path, files, values=values, record=record)
        self.parts.append(part)
        self.records.append(record)
        self._previews.append(previews)
        self._link()
        return record

    def check(self) -> None:
        """Checks that each part fits in a record, and that no file is in two parts.

        Raises:
            ValueError: Saying which part does not.

        """
        seen: dict[str, int] = {}
        parts = zip(self.parts, self.records, strict=True)
        for number, (part, record) in enumerate(parts, start=1):
            size = record.files.size
            if size > self.limit:
                raise ValueError(
                    f'Part {number} ({part}) has {size_text(size)}, more than the '
                    + f'{size_text(self.limit)} of a record.'
                )
            for name in record.files.names:
                if name in self._previews[number - 1]:
                    continue
                if name in seen:
                    raise ValueError(f'The file {name} is in the parts {seen[name]} and {number}.')
                seen[name] = number

    def _link(self) -> None:
        """Gives each record the metadata, linked to the records before and after it."""
        if self.metadata is None:
            return
        kind = self.metadata.resource_type
        for number, record in enumerate(self.records):
            metadata = Metadata(
                json.loads(json.dumps(dict(self.metadata))),
                json.loads(json.dumps(dict(self.metadata.custom_fields))),
            )
            before = self.records[number - 1].doi if number > 0 else None
            after = self.records[number + 1].doi if number + 1 < len(self.records) else None
            if before is not None:
                metadata.related_identifiers.add(before, 'continues', kind, 'doi')
            if after is not None:
                metadata.related_identifiers.add(after, 'iscontinuedby', kind, 'doi')
            record.metadata = metadata

    def plan(self, zen: Client) -> CollectionPlan:
        """Says what `sync()` would do, record by record. It only reads the service.

        The links to the records not yet created are added by `sync()`.

        """
        self.check()
        self._link()
        return CollectionPlan(record.plan(zen) for record in self.records)

    def sync(self, zen: Client, quietly: bool = False) -> CollectionPlan:
        """Sends what changed in each record. It never publishes and never makes a new version.

        First the parts are checked, and the files of the published records: if one of those
        changed, nothing is sent. Then each record gets a DOI, so they can be linked, and
        `DatasetRecord.sync()` runs on each.

        Returns:
            CollectionPlan: What was done.

        """
        plans = self.plan(zen)
        if plans.blocked:
            if not quietly:
                logger.info(str(plans))
            return plans
        os.makedirs(self.folder, exist_ok=True)
        if self.metadata is not None:
            for record in self.records:
                if record.doi is None:
                    record.reserve_doi(zen, quietly=quietly)
            self._link()
        return CollectionPlan(record.sync(zen, quietly=quietly) for record in self.records)

    def publish(self, zen: Client, quietly: bool = False) -> list[Any]:
        """Publishes the drafts of the records, after your review. Published records stay.

        Raises:
            ValueError: When a record has no draft, or something was not sent yet. Then nothing is
                published.

        Returns:
            List[Draft]: The records published.

        """
        plans = self.plan(zen)
        if plans.changes:
            raise ValueError(f'Some changes were not sent. Run sync() first.\n{plans}')
        if any(plan.record == 'new' for plan in plans):
            raise ValueError('Some records have no draft. Run sync() first.')
        return [
            record.publish(zen, quietly=quietly)
            for record, plan in zip(self.records, plans, strict=True)
            if plan.record != 'published'
        ]

    def new_version(self, zen: Client, version: str | None = None, quietly: bool = False) -> list:
        """Makes a draft of a new version of each record, with the files of the version before.

        Raises:
            ValueError: When a record is not published, or has a draft open. Then nothing is done.

        Returns:
            List[Draft]: The drafts of the new versions.

        """
        plans = self.plan(zen)
        if any(plan.record != 'published' for plan in plans):
            raise ValueError(
                'Only published records with no draft open get a new version.\n'
                + '\n'.join(f'{plan.name}: {plan.record}' for plan in plans)
            )
        os.makedirs(self.folder, exist_ok=True)
        return [record.new_version(zen, version, quietly=quietly) for record in self.records]
