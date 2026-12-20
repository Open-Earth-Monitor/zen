import hashlib
import json
import os
import re
import tempfile
import unittest
from collections import deque
from fractions import Fraction
from unittest.mock import patch

import requests

from tests.test_draft import ServiceTest
from zen import FileSet, Metadata, SourceFile

TEMPLATE = 'wv_{stat}_{start}_{end}.tif'


def monthly():
    files = FileSet.from_template(TEMPLATE, root='wv')
    files.expand(stat=['m', 'sd'])
    files.expand(
        start=['20000101', '20000201', '20030101'], end=['20000131', '20000229', '20030131']
    )
    return files


class TestTemplate(unittest.TestCase):
    def test_one_call_goes_value_by_value_and_calls_in_sequence_combine(self):
        files = monthly()
        self.assertEqual(len(files), 6)
        self.assertEqual(
            files.names[:3],
            [
                'wv_m_20000101_20000131.tif',
                'wv_m_20000201_20000229.tif',
                'wv_m_20030101_20030131.tif',
            ],
        )
        self.assertEqual(files[0].source, os.path.join('wv', 'wv_m_20000101_20000131.tif'))
        self.assertEqual(files[0].properties, {'stat': 'm', 'start': '20000101', 'end': '20000131'})
        self.assertEqual(files.placeholders, set())

    def test_a_url_root_gives_urls(self):
        files = FileSet.from_template('f_{n}.tif', root='https://example.com/data/').expand(
            n=[1, 2]
        )
        self.assertEqual(files['f_2.tif'].source, 'https://example.com/data/f_2.tif')
        self.assertTrue(files['f_2.tif'].is_remote)

    def test_expand_refuses_an_unknown_name_and_lists_of_other_lengths(self):
        files = FileSet.from_template(TEMPLATE)
        with self.assertRaisesRegex(ValueError, 'year'):
            files.expand(year=[2000])
        with self.assertRaisesRegex(ValueError, 'same length'):
            files.expand(start=['1', '2'], end=['1'])

    def test_files_with_placeholders_left_cannot_be_used(self):
        files = FileSet.from_template(TEMPLATE).expand(stat=['m'])
        with self.assertRaisesRegex(ValueError, 'end, start'):
            files.filter(stat='m')

    def test_a_list_of_paths_with_a_template_gives_the_properties(self):
        files = FileSet(['a/wv_m_1_2.tif', 'b/wv_sd_3_4.tif'], template=TEMPLATE)
        self.assertEqual(
            files['wv_sd_3_4.tif'].properties, {'stat': 'sd', 'start': '3', 'end': '4'}
        )
        self.assertEqual(files['wv_sd_3_4.tif'].source, 'b/wv_sd_3_4.tif')

    def test_the_name_of_a_url_comes_from_its_path(self):
        files = FileSet(
            [
                'https://zenodo.org/api/records/1/files/wv%20m.tif/content',
                'https://example.com/data/b.tif?download=1',
            ]
        )
        self.assertEqual(files.names, ['wv m.tif', 'b.tif'])

    def test_two_files_with_one_name_are_refused(self):
        with self.assertRaisesRegex(ValueError, 'f.tif'):
            FileSet(['a/f.tif', 'b/f.tif'])


