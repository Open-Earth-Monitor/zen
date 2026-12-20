"""
The description of a record: its metadata, in the format of InvenioRDM, with each field documented.

`Metadata` is the dict that the service gives and takes. Each field is also a property, whose help
says what the field takes. A list field, such as `creators`, has `add()`, `set()` and `clear()`.
`Person` and `Organization` are the entries of `creators` and `contributors`.

A metadata can be a template: `{name}` in a text, or `Placeholder('name')` for a value of any type.
`render()` gives the metadata with the values, and fails when one is missing.

Examples:
    ::

        from zen import Metadata, Organization, Person

        meta = Metadata(
            resource_type='dataset',
            title='Land cover of the Cerrado',
            publication_date='2021-06-30',
        )
        meta.creators.add('Silva, Ana', orcid='0000-0002-1825-0097', affiliation='OpenGeoHub')
        meta.creators.add(Organization('OpenGeoHub'))
        meta.rights.add('cc-by-4.0')

        # The same creators, the other way
        meta.creators = [Person('Silva, Ana', orcid='0000-0002-1825-0097'),
                         Organization('OpenGeoHub')]

        draft.metadata = meta
        draft.update()

"""

from __future__ import annotations

from copy import deepcopy
from typing import Any, Self

from .utils import Placeholder, find_placeholders, load_json, replace


def _compact(**values: Any) -> dict[str, Any]:
    return {key: value for key, value in values.items() if value is not None}


def _id(value: Any) -> Any:
    """`{'id': value}` for a text; any other value as it is."""
    return {'id': value} if isinstance(value, str) else value


def _id_of(value: Any) -> Any:
    if isinstance(value, dict) and not isinstance(value, Placeholder):
        return value.get('id')
    return value


def _put(data: dict[str, Any], key: str, value: Any) -> None:
    """Sets a key, or removes it when the value is None."""
    if value is None:
        data.pop(key, None)
    else:
        data[key] = value


def _affiliations(value: Any) -> list[Any] | None:
    if value is None:
        return None
    if not isinstance(value, list) or isinstance(value, Placeholder):
        value = [value]
    return [{'name': item} if isinstance(item, str) else item for item in value]


class Person(dict):
    """A person, to put in `creators` or `contributors`.

    Args:
        name (str): The name, as 'Family, Given', or one name only.
        orcid (Optional[str]=None): The ORCID, such as '0000-0002-1825-0097'.
        affiliation (Optional[str|List]=None): A name, an `{'id': ror}` or a list of them.
        role (Optional[str]=None): The role, from the vocabulary 'creatorsroles' or
            'contributorsroles', such as 'datacollector'. A contributor needs one.
        gnd (Optional[str]=None): The GND identifier.

    Examples:

        >>> from zen import Person
        >>> Person('Silva, Ana', orcid='0000-0002-1825-0097', affiliation='OpenGeoHub')

    """

    def __init__(
        self,
        name: str,
        orcid: str | None = None,
        affiliation: Any = None,
        role: str | None = None,
        gnd: str | None = None,
    ) -> None:
        family, _, given = name.partition(',')
        person: dict[str, Any] = {'type': 'personal', 'family_name': family.strip()}
        if given.strip():
            person['given_name'] = given.strip()
        ids = [
            {'scheme': scheme, 'identifier': value}
            for scheme, value in (('orcid', orcid), ('gnd', gnd))
            if value
        ]
        if ids:
            person['identifiers'] = ids
        super().__init__(
            _compact(
                person_or_org=person,
                affiliations=_affiliations(affiliation),
                role=_id(role),
            )
        )


