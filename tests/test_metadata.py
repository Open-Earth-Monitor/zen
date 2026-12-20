import contextlib
import json
import os
import re
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path

from zen import metadata as module
from zen.metadata import Dataset, Metadata, Placeholder, Publication

PERSON = {'name': 'Last, First'}
VALUES = {
    'upload_type': 'publication',
    'publication_type': 'article',
    'image_type': 'plot',
    'prereserve_doi': True,
    'access_right': 'closed',
    'creators': [PERSON],
    'keywords': ['one', 'two'],
    'references': ['A reference'],
    'related_identifiers': [
        {'identifier': '10.1/a', 'relation': 'cites', 'resource_type': 'dataset'}
    ],
    'contributors': [{**PERSON, 'type': 'Editor'}],
    'communities': [{'identifier': 'zenodo'}],
    'grants': [{'id': '123'}],
    'subjects': [{'term': 'land', 'identifier': 'http://example.com/land'}],
    'locations': [{'place': 'Cerrado', 'lat': -15.5, 'lon': -47.5}],
    'dates': [{'type': 'Collected', 'start': '2000-01-01', 'end': '2022-12-31'}],
    'thesis_supervisors': [PERSON],
}
TYPES = {
    'Dataset': 'dataset',
    'Publication': 'publication',
    'Image': 'image',
    'Poster': 'poster',
    'Presentation': 'presentation',
    'Video': 'video',
    'Software': 'software',
    'Lesson': 'lesson',
    'PhysicalObject': 'physicalobject',
    'Other': 'other',
}


def properties():
    found = vars(Metadata).items()
    return [name for name, value in found if isinstance(value, property) and value.fset]


def new(**fields):
    return Metadata({'metadata': fields})


def make(name, **fields):
    first = {'Publication': ['article'], 'Image': ['plot']}.get(name, [])
    return getattr(module, name)(*first, **fields)


class TestProperties(unittest.TestCase):
    def test_each_property_reads_what_was_set_and_changes_only_its_field(self):
        for name in properties():
            with self.subTest(name=name):
                value = VALUES.get(name, 'some text')
                metadata = new()
                setattr(metadata, name, value)
                self.assertEqual(metadata.data, {name: value})
                read = getattr(metadata, name)
                self.assertEqual(getattr(read, 'data', read), value)

    def test_each_property_takes_a_placeholder(self):
        for name in set(properties()) - {'upload_type', 'publication_type', 'image_type'}:
            with self.subTest(name=name):
                metadata = new()
                setattr(metadata, name, Placeholder('field'))
                self.assertEqual(metadata.placeholders, {'field'})
                self.assertEqual(metadata.render({'field': 'x'}), {name: 'x'})

    def test_wrong_types_and_values(self):
        for name in properties():
            with self.subTest(name=name), self.assertRaises((TypeError, ValueError)):
                setattr(new(), name, 123)
        for name in ('upload_type', 'publication_type', 'image_type', 'access_right'):
            with self.subTest(name=name), self.assertRaises(ValueError):
                setattr(new(), name, 'wrong')


class TestLists(unittest.TestCase):
    def test_add_and_clear(self):
        for name, value in VALUES.items():
            if not isinstance(value, list):
                continue
            with self.subTest(name=name):
                metadata = new()
                for item in value:
                    if isinstance(item, dict):
                        getattr(metadata, name).add(**item)
                    else:
                        getattr(metadata, name).add(item)
                self.assertEqual(metadata.data[name], value)
                getattr(metadata, name).clear()
                self.assertEqual(metadata.data[name], [])

    def test_unknown_types(self):
        with self.assertRaises(ValueError):
            new().dates.add('Wrong')
        with self.assertRaises(ValueError):
            new().dates.add('Valid', start='2000')
        with self.assertRaises(ValueError):
            new().contributors.add('Wrong', 'Last, First')
        with self.assertRaises(ValueError):
            new().related_identifiers.add('10.1/a', 'wrong', 'dataset')

    def test_each_contributor_type_is_one_name(self):
        for name in module.Contributors.contributor_types:
            self.assertTrue(name.isalpha(), name)

    def test_a_placeholder_takes_no_items(self):
        metadata = new()
        metadata.creators = Placeholder('people')
        with self.assertRaises(ValueError):
            metadata.creators.add('Last, First')


