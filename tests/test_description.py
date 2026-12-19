import json
import os
import re
import tempfile
import unittest

import zen
from tests.fake_service import NATIVE
from tests.test_draft import ServiceTest
from zen import CustomFields, Metadata, Organization, Person, Placeholder

REFERENCE = os.path.join(os.path.dirname(os.path.dirname(__file__)), 'reference')
ORCID = '0000-0002-1825-0097'


def reference_json(name):
    with open(os.path.join(REFERENCE, name)) as file:
        return json.load(file)


def properties(cls):
    return {name for name, value in vars(cls).items() if isinstance(value, property)}


class TestPeople(unittest.TestCase):
    def test_a_person_has_family_and_given_names_orcid_and_affiliation(self):
        self.assertEqual(
            Person('Silva, Ana', orcid=ORCID, affiliation='OpenGeoHub'),
            {
                'person_or_org': {
                    'type': 'personal',
                    'family_name': 'Silva',
                    'given_name': 'Ana',
                    'identifiers': [{'scheme': 'orcid', 'identifier': ORCID}],
                },
                'affiliations': [{'name': 'OpenGeoHub'}],
            },
        )

    def test_a_person_with_one_name_and_a_role(self):
        self.assertEqual(
            Person('Plato', role='editor', affiliation=['A', {'id': '05xg72x27'}]),
            {
                'person_or_org': {'type': 'personal', 'family_name': 'Plato'},
                'affiliations': [{'name': 'A'}, {'id': '05xg72x27'}],
                'role': {'id': 'editor'},
            },
        )

    def test_an_organization_has_a_name_and_a_ror(self):
        self.assertEqual(
            Organization('OpenGeoHub', ror='05xg72x27', role='hostinginstitution'),
            {
                'person_or_org': {
                    'type': 'organizational',
                    'name': 'OpenGeoHub',
                    'identifiers': [{'scheme': 'ror', 'identifier': '05xg72x27'}],
                },
                'role': {'id': 'hostinginstitution'},
            },
        )


