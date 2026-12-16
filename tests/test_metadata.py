import json
import os
import tempfile
import unittest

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