class TestAccessRight(unittest.TestCase):
    def test_set(self):
        metadata = new()
        metadata.access_right.set_embargoed('cc-by', '2030-01-01')
        self.assertEqual(metadata.embargo_date, '2030-01-01')
        metadata = new()
        metadata.access_right.set_restricted('Ask first.')
        self.assertEqual(metadata.access_conditions, 'Ask first.')
        metadata.access_right.set_closed()
        self.assertEqual(metadata.access_right.data, 'closed')

    def test_the_default(self):
        self.assertEqual(new().access_right.data, 'open')
        dataset = Dataset()
        self.assertEqual(dataset.access_right.data, 'open')
        self.assertEqual(dataset.license, 'cc-zero')

    def test_reading_the_access_right_keeps_the_license(self):
        metadata = new(license='cc-by-nc-4.0')
        self.assertEqual(metadata.access_right.data, 'open')
        self.assertEqual(metadata.license, 'cc-by-nc-4.0')
        dataset = Dataset(license='cc-by-nc-4.0')
        self.assertEqual(dataset.access_right.data, 'open')
        self.assertEqual(dataset.license, 'cc-by-nc-4.0')

    def test_reading_an_access_right_that_was_set_changes_nothing(self):
        for value in ('open', 'embargoed', 'restricted', 'closed'):
            with self.subTest(value=value):
                metadata = new(access_right=value)
                before = deepcopy(metadata.data)
                self.assertEqual(metadata.access_right.data, value)
                self.assertEqual(metadata.data, before)

    def test_reading_a_field_changes_no_other_field(self):
        given = {
            'license': 'cc-by-nc-4.0',
            'title': 'A title',
            'description': 'Text',
            'notes': 'A note',
            'keywords': ['one'],
            'embargo_date': '2030-01-01',
        }
        for name in properties():
            with self.subTest(name=name):
                metadata = new(**{key: value for key, value in given.items() if key != name})
                before = deepcopy(metadata.data)
                with contextlib.suppress(KeyError):  # A field that was never set has no value
                    getattr(getattr(metadata, name), 'data', None)
                for key, value in before.items():
                    self.assertEqual(metadata.data[key], value, key)

    def test_setting_the_access_right_changes_no_other_field(self):
        metadata = new(license='cc-by-nc-4.0', title='A title')
        metadata.access_right = 'closed'
        expected = {'license': 'cc-by-nc-4.0', 'title': 'A title', 'access_right': 'closed'}
        self.assertEqual(metadata.data, expected)

    def test_the_default_license_of_each_type_when_none_was_given(self):
        for name in TYPES:
            with self.subTest(name=name):
                metadata = make(name)
                self.assertEqual(metadata.access_right.data, 'open')
                self.assertEqual(metadata.license, 'cc-zero' if name == 'Dataset' else 'cc-by')