class TestSelection(unittest.TestCase):
    def test_filter_by_value_list_range_and_function(self):
        files = monthly()
        self.assertEqual(len(files.filter(stat='m')), 3)
        self.assertEqual(len(files.filter(stat=['m', 'sd'], start=('20000101', '20021231'))), 4)
        self.assertEqual(len(files.filter(start=lambda value: value.startswith('2003'))), 2)
        self.assertEqual(len(files.filter(lambda file: file.name.endswith('0131.tif'))), 4)
        self.assertEqual(len(files), 6)

    def test_filter_compares_numbers_and_names_alike(self):
        files = FileSet.from_template('lc_{year}.tif').expand(year=list(range(2000, 2010)))
        self.assertEqual(len(files.filter(year=range(2000, 2003))), 3)
        self.assertEqual(len(files.filter(year='2005')), 1)

    def numbers(self):
        return FileSet.from_template('lc_{n}.tif').expand(n=range(1, 13))

    def texts(self):
        return FileSet([f'lc_{n}.tif' for n in range(1, 13)], template='lc_{n}.tif')

    def found(self, files, **condition):
        return [int(file.properties['n']) for file in files.filter(**condition)]

    def test_a_number_property_takes_a_range_of_numbers_and_texts(self):
        for ends in (('2', '10'), (2, '10'), ('2', 10), (2, 10)):
            with self.subTest(ends=ends):
                self.assertEqual(self.found(self.numbers(), n=ends), list(range(2, 11)))

    def test_a_text_property_takes_a_range_of_numbers_and_texts(self):
        for ends in ((2, 10), (2, '10'), ('2', 10)):
            with self.subTest(ends=ends):
                self.assertEqual(self.found(self.texts(), n=ends), list(range(2, 11)))
        self.assertEqual(self.found(self.texts(), n=(1, 2)), [1, 2])

    def test_a_range_of_decimals_negatives_and_zeros_on_the_left(self):
        decimals = FileSet(['f_1.0.tif', 'f_1.5.tif', 'f_2.0.tif'], template='f_{n}.tif')
        for ends in ((1.5, 2), ('1.5', 2), (1.5, '2')):
            with self.subTest(ends=ends):
                self.assertEqual(
                    [file.properties['n'] for file in decimals.filter(n=ends)], ['1.5', '2.0']
                )
        negatives = FileSet(['f_-3.tif', 'f_-1.tif', 'f_1.tif'], template='f_{n}.tif')
        self.assertEqual(
            [file.properties['n'] for file in negatives.filter(n=('-2', 2))], ['-1', '1']
        )
        zeros = FileSet(['f_05.tif', 'f_11.tif'], template='f_{n}.tif')
        self.assertEqual([file.properties['n'] for file in zeros.filter(n=(1, 10))], ['05'])

    def test_a_range_takes_other_types_of_numbers(self):
        ends = (Fraction(2), Fraction(10))
        self.assertEqual(self.found(self.texts(), n=ends), list(range(2, 11)))
        files = FileSet.from_template('lc_{n}.tif').expand(n=[Fraction(1), Fraction(5)])
        self.assertEqual(self.found(files, n=('2', '10')), [5])

    def test_a_range_of_texts_on_texts_compares_as_texts(self):
        files = monthly()
        self.assertEqual(len(files.filter(start=('20000101', '20021231'))), 4)
        self.assertEqual(self.found(self.texts(), n=('2', '10')), [])

    def test_a_text_that_is_not_a_plain_number_is_compared_as_a_text(self):
        files = FileSet(['f_2000-01-31.tif', 'f_m.tif'], template='f_{d}.tif')
        self.assertEqual([file.name for file in files.filter(d=(2000, 2001))], ['f_2000-01-31.tif'])
        self.assertEqual(files.filter(d=(1, 2)).names, [])
        for text in ('nan', 'inf', '1e5', '1_000'):
            with self.subTest(text=text):
                one = FileSet([f'f_{text}.tif'], template='f_{d}.tif')
                self.assertEqual(one.filter(d=(0, 1)).names, [])
        for text, last in (('1e5', 200000), ('1_000', 2000)):
            with self.subTest(text=text, last=last):
                one = FileSet([f'f_{text}.tif'], template='f_{d}.tif')
                self.assertEqual(one.filter(d=(2, last)).names, [])

    def test_a_number_with_a_text_that_is_not_a_number_is_an_error(self):
        for ends in ((2, 'm'), ('a', 'b')):
            with self.subTest(ends=ends):
                with self.assertRaisesRegex(ValueError, re.escape(repr(ends))):
                    self.numbers().filter(n=ends)

    def test_summary_gives_the_values_for_a_template(self):
        files = monthly().filter(stat='m')
        summary = files.summary()
        self.assertEqual((summary['start_min'], summary['end_max']), ('20000101', '20030131'))
        meta = Metadata(title='Water vapor ({start_min}-{end_max})').render(summary)
        self.assertEqual(meta.title, 'Water vapor (20000101-20030131)')

    def test_merge_add_and_remove(self):
        files = monthly().filter(stat='m')
        files.merge(monthly().filter(stat='sd'))
        self.assertEqual(len(files), 6)
        files.add(['extra/preview.png'])
        files.remove('preview.png')
        self.assertNotIn('preview.png', files)
        self.assertIn('wv_sd_20000101_20000131.tif', files)