class TestMetadata(unittest.TestCase):
    def test_each_field_of_the_schema_is_a_property(self):
        schema = reference_json('rdm-record-v6.0.0.json')
        fields = set(schema['properties']['metadata']['properties'])
        self.assertEqual(properties(Metadata) - {'placeholders'}, fields)

    def test_each_property_has_help(self):
        for name in properties(Metadata):
            with self.subTest(name=name):
                self.assertTrue(getattr(Metadata, name).__doc__)

    def test_it_is_the_dict_that_zenodo_takes(self):
        meta = Metadata(resource_type='dataset', title='Land cover', publication_date='2024-01-01')
        self.assertEqual(
            meta,
            {
                'resource_type': {'id': 'dataset'},
                'title': 'Land cover',
                'publication_date': '2024-01-01',
            },
        )
        self.assertEqual(meta.resource_type, 'dataset')
        self.assertEqual(json.loads(json.dumps(meta)), meta)

    def test_an_unknown_field_is_refused(self):
        with self.assertRaisesRegex(TypeError, 'keywords'):
            Metadata(keywords=['a'])

    def test_creators_are_added_or_set_with_the_same_result(self):
        added = Metadata()
        added.creators.add('Silva, Ana', orcid=ORCID, affiliation='OpenGeoHub')
        added.creators.add(Organization('OpenGeoHub'))
        given = Metadata()
        given.creators = [
            Person('Silva, Ana', orcid=ORCID, affiliation='OpenGeoHub'),
            Organization('OpenGeoHub'),
        ]
        self.assertEqual(added, given)
        self.assertEqual(len(added.creators), 2)
        self.assertEqual(added.creators[1]['person_or_org']['name'], 'OpenGeoHub')
        added.creators.clear()
        self.assertEqual(added['creators'], [])

    def test_a_name_alone_is_a_person(self):
        meta = Metadata(creators=['Silva, Ana'])
        self.assertEqual(meta['creators'], [Person('Silva, Ana')])

    def test_the_list_fields_take_their_entries(self):
        meta = Metadata()
        meta.contributors.add('Silva, Ana', role='datacollector')
        meta.rights.add('cc-by-4.0').add(title='My license', link='https://example.com/l')
        meta.subjects.add('land cover').add(id='euroscivoc:425')
        meta.dates.add('2000/2022', 'collected', description='Images')
        meta.related_identifiers.add('10.5281/zenodo.1', 'isversionof', resource_type='dataset')
        meta.languages.add('eng')
        meta.funding.add('00k4n6c32', award='00k4n6c32::101059548')
        meta.references.add('Silva (2020). A paper.')
        meta.identifiers.add('abc', scheme='other')
        meta.additional_titles.add('Cobertura', 'translated-title', lang='por')
        meta.additional_descriptions.add('How it was made', 'methods')
        meta.sizes.add('2 files')
        meta.formats.add('image/tiff')
        meta.locations.add(place='Cerrado', lat=-15.5, lon=-47.5)
        self.assertEqual(
            dict(meta),
            {
                'contributors': [Person('Silva, Ana', role='datacollector')],
                'rights': [
                    {'id': 'cc-by-4.0'},
                    {'title': {'en': 'My license'}, 'link': 'https://example.com/l'},
                ],
                'subjects': [{'subject': 'land cover'}, {'id': 'euroscivoc:425'}],
                'dates': [
                    {'date': '2000/2022', 'type': {'id': 'collected'}, 'description': 'Images'}
                ],
                'related_identifiers': [
                    {
                        'identifier': '10.5281/zenodo.1',
                        'relation_type': {'id': 'isversionof'},
                        'resource_type': {'id': 'dataset'},
                    }
                ],
                'languages': [{'id': 'eng'}],
                'funding': [
                    {'funder': {'id': '00k4n6c32'}, 'award': {'id': '00k4n6c32::101059548'}}
                ],
                'references': [{'reference': 'Silva (2020). A paper.'}],
                'identifiers': [{'identifier': 'abc', 'scheme': 'other'}],
                'additional_titles': [
                    {
                        'title': 'Cobertura',
                        'type': {'id': 'translated-title'},
                        'lang': {'id': 'por'},
                    }
                ],
                'additional_descriptions': [
                    {'description': 'How it was made', 'type': {'id': 'methods'}}
                ],
                'sizes': ['2 files'],
                'formats': ['image/tiff'],
                'locations': {
                    'features': [
                        {
                            'place': 'Cerrado',
                            'geometry': {'type': 'Point', 'coordinates': [-47.5, -15.5]},
                        }
                    ]
                },
            },
        )

    def test_a_field_reads_what_zenodo_gave(self):
        meta = Metadata({'title': 'T', 'resource_type': {'id': 'image-plot'}, 'sizes': ['1 MB']})
        self.assertEqual(
            (meta.title, meta.resource_type, list(meta.sizes)), ('T', 'image-plot', ['1 MB'])
        )
        self.assertEqual(Metadata().title, None)
        self.assertEqual(list(Metadata().creators), [])

    def test_from_file_reads_the_metadata_and_the_custom_fields(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, 'meta.json')
            with open(path, 'w') as file:
                json.dump(
                    {'metadata': {'title': 'T'}, 'custom_fields': {'code:codeRepository': 'r'}},
                    file,
                )
            meta = Metadata.from_file(path)
            self.assertEqual(
                (meta, meta.custom_fields), ({'title': 'T'}, {'code:codeRepository': 'r'})
            )
            with open(path, 'w') as file:
                json.dump({'title': 'T'}, file)
            self.assertEqual(Metadata.from_file(path), {'title': 'T'})