class TestTypes(unittest.TestCase):
    def make(self, name, **fields):
        first = {'Publication': ['article'], 'Image': ['plot']}.get(name, [])
        return getattr(module, name)(*first, **fields)

    def test_the_upload_type(self):
        for name, upload_type in TYPES.items():
            with self.subTest(name=name):
                metadata = self.make(
                    name,
                    title='A title',
                    description='Text',
                    creators=[PERSON],
                    access_right='open',
                    license='cc-by',
                    publication_date='2024-01-01',
                    version='1.0',
                )
                self.assertEqual(metadata.upload_type, upload_type)
                self.assertEqual(metadata.title, 'A title')
                self.assertEqual(metadata.version, '1.0')
                self.assertTrue(metadata.prereserve_doi)

    def test_from_file(self):
        with tempfile.TemporaryDirectory() as dirname:
            path = os.path.join(dirname, 'metadata.json')
            for name in TYPES:
                expected = self.make(name, title='A title', prereserve_doi=False).data
                for content in (expected, {'metadata': expected}):
                    with self.subTest(name=name, wrapped='metadata' in content):
                        with open(path, 'w') as file:
                            json.dump(content, file)
                        read = getattr(module, name).from_file(path)
                        self.assertEqual(read.data, expected)
                        self.assertEqual(Metadata.from_file(path).data, expected)

    def test_invalid_data(self):
        for fields in (
            {'upload_type': 'wrong'},
            {'embargo_date': '2024'},
            {'publication_date': '01/01/2024'},
        ):
            with self.assertRaises(ValueError):
                new(**fields)
        with self.assertRaises(ValueError):
            Publication('wrong')
        with self.assertRaises(ValueError):
            Metadata({'title': 'A title'})
        self.assertEqual(Metadata().data, {})

    def test_a_placeholder_in_the_embargo_date(self):
        for name in TYPES:
            with self.subTest(name=name):
                metadata = make(
                    name,
                    access_right='embargoed',
                    license='cc-by',
                    embargo_date=Placeholder('until'),
                )
                self.assertEqual(metadata.placeholders, {'until'})
                self.assertEqual(
                    metadata.render({'until': '2030-01-01'})['embargo_date'], '2030-01-01'
                )
        metadata = new(embargo_date=Placeholder('until'))
        self.assertEqual(metadata.render({'until': '2030-01-01'}), {'embargo_date': '2030-01-01'})

    def test_a_placeholder_in_the_publication_date(self):
        metadata = new(publication_date=Placeholder('day'))
        self.assertEqual(metadata.placeholders, {'day'})
        self.assertEqual(metadata.render({'day': '2030'}), {'publication_date': '2030'})

    def test_a_placeholder_in_the_embargo_date_of_a_file(self):
        with tempfile.TemporaryDirectory() as dirname:
            path = os.path.join(dirname, 'metadata.json')
            with open(path, 'w') as file:
                json.dump({'access_right': 'embargoed', 'embargo_date': Placeholder('until')}, file)
            for read in (Metadata.from_file, Dataset.from_file):
                with self.subTest(read=read.__qualname__):
                    metadata = read(path)
                    self.assertEqual(metadata.placeholders, {'until'})
                    self.assertEqual(
                        metadata.render({'until': '2030-01-01'})['embargo_date'], '2030-01-01'
                    )

    def test_an_embargo_date_is_still_a_date_when_it_is_not_a_placeholder(self):
        for value in ('2024', '2024-05', '01/01/2030', 'soon'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                new(embargo_date=value)

    def test_a_publication_date_of_a_year_or_of_a_year_and_a_month(self):
        for value in ('2024', '2024-05', '2024-05-17'):
            for name in TYPES:
                with self.subTest(value=value, name=name):
                    metadata = make(name, publication_date=value)
                    self.assertEqual(metadata.data['publication_date'], value)
            self.assertEqual(new(publication_date=value).data, {'publication_date': value})

    def test_a_publication_date_of_an_interval(self):
        for value in ('2020/2021', '2020-01/2021', '2020-01-05/2020-02-05'):
            with self.subTest(value=value):
                self.assertEqual(new(publication_date=value).render({})['publication_date'], value)
        for value in ('2020/', '/2020', '2020/2021/2022', '2020/soon'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                new(publication_date=value)

    def test_the_publication_types_of_the_vocabulary(self):
        path = Path(__file__).parents[1] / 'reference/vocabularies/resourcetypes.json'
        ids = set(re.findall(r'"publication-(\w+)"', path.read_text(encoding='utf-8')))
        self.assertEqual(ids - set(Publication.publication_types), set())

    def test_a_publication_date_that_is_not_a_date_is_still_refused(self):
        for value in ('01/01/2024', 'May 2024', 'soon'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                new(publication_date=value)

    def test_a_related_identifier_with_no_resource_type(self):
        metadata = new()
        metadata.related_identifiers.add('10.1/a', 'cites')
        self.assertEqual(
            metadata.data['related_identifiers'], [{'identifier': '10.1/a', 'relation': 'cites'}]
        )
        metadata.related_identifiers = [{'identifier': '10.1/b', 'relation': 'isSupplementTo'}]
        self.assertEqual(
            metadata.data['related_identifiers'],
            [{'identifier': '10.1/b', 'relation': 'isSupplementTo'}],
        )
        self.assertEqual(
            module.RelatedIdent.new('10.1/c', 'cites'),
            {'identifier': '10.1/c', 'relation': 'cites'},
        )

    def test_a_related_identifier_with_a_resource_type_keeps_it(self):
        metadata = new()
        metadata.related_identifiers.add('10.1/a', 'cites', 'dataset')
        metadata.related_identifiers.add('10.1/b', 'cites', resource_type='image-plot')
        self.assertEqual(
            metadata.data['related_identifiers'],
            [
                {'identifier': '10.1/a', 'relation': 'cites', 'resource_type': 'dataset'},
                {'identifier': '10.1/b', 'relation': 'cites', 'resource_type': 'image-plot'},
            ],
        )

    def test_a_related_identifier_with_no_resource_type_still_needs_a_known_relation(self):
        with self.assertRaises(ValueError):
            new().related_identifiers.add('10.1/a', 'wrong')

    def test_the_upload_types_that_the_service_takes(self):
        for value in (*Metadata.upload_types, 'event', 'model', 'workflow'):
            with self.subTest(value=value):
                metadata = new()
                metadata.upload_type = value
                self.assertEqual(metadata.upload_type, value)
                self.assertEqual(new(upload_type=value).upload_type, value)

    def test_an_upload_type_that_the_service_does_not_take_is_refused(self):
        for value in ('wrong', 'Dataset', 'dataset-'):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    new(upload_type=value)
                with self.assertRaises(ValueError):
                    new().upload_type = value

    def test_render(self):
        metadata = new(title='Year {year}', creators=Placeholder('people'))
        self.assertEqual(metadata.placeholders, {'year', 'people'})
        with self.assertRaises(ValueError):
            metadata.render({'year': 2000})
        self.assertEqual(
            metadata.render({'year': 2000, 'people': [PERSON]}),
            {'title': 'Year 2000', 'creators': [PERSON]},
        )
        self.assertEqual(metadata.title, 'Year {year}')


if __name__ == '__main__':
    unittest.main()