class TestChangeAtAUrl(unittest.TestCase):
    def after(self, before, now):
        file = SourceFile(
            {'name': 'a.tif', 'source': 'http://x/a.tif', 'checksum': 'abc', **before}
        )
        with patch('zen.fileset.read_headers', return_value=now):
            return file.refresh()

    def test_the_checksum_stays_only_when_a_date_or_an_etag_tells_the_same_content(self):
        day, other = 'Tue, 02 Jan 2024 03:04:05 GMT', 'Wed, 03 Jan 2024 03:04:05 GMT'
        size = {'size': 5}
        dated, tagged = {**size, 'date': '2024-01-02T03:04:05'}, {**size, 'etag': '"v1"'}
        length = {'Content-Length': '5'}
        cases = (
            (dated, {**length, 'Last-Modified': day}, True),
            (dated, {**length, 'Last-Modified': other}, False),
            (dated, {'Content-Length': '6', 'Last-Modified': day}, False),
            (tagged, {**length, 'ETag': '"v1"'}, True),
            (tagged, {**length, 'ETag': '"v2"'}, False),
            (dated, {**length, 'Last-Modified': day, 'ETag': '"v1"'}, True),
            (size, {**length, 'ETag': '"v1"'}, False),
            (dated, length, False),
            (size, length, False),
            ({}, {}, False),
        )
        for before, now, stays in cases:
            with self.subTest(before=before, now=now):
                self.assertEqual('checksum' in self.after(before, now), stays)

    def test_the_etag_is_kept_with_the_file(self):
        self.assertEqual(self.after({}, {'ETag': '"v1"'})['etag'], '"v1"')


class TestTemplateWithAFolder(unittest.TestCase):
    def test_a_template_of_links_gives_the_names_of_the_files(self):
        for end in ('.tif/content', '.tif?download=1'):
            with self.subTest(end=end):
                template = 'https://example.com/api/records/1/files/lc_{year}' + end
                files = FileSet.from_template(template).expand(year=[2000, 2001])
                self.assertEqual(files.names, ['lc_2000.tif', 'lc_2001.tif'])
                self.assertEqual(files[0].source, template.replace('{year}', '2000'))

    """With no root, a template that is a URL or an absolute or marked path names its last part."""

    def test_a_url_or_a_path_gives_the_last_part_as_name_and_the_whole_as_source(self):
        for folder in ('https://example.com/data/', '/data/maps/', './maps/', '../maps/'):
            with self.subTest(folder=folder):
                files = FileSet.from_template(folder + 'lc_{year}.tif').expand(year=[2000, 2001])
                self.assertEqual(files.names, ['lc_2000.tif', 'lc_2001.tif'])
                self.assertEqual(files['lc_2001.tif'].source, folder + 'lc_2001.tif')
                self.assertEqual(files['lc_2001.tif'].properties, {'year': 2001})

    def test_the_source_of_a_template_is_the_whole_template_before_expand(self):
        files = FileSet.from_template('/data/lc_{year}.tif')
        self.assertEqual(files.names, ['lc_{year}.tif'])
        self.assertEqual(files[0].source, '/data/lc_{year}.tif')
        self.assertEqual(files.placeholders, {'year'})

    def test_a_relative_template_stays_as_it_is(self):
        files = FileSet.from_template('2000/lc_{m}.tif').expand(m=[1, 2])
        self.assertEqual(files.names, ['2000/lc_1.tif', '2000/lc_2.tif'])
        self.assertEqual(files[0].source, '2000/lc_1.tif')

    def test_a_template_with_a_root_stays_as_it_is(self):
        files = FileSet.from_template('2000/lc_{m}.tif', root='maps').expand(m=[1])
        self.assertEqual(files.names, ['2000/lc_1.tif'])
        self.assertEqual(files[0].source, os.path.join('maps', '2000', 'lc_1.tif'))

    def test_a_placeholder_in_the_folder_is_known_to_expand(self):
        files = FileSet.from_template('/data/{year}/lc.tif')
        self.assertEqual(files.placeholders, {'year'})
        files.expand(year=[2000])
        self.assertEqual(files.names, ['lc.tif'])
        self.assertEqual(files[0].source, '/data/2000/lc.tif')

    def test_a_placeholder_only_in_the_folder_gives_two_files_with_one_name_an_error(self):
        files = FileSet.from_template('https://example.com/{year}/lc.tif')
        with self.assertRaisesRegex(ValueError, 'lc.tif'):
            files.expand(year=[2000, 2001])

    def test_the_placeholders_of_the_folder_and_of_the_name_work_together(self):
        files = FileSet.from_template('/data/{region}/lc_{year}.tif')
        files.expand(region='a').expand(year=[2000, 2001])
        self.assertEqual(files.names, ['lc_2000.tif', 'lc_2001.tif'])
        self.assertEqual(files[1].source, '/data/a/lc_2001.tif')
        self.assertEqual(files[1].properties, {'region': 'a', 'year': 2001})