class Organization(dict):
    """An organization, to put in `creators` or `contributors`.

    Args:
        name (str): The name of the organization.
        ror (Optional[str]=None): The ROR identifier, such as '05xg72x27'.
        role (Optional[str]=None): The role, from the vocabulary 'creatorsroles' or
            'contributorsroles', such as 'hostinginstitution'.

    Examples:

        >>> from zen import Organization
        >>> Organization('OpenGeoHub', ror='05xg72x27')

    """

    def __init__(self, name: str, ror: str | None = None, role: str | None = None) -> None:
        org: dict[str, Any] = {'type': 'organizational', 'name': name}
        if ror:
            org['identifiers'] = [{'scheme': 'ror', 'identifier': ror}]
        super().__init__(_compact(person_or_org=org, role=_id(role)))


class _Entries:
    """A list field of the metadata. `add()` takes an entry, or the arguments of `new()`."""

    key = ''

    def __init__(self, metadata: dict[str, Any]) -> None:
        self._metadata = metadata

    def _get(self) -> Any:
        return self._metadata.get(self.key)

    def _put(self, value: Any) -> None:
        self._metadata[self.key] = value

    def new(self, value: Any) -> Any:
        """Returns a new entry."""
        return value

    def _entry(self, value: Any) -> Any:
        return value if isinstance(value, dict) else self.new(value)

    def add(self, *args, **kwargs) -> Self:
        """Adds an entry: one made by `new()` with these arguments, or one given as a dict."""
        current = self._get()
        if isinstance(current, Placeholder):
            raise ValueError(
                f'`{self.key}` is a placeholder. Use `render()` to fill it, or set it again.'
            )
        if len(args) == 1 and not kwargs and isinstance(args[0], dict):
            entry = args[0]
        else:
            entry = self.new(*args, **kwargs)
        if current is None:
            current = []
            self._put(current)
        current.append(entry)
        return self

    def set(self, value: list[Any] | Placeholder) -> Self:
        """Replaces the entries. Each one is a dict, or the first argument of `new()`."""
        if not isinstance(value, Placeholder):
            if not isinstance(value, list):
                raise TypeError(f'`{self.key}` takes a list, but got `{type(value).__name__}`.')
            value = [self._entry(item) for item in value]
        self._put(value)
        return self

    def clear(self) -> Self:
        """Removes all the entries."""
        return self.set([])

    @property
    def data(self) -> list[Any] | Placeholder:
        """The entries, as the service takes them."""
        value = self._get()
        return [] if value is None else value

    def __iter__(self):
        return iter(self.data)

    def __len__(self) -> int:
        return len(self.data)

    def __getitem__(self, index: int) -> Any:
        return self.data[index]

    def __eq__(self, other: Any) -> bool:
        return self.data == (other.data if isinstance(other, _Entries) else other)

    def __repr__(self) -> str:
        return repr(self.data)


class Creators(_Entries):
    """The creators: `Person` and `Organization` entries, in the order of the citation.

    Examples:

        >>> meta.creators.add('Silva, Ana', orcid='0000-0002-1825-0097', affiliation='OpenGeoHub')
        >>> meta.creators.add(Organization('OpenGeoHub'))
        >>> meta.creators = [Person('Silva, Ana'), Organization('OpenGeoHub')]

    """

    key = 'creators'

    def new(
        self,
        name: str,
        orcid: str | None = None,
        affiliation: Any = None,
        role: str | None = None,
        gnd: str | None = None,
    ) -> Person:
        """Returns a `Person`. See its arguments."""
        return Person(name, orcid, affiliation, role, gnd)


class Contributors(_Entries):
    """The contributors, each with a role from the vocabulary 'contributorsroles'.

    Examples:

        >>> meta.contributors.add('Silva, Ana', role='datacollector')
        >>> meta.contributors.add(Organization('OpenGeoHub', role='hostinginstitution'))

    """

    key = 'contributors'

    def new(
        self,
        name: str,
        role: str,
        orcid: str | None = None,
        affiliation: Any = None,
        gnd: str | None = None,
    ) -> Person:
        """Returns a `Person` with a role. See its arguments."""
        return Person(name, orcid, affiliation, role, gnd)