class TestPlaceholders(unittest.TestCase):
    def template(self):
        meta = Metadata(
            title='Water vapor ({start_min}-{end_max})', creators=Placeholder('authors')
        )
        meta.custom_fields.code_repository = '{repository}'
        return meta

    def test_the_placeholders_are_found_in_text_and_values(self):
        self.assertEqual(
            self.template().placeholders, {'start_min', 'end_max', 'authors', 'repository'}
        )

    def test_render_fills_a_new_metadata_and_keeps_the_template(self):
        template = self.template()
        meta = template.render(
            {
                'start_min': '2000',
                'end_max': '2022',
                'authors': [Person('Silva, Ana')],
                'repository': 'r',
            }
        )
        self.assertIsInstance(meta, Metadata)
        self.assertEqual(meta.title, 'Water vapor (2000-2022)')
        self.assertEqual(meta['creators'], [Person('Silva, Ana')])
        self.assertEqual(meta.custom_fields.code_repository, 'r')
        self.assertEqual(template.placeholders, {'start_min', 'end_max', 'authors', 'repository'})

    def test_render_fails_when_a_value_is_missing(self):
        with self.assertRaisesRegex(ValueError, 'authors, end_max'):
            self.template().render({'start_min': '2000', 'repository': 'r'})

    def test_a_placeholder_list_takes_no_entry(self):
        with self.assertRaisesRegex(ValueError, 'render'):
            self.template().creators.add('Silva, Ana')

    def test_placeholder_is_still_in_the_old_module(self):
        from zen import metadata

        self.assertIs(metadata.Placeholder, Placeholder)


class TestCustomFields(unittest.TestCase):
    def contrib(self, name):
        with open(os.path.join(REFERENCE, 'rdm-contrib', f'{name}.py')) as file:
            return file.read()

    def test_the_fields_are_the_ones_of_the_zenodo_code(self):
        names = set()
        for name in ('codemeta', 'imprint', 'journal', 'meeting', 'thesis'):
            names.update(re.findall(r'name="([a-z]+:[A-Za-z]+)"', self.contrib(name)))
        self.assertEqual(set(CustomFields.fields.values()), names)
        self.assertEqual(set(CustomFields.fields), properties(CustomFields))

    def test_the_keys_of_each_nested_field_are_the_ones_of_the_zenodo_code(self):
        for name in ('imprint', 'journal', 'meeting', 'thesis'):
            with self.subTest(name=name):
                code = self.contrib(name).split('def mapping')[0]
                keys = set(re.findall(r'^\s+"([a-z_]+)": [A-Za-z0-9]+\(', code, re.MULTILINE))
                self.assertEqual(set(CustomFields.keys_of[name]), keys)

    def test_a_nested_field_takes_its_keys(self):
        fields = CustomFields()
        fields.journal = {'title': 'Remote Sensing', 'volume': '12'}
        fields.programming_languages = ['python']
        fields.development_status = 'active'
        self.assertEqual(
            fields,
            {
                'journal:journal': {'title': 'Remote Sensing', 'volume': '12'},
                'code:programmingLanguage': [{'id': 'python'}],
                'code:developmentStatus': {'id': 'active'},
            },
        )
        self.assertEqual(fields.programming_languages, ['python'])
        self.assertEqual(fields.development_status, 'active')
        with self.assertRaisesRegex(ValueError, 'volum'):
            fields.journal = {'volum': '12'}

    def test_metadata_takes_the_custom_fields(self):
        meta = Metadata(title='T', custom_fields={'thesis:thesis': {'university': 'USP'}})
        self.assertEqual(meta.custom_fields.thesis, {'university': 'USP'})
        self.assertNotIn('custom_fields', meta)