class TestSummaryOfNumbers(unittest.TestCase):
    def files(self, values, name='n'):
        return FileSet(
            [
                {'name': f'f{i}.tif', 'source': f'f{i}.tif', 'properties': {name: value}}
                for i, value in enumerate(values)
            ]
        )

    def test_texts_of_numbers_compare_as_numbers_and_give_the_original(self):
        files = FileSet([f'tile_{n}.tif' for n in range(1, 13)], template='tile_{n}.tif')
        summary = files.summary()
        self.assertEqual((summary['n_min'], summary['n_max']), ('1', '12'))

    def test_numbers_and_texts_of_numbers_together(self):
        summary = self.files([5, '10', 2, '3']).summary()
        self.assertEqual((summary['n_min'], summary['n_max']), (2, '10'))

    def test_zeros_on_the_left_decimals_and_negatives(self):
        for values, low, high in (
            (['05', '11', '9'], '05', '11'),
            (['1.5', '10', '2.25'], '1.5', '10'),
            (['-3', '2', '-10'], '-10', '2'),
        ):
            with self.subTest(values=values):
                summary = self.files(values).summary()
                self.assertEqual((summary['n_min'], summary['n_max']), (low, high))

    def test_a_property_missing_in_some_files_is_left_out(self):
        files = self.files(['9', '10'])
        files.add([{'name': 'g.tif', 'source': 'g.tif', 'properties': {}}])
        files.add([{'name': 'h.tif', 'source': 'h.tif', 'properties': {'n': None}}])
        files.add([{'name': 'i.tif', 'source': 'i.tif', 'properties': {'n': ''}}])
        summary = files.summary()
        self.assertEqual((summary['n_min'], summary['n_max']), ('9', '10'))

    def test_other_values_compare_as_before(self):
        summary = self.files(['a', '10', 'b']).summary()
        self.assertEqual((summary['n_min'], summary['n_max']), ('10', 'b'))
        summary = self.files(['20000101', '20030131']).summary()
        self.assertEqual((summary['n_min'], summary['n_max']), ('20000101', '20030131'))
        summary = self.files(['2000-01-31', '2000-01-05']).summary()
        self.assertEqual((summary['n_min'], summary['n_max']), ('2000-01-05', '2000-01-31'))

    def test_numbers_alone_compare_as_before(self):
        summary = FileSet.from_template('t_{n}.tif').expand(n=[3, 20, 100]).summary()
        self.assertEqual((summary['n_min'], summary['n_max']), (3, 100))

    def test_a_function_of_the_user_gets_the_values_as_they_are(self):
        seen = []

        def spy(values):
            seen.append(list(values))
            return len(values)

        summary = self.files(['10', '9', '3']).summary(count=spy)
        self.assertEqual(seen, [['10', '9', '3']])
        self.assertEqual(summary['n_count'], 3)

    def test_a_function_named_min_of_the_user_wins(self):
        summary = self.files(['10', '9']).summary(min=lambda values: 'mine')
        self.assertEqual(summary['n_min'], 'mine')


