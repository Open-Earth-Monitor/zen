import hashlib
import json
import os
import tempfile
import unittest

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