class Rights(_Entries):
    """The licenses. A known one by its id, from the vocabulary 'licenses'; another one by text.

    Examples:

        >>> meta.rights.add('cc-by-4.0')
        >>> meta.rights.add(title='My license', link='https://example.com/license')

    """

    key = 'rights'

    def new(
        self,
        id: str | None = None,
        title: str | None = None,
        description: str | None = None,
        link: str | None = None,
    ) -> dict[str, Any]:
        """Returns a license: its id, or its title, description and link."""
        return _compact(
            id=id,
            title=None if title is None else {'en': title},
            description=None if description is None else {'en': description},
            link=link,
        )


class Subjects(_Entries):
    """The subjects: keywords as text, or terms of a vocabulary by id.

    Examples:

        >>> meta.subjects.add('land cover')
        >>> meta.subjects.add(id='euroscivoc:425')

    """

    key = 'subjects'

    def new(self, subject: str | None = None, id: str | None = None) -> dict[str, str]:
        """Returns a subject: a keyword, or the id of a term."""
        return _compact(subject=subject, id=id)


class Dates(_Entries):
    """Dates or intervals, such as '2000/2022', each with a type from the vocabulary 'datetypes'.

    Examples:

        >>> meta.dates.add('2000-01-01/2022-12-31', 'collected', description='Images')

    """

    key = 'dates'

    def new(self, date: str, type: str, description: str | None = None) -> dict[str, Any]:
        """Returns a date: an EDTF date or interval, its type and a description."""
        return _compact(date=date, type=_id(type), description=description)


class RelatedIdentifiers(_Entries):
    """Other works and how they relate to this one, from the vocabulary 'relationtypes'.

    Examples:

        >>> meta.related_identifiers.add('10.5281/zenodo.1', 'iscontinuedby', 'dataset')

    """

    key = 'related_identifiers'

    def new(
        self,
        identifier: str,
        relation: str,
        resource_type: str | None = None,
        scheme: str | None = None,
    ) -> dict[str, Any]:
        """Returns a related work: its identifier, the relation, its type and the scheme, such as
        'doi'. The service finds the scheme when it is not given."""
        return _compact(
            identifier=identifier,
            scheme=scheme,
            relation_type=_id(relation),
            resource_type=_id(resource_type),
        )


class Languages(_Entries):
    """The languages, by ISO 639-3 code, such as 'eng' or 'por'.

    Examples:

        >>> meta.languages.add('eng')

    """

    key = 'languages'

    def new(self, id: str) -> dict[str, str]:
        """Returns a language."""
        return {'id': id}


class Funding(_Entries):
    """The funders and awards, by id, from the vocabularies 'funders' and 'awards' of the service.

    Examples:

        >>> meta.funding.add('00k4n6c32', award='00k4n6c32::101059548')

    """

    key = 'funding'

    def new(self, funder: str | dict, award: str | dict | None = None) -> dict[str, Any]:
        """Returns a funding: the funder, and the award if there is one."""
        return _compact(funder=_id(funder), award=_id(award))


class References(_Entries):
    """The works cited, as text.

    Examples:

        >>> meta.references.add('Silva, A. (2020). A paper. Journal, 1, 1-10.')

    """

    key = 'references'

    def new(
        self, reference: str, identifier: str | None = None, scheme: str | None = None
    ) -> dict[str, str]:
        """Returns a reference, with its identifier if there is one."""
        return _compact(reference=reference, identifier=identifier, scheme=scheme)


class Identifiers(_Entries):
    """Other identifiers of this record.

    Examples:

        >>> meta.identifiers.add('https://example.com/data', 'url')

    """

    key = 'identifiers'

    def new(self, identifier: str, scheme: str) -> dict[str, str]:
        """Returns an identifier and its scheme."""
        return {'identifier': identifier, 'scheme': scheme}


class AdditionalTitles(_Entries):
    """Other titles, each with a type from the vocabulary 'titletypes'.

    Examples:

        >>> meta.additional_titles.add('Cobertura do Cerrado', 'translated-title', lang='por')

    """

    key = 'additional_titles'

    def new(self, title: str, type: str, lang: str | None = None) -> dict[str, Any]:
        """Returns a title, its type and its language."""
        return _compact(title=title, type=_id(type), lang=_id(lang))