class TestFilterWithCollections(unittest.TestCase):
    def years(self):
        return FileSet.from_template('lc_{year}.tif').expand(year=list(range(2000, 2011)))

    def found(self, **condition):
        return [file.properties['year'] for file in self.years().filter(**condition)]

    def test_a_tuple_of_other_than_two_values_is_a_list_of_values(self):
        self.assertEqual(self.found(year=(2000, 2005, 2010)), [2000, 2005, 2010])
        self.assertEqual(self.found(year=('2001',)), [2001])
        self.assertEqual(self.found(year=()), [])

    def test_a_tuple_of_two_stays_a_range(self):
        self.assertEqual(self.found(year=(2003, 2005)), [2003, 2004, 2005])

    def test_a_frozenset_is_a_list_of_values(self):
        self.assertEqual(self.found(year=frozenset({2001, '2004'})), [2001, 2004])

    def test_the_keys_of_a_dict_are_a_list_of_values(self):
        data = {2002: 'a', '2006': 'b', 2009: 'c'}
        self.assertEqual(self.found(year=data.keys()), [2002, 2006, 2009])
        self.assertEqual(self.found(year=data), [2002, 2006, 2009])

    def test_other_collections_are_lists_of_values(self):
        for collection in (deque([2001, 2002]), {1: 2001, 2: 2002}.values()):
            with self.subTest(collection=type(collection).__name__):
                self.assertEqual(self.found(year=collection), [2001, 2002])

    def test_a_text_is_still_one_value(self):
        self.assertEqual(self.found(year='2004'), [2004])


class TestRemoteFile(ServiceTest):
    def in_folder(self):
        before = os.getcwd()
        os.chdir(self.dir)
        self.addCleanup(os.chdir, before)

    def test_the_checksum_of_a_file_with_a_folder_in_its_name_works(self):
        self.in_folder()
        self.service.public['r.tif'] = b'remote'
        file = SourceFile(
            {'name': 'sub/r.tif', 'source': f'{self.service.url}/public/r.tif', 'properties': {}}
        )
        self.assertEqual(file.checksum, hashlib.md5(b'remote').hexdigest())
        self.assertEqual(os.listdir(os.path.join(self.dir, '.zen')), [])
        self.assertEqual(os.listdir(self.dir), ['.zen'])

    def test_the_checksum_of_a_file_that_cannot_be_read_leaves_the_folder_empty(self):
        self.in_folder()
        file = SourceFile(f'{self.service.url}/public/none.tif')
        with self.assertRaises(requests.HTTPError):
            file.checksum  # noqa: B018
        if os.path.isdir(os.path.join(self.dir, '.zen')):
            self.assertEqual(os.listdir(os.path.join(self.dir, '.zen')), [])

    def test_two_files_with_one_name_in_the_download_do_not_share_a_path(self):
        self.in_folder()
        self.service.public['r.tif'] = b'remote'
        first = SourceFile(f'{self.service.url}/public/r.tif')
        second = SourceFile(
            {'name': 'r.tif', 'source': f'{self.service.url}/public/r.tif', 'properties': {}}
        )
        self.assertEqual(first.checksum, second.checksum)

    def test_the_size_and_date_of_a_file_behind_a_redirect_are_of_the_file(self):
        self.service.public['r.tif'] = b'remote'
        file = SourceFile(f'{self.service.url}/redirect/r.tif')
        self.assertEqual(file.size, 6)
        self.assertEqual(file.date, '2024-01-02T03:04:05')

    def test_a_redirect_to_an_address_that_refuses_head_gives_no_size_and_no_date(self):
        file = SourceFile(f'{self.service.url}/redirect/none.tif')
        self.assertIsNone(file.size)
        self.assertIsNone(file.date)


class LocalTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = folder.name

    def write(self, name, content):
        path = os.path.join(self.dir, name)
        with open(path, 'wb') as file:
            file.write(content)
        return path


class TestLocalFiles(LocalTest):
    def test_size_and_checksum_of_local_files(self):
        self.write('a.csv', b'12345')
        self.write('b.csv', b'123')
        files = FileSet.from_template('{name}.csv', root=self.dir).expand(name=['a', 'b'])
        self.assertEqual(files.size, 8)
        self.assertEqual(files['a.csv'].checksum, '827ccb0eea8a706c4c34a16891f84e7b')

    def test_the_checksum_is_computed_again_only_when_the_file_changes(self):
        path = self.write('a.csv', b'one')
        file = SourceFile(path)
        first = file.checksum
        self.assertEqual(file.checksum, first)
        self.write('a.csv', b'other')
        os.utime(path, (1, 1))
        file.refresh()
        self.assertNotEqual(file.checksum, first)

    def test_it_goes_to_json_and_back(self):
        self.write('a.csv', b'one')
        files = FileSet([os.path.join(self.dir, 'a.csv')])
        files['a.csv'].refresh()
        again = FileSet(json.loads(json.dumps(files.data)))
        self.assertEqual(again.data, files.data)
        self.assertEqual(set(files.data[0]), {'name', 'source', 'properties', 'size', 'date'})

    def test_from_file_reads_the_local_files_of_an_old_dataset(self):
        old = {
            'zenodo': None,
            'localfiles': [
                {
                    'filename': 'a.csv',
                    'links': {'download': '/data/a.csv'},
                    'properties': {'n': '1'},
                    'filesize': 3,
                    'filedate': '2024-01-02T03:04:05',
                    'checksum': 'abc',
                }
            ],
        }
        path = self.write('dataset.json', json.dumps(old).encode())
        file = FileSet.from_file(path)['a.csv']
        self.assertEqual(
            dict(file),
            {
                'name': 'a.csv',
                'source': '/data/a.csv',
                'properties': {'n': '1'},
                'size': 3,
                'date': '2024-01-02T03:04:05',
                'checksum': 'abc',
            },
        )


class TestUpload(ServiceTest):
    def contents(self):
        return [r for r in self.service.requests if r['path'].endswith('/content')]

    def test_the_files_go_to_the_draft_once(self):
        self.path('a.csv', b'one')
        self.path('b.csv', b'two')
        files = FileSet.from_template('{n}.csv', root=self.dir).expand(n=['a', 'b'])
        draft = self.draft()
        files.upload(draft, quietly=True)
        self.assertEqual(sorted(draft.files.keys()), ['a.csv', 'b.csv'])
        self.assertEqual(len(self.contents()), 2)
        files.upload(draft, quietly=True)
        self.assertEqual(len(self.contents()), 2)

    def test_a_changed_file_is_sent_again(self):
        path = self.path('a.csv', b'one')
        files = FileSet([path])
        draft = self.draft()
        files.upload(draft, quietly=True)
        self.path('a.csv', b'other content')
        files.upload(draft, quietly=True)
        self.assertEqual(len(self.contents()), 2)
        self.assertEqual(draft.files['a.csv'].size, len(b'other content'))

    def test_a_remote_file_already_sent_is_not_downloaded_again(self):
        self.service.public['r.tif'] = b'remote'
        files = FileSet([f'{self.service.url}/public/r.tif'])
        draft = self.draft()
        files.upload(draft, quietly=True)
        files.upload(draft, quietly=True)
        downloads = [
            r
            for r in self.service.requests
            if r['method'] == 'GET' and r['path'] == '/public/r.tif'
        ]
        self.assertEqual(len(downloads), 1)
        self.assertEqual(files['r.tif'].checksum, hashlib.md5(b'remote').hexdigest())