class TestDraftMetadata(ServiceTest):
    def test_a_metadata_goes_to_the_draft_and_is_sent(self):
        draft = self.draft()
        meta = Metadata(
            resource_type='dataset',
            title='Land cover',
            publication_date='2024-01-01',
            creators=['Silva, Ana'],
        )
        meta.custom_fields.journal = {'title': 'Remote Sensing'}
        draft.metadata = meta
        draft.update(quietly=True)
        body = self.service.sent('PUT')[-1]['json']
        self.assertEqual(body['metadata'], {**meta, 'publisher': 'Zenodo'})
        self.assertNotIn('publisher', meta)
        self.assertEqual(body['custom_fields'], {'journal:journal': {'title': 'Remote Sensing'}})
        meta.title = 'Changed later'
        self.assertEqual(draft.metadata.title, 'Land cover')

    def test_the_metadata_of_a_draft_is_a_documented_dict(self):
        draft = self.draft()
        draft.metadata.resource_type = 'dataset'
        draft.metadata.publication_date = '2024-01-01'
        draft.metadata['title'] = 'Old way'
        draft.metadata.creators.add('Silva, Ana')
        draft.metadata.custom_fields.code_repository = 'https://example.com/r'
        draft.update(quietly=True)
        self.assertIsInstance(draft.metadata, Metadata)
        self.assertEqual(draft.metadata.title, 'Old way')
        self.assertEqual(draft.metadata['creators'], [Person('Silva, Ana')])
        self.assertEqual(draft.metadata.custom_fields.code_repository, 'https://example.com/r')

    def test_a_metadata_with_placeholders_does_not_go_to_a_draft(self):
        draft = self.draft()
        with self.assertRaisesRegex(ValueError, 'render'):
            draft.metadata = Metadata(title='{name}')


class TestVocabulary(ServiceTest):
    def test_all_the_pages_are_read(self):
        self.service.vocabularies['datetypes'] = [{'id': f't{n}'} for n in range(30)]
        entries = zen.vocabulary('datetypes', base_url=self.service.url)
        self.assertEqual([entry['id'] for entry in entries], [f't{n}' for n in range(30)])
        self.assertEqual(len(self.service.sent('GET', '/datetypes')), 2)

    def test_the_query_goes_to_the_service(self):
        self.service.vocabularies['licenses'] = [{'id': 'cc-by-4.0'}, {'id': 'mit'}]
        self.assertEqual(self.zen.vocabulary('licenses', q='cc'), [{'id': 'cc-by-4.0'}])

    def _licenses(self, count=30):
        self.service.vocabularies['licenses'] = [
            {'id': f'l{n}', 'title': {'en': f'License {n}'}} for n in range(count)
        ]

    def test_the_entries_have_the_title_in_all_the_languages(self):
        self._licenses()
        entries = self.zen.vocabulary('licenses')
        self.assertEqual(len(entries), 30)
        self.assertEqual(entries[0]['title'], {'en': 'License 0'})
        self.assertEqual(entries[-1]['title'], {'en': 'License 29'})
        self.assertNotIn('title_l10n', entries[0])

    def test_each_request_asks_for_json_and_not_for_the_native_type(self):
        self._licenses()
        self.zen.vocabulary('licenses', token='good-token')
        requests = self.service.sent('GET', '/licenses')
        self.assertEqual(len(requests), 2)
        for request in requests:
            accept = request['headers']['Accept']
            self.assertIn('application/json', accept)
            self.assertNotIn(NATIVE, accept)
            self.assertEqual(request['headers']['Authorization'], 'Bearer good-token')

    def test_the_accept_of_the_user_wins(self):
        self._licenses()
        accept = NATIVE
        entries = self.zen.vocabulary('licenses', headers={'Accept': accept})
        self.assertEqual(entries[0]['title_l10n'], 'License 0')
        for request in self.service.sent('GET', '/licenses'):
            self.assertEqual(request['headers']['Accept'], accept)

    def test_the_other_calls_keep_the_native_type(self):
        self._licenses()
        self.zen.vocabulary('licenses')
        self.draft()
        request = self.service.sent('POST', '/records')[-1]
        self.assertTrue(request['headers']['Accept'].startswith(NATIVE))