class AdditionalDescriptions(_Entries):
    """Other descriptions, each with a type from the vocabulary 'descriptiontypes'.

    Examples:

        >>> meta.additional_descriptions.add('How the maps were made.', 'methods')

    """

    key = 'additional_descriptions'

    def new(self, description: str, type: str, lang: str | None = None) -> dict[str, Any]:
        """Returns a description, its type and its language."""
        return _compact(description=description, type=_id(type), lang=_id(lang))


class Sizes(_Entries):
    """The sizes, as text, such as '2221 files' or '452 GB'.

    Examples:

        >>> meta.sizes.add('2221 files')

    """

    key = 'sizes'


class Formats(_Entries):
    """The formats, as media types, such as 'image/tiff'.

    Examples:

        >>> meta.formats.add('image/tiff')

    """

    key = 'formats'


class Locations(_Entries):
    """The places of the data: a name, a point, or both.

    Examples:

        >>> meta.locations.add(place='Cerrado', lat=-15.5, lon=-47.5)

    """

    key = 'locations'

    def _get(self) -> Any:
        locations = self._metadata.get(self.key)
        if locations is None or isinstance(locations, Placeholder):
            return locations
        return locations.get('features')

    def _put(self, value: Any) -> None:
        if isinstance(value, Placeholder):
            self._metadata[self.key] = value
        else:
            self._metadata[self.key] = {'features': value}

    def set(self, value: Any) -> Self:
        """Replaces the places. Takes a list of them, or `{'features': [...]}`."""
        if isinstance(value, dict) and 'features' in value:
            value = value['features']
        return super().set(value)

    def new(
        self,
        place: str | None = None,
        lat: float | None = None,
        lon: float | None = None,
        description: str | None = None,
    ) -> dict[str, Any]:
        """Returns a place: its name, its point and a description."""
        point = None
        if lat is not None and lon is not None:
            point = {'type': 'Point', 'coordinates': [lon, lat]}
        return _compact(place=place, geometry=point, description=description)


def _text(key: str, doc: str) -> property:
    def get(self: dict[str, Any]) -> Any:
        return self.get(key)

    def put(self: dict[str, Any], value: Any) -> None:
        _put(self, key, value)

    return property(get, put, doc=doc)


def _entries(cls: type[_Entries], doc: str) -> property:
    def get(self: dict[str, Any]) -> _Entries:
        return cls(self)

    def put(self: dict[str, Any], value: Any) -> None:
        cls(self).set(value)

    return property(get, put, doc=f'{doc} See `help({cls.__name__})`.')


# The property of each field, and the field in the service
_CUSTOM_FIELDS = {
    'code_repository': 'code:codeRepository',
    'programming_languages': 'code:programmingLanguage',
    'development_status': 'code:developmentStatus',
    'imprint': 'imprint:imprint',
    'journal': 'journal:journal',
    'meeting': 'meeting:meeting',
    'thesis': 'thesis:thesis',
}
# The keys of each field that is a dict
_KEYS_OF = {
    'imprint': ('title', 'isbn', 'place', 'pages', 'edition'),
    'journal': ('title', 'issn', 'volume', 'issue', 'pages'),
    'meeting': (
        'title',
        'acronym',
        'dates',
        'place',
        'url',
        'session',
        'session_part',
        'identifiers',
    ),
    'thesis': ('university', 'department', 'type', 'date_submitted', 'date_defended'),
}


def _nested(name: str, doc: str) -> property:
    key, keys = _CUSTOM_FIELDS[name], _KEYS_OF[name]

    def get(self: dict[str, Any]) -> dict[str, Any] | None:
        return self.get(key)

    def put(self: dict[str, Any], value: dict[str, Any] | None) -> None:
        if value is None:
            self.pop(key, None)
            return
        if not isinstance(value, Placeholder):
            unknown = sorted(set(value) - set(keys))
            if unknown:
                raise ValueError(
                    f"Unknown keys of `{name}`: {', '.join(unknown)}. "
                    + f"It takes: {', '.join(keys)}."
                )
        self[key] = value

    return property(get, put, doc=f"{doc} A dict with `{'`, `'.join(keys)}`.")


class CustomFields(dict):
    """The fields that only some services have, such as Zenodo: journal, meeting, book, thesis and
    software. They go in the `custom_fields` of the record, next to its metadata.

    Other fields, such as the Darwin Core ones ('dwc:...'), are set as keys of this dict.

    Examples:

        >>> meta.custom_fields.journal = {'title': 'Remote Sensing', 'volume': '12'}
        >>> meta.custom_fields.programming_languages = ['python']

    """

    fields = _CUSTOM_FIELDS
    keys_of = _KEYS_OF

    def __init__(self, data: dict[str, Any] | None = None) -> None:
        super().__init__(data or {})

    imprint = _nested('imprint', 'The book, for a chapter or a part of a book.')
    journal = _nested('journal', 'The journal, for an article.')
    meeting = _nested('meeting', 'The conference, for a talk, a poster or a paper.')
    thesis = _nested('thesis', 'The university, for a thesis. Dates are EDTF.')

    @property
    def code_repository(self) -> str | None:
        """The address of the repository of the software (``code:codeRepository``)."""
        return self.get('code:codeRepository')

    @code_repository.setter
    def code_repository(self, value: str | None) -> None:
        _put(self, 'code:codeRepository', value)

    @property
    def programming_languages(self) -> list[str] | None:
        """The languages of the software, by id, such as 'python' (``code:programmingLanguage``)."""
        value = self.get('code:programmingLanguage')
        return (
            value
            if isinstance(value, Placeholder) or value is None
            else [_id_of(item) for item in value]
        )

    @programming_languages.setter
    def programming_languages(self, value: list[str] | None) -> None:
        if isinstance(value, list):
            value = [_id(item) for item in value]
        _put(self, 'code:programmingLanguage', value)

    @property
    def development_status(self) -> str | None:
        """The status of the software, by id, such as 'active' (``code:developmentStatus``)."""
        return _id_of(self.get('code:developmentStatus'))

    @development_status.setter
    def development_status(self, value: str | None) -> None:
        _put(self, 'code:developmentStatus', _id(value))


class Metadata(dict):
    """The metadata of a record, in the format of InvenioRDM.

    It is the dict that the service takes. Each field is also a property: `help(Metadata.title)`
    says what it takes. The fields that only some services have are in `custom_fields`.

    Args:
        data (Optional[Dict[str,Any]]=None): The metadata, as the service gives it. A `Metadata`
            gives its custom fields too, as a copy.
        custom_fields (Optional[Dict[str,Any]]=None): The custom fields, as the service gives them.
            They win over the ones of `data`.
        **fields: Values of the properties, such as `title='My dataset'`.

    Examples:

        >>> from zen import Metadata
        >>> meta = Metadata(resource_type='dataset', title='Land cover of the Cerrado')
        >>> meta.creators.add('Silva, Ana', orcid='0000-0002-1825-0097')
        >>> meta['title']
        'Land cover of the Cerrado'

    """

    @classmethod
    def from_file(cls, file: str) -> Metadata:
        """Reads a metadata from a JSON file: the metadata alone, or a dict with the keys
        'metadata' and 'custom_fields'."""
        data = load_json(file)
        if not isinstance(data, dict):
            raise TypeError(f'The file {file} must hold a dict, but holds a `{type(data)}`.')
        if 'metadata' in data:
            return cls(data['metadata'], data.get('custom_fields'))
        return cls(data)

    # The data of the record that this metadata is of: its custom fields are the same object
    _holder: dict[str, Any] | None = None

    def __init__(
        self,
        data: dict[str, Any] | None = None,
        custom_fields: dict[str, Any] | None = None,
        **fields: Any,
    ) -> None:
        super().__init__(data or {})
        if custom_fields is None and isinstance(data, Metadata):
            custom_fields = data.custom_fields
        self.custom_fields = custom_fields
        for name, value in fields.items():
            if name not in _FIELDS:
                raise TypeError(f'Unknown field `{name}`. The fields are: {", ".join(_FIELDS)}.')
            setattr(self, name, value)

    def __setattr__(self, name: str, value: Any) -> None:
        # A dict of custom fields is copied, so it is not shared with the caller
        if name == 'custom_fields':
            value = CustomFields(deepcopy(value))
            if self._holder is not None and self._holder.get('metadata') is self:
                self._holder['custom_fields'] = value
        super().__setattr__(name, value)

    def __getstate__(self) -> dict[str, Any]:
        # A copy is not the metadata of the record
        return {name: value for name, value in self.__dict__.items() if name != '_holder'}

    @property
    def placeholders(self) -> set[str]:
        """The names of the placeholders, in the metadata and in the custom fields."""
        return find_placeholders(dict(self)) | find_placeholders(dict(self.custom_fields))

    def render(self, values: dict[str, Any] | None = None) -> Metadata:
        """Returns a new metadata, with the placeholders filled. This one does not change.

        Args:
            values (Optional[Dict[str,Any]]=None): The value of each placeholder.

        Raises:
            ValueError: When a placeholder has no value.

        """
        values = values or {}
        missing = self.placeholders - set(values)
        if missing:
            raise ValueError(f"No value for the placeholders: {', '.join(sorted(missing))}.")
        rendered = Metadata(
            replace(deepcopy(dict(self)), values),
            replace(deepcopy(dict(self.custom_fields)), values),
        )
        # A value given to a placeholder takes the form of its field, as when it is set
        for name in _FIELDS:
            if name in rendered:
                setattr(rendered, name, rendered[name])
        return rendered

    @property
    def resource_type(self) -> str | None:
        """The type of the work, by id, from the vocabulary 'resourcetypes', such as 'dataset',
        'publication-article', 'image-figure' or 'software'. Required."""
        return _id_of(self.get('resource_type'))

    @resource_type.setter
    def resource_type(self, value: str | dict | None) -> None:
        _put(self, 'resource_type', _id(value))

    title = _text('title', 'The title. Required.')
    description = _text('description', 'The description. It can have HTML.')
    publisher = _text(
        'publisher',
        "Who publishes the work. A DOI is not registered without it. A draft created by `Zenodo` "
        + "starts with 'Zenodo'.",
    )
    publication_date = _text(
        'publication_date', "The date of publication, as EDTF, such as '2024-01-31'. Required."
    )
    version = _text('version', "The version of the work, such as 'v1.0' or '2024'.")
    copyright = _text('copyright', "The copyright, such as '2024 OpenGeoHub'.")
    creators = _entries(Creators, 'The creators, in the order of the citation. Required.')
    contributors = _entries(Contributors, 'The contributors, each with a role.')
    rights = _entries(Rights, 'The licenses.')
    subjects = _entries(Subjects, 'The keywords and subjects.')
    dates = _entries(Dates, 'Dates and intervals, each with a type.')
    related_identifiers = _entries(RelatedIdentifiers, 'Other works and how they relate to this.')
    languages = _entries(Languages, 'The languages.')
    funding = _entries(Funding, 'The funders and awards.')
    references = _entries(References, 'The works cited.')
    identifiers = _entries(Identifiers, 'Other identifiers of this record.')
    additional_titles = _entries(AdditionalTitles, 'Other titles.')
    additional_descriptions = _entries(AdditionalDescriptions, 'Other descriptions.')
    sizes = _entries(Sizes, 'The sizes, as text.')
    formats = _entries(Formats, 'The formats.')
    locations = _entries(Locations, 'The places.')


_FIELDS = [name for name, value in vars(Metadata).items() if isinstance(value, property)]
_FIELDS.remove('placeholders')
