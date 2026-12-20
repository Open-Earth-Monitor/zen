import json
import os
import warnings
from copy import deepcopy
from unittest.mock import patch

from tests.test_draft import ServiceTest
from zen import DatasetRecord, FileSet, InvenioRDMError, Metadata, Person


class RecordTest(ServiceTest):
    def setUp(self):
        super().setUp()
        self.state = os.path.join(self.dir, 'lc.json')
        self.path('lc_2000.tif', b'two thousand')
        self.path('lc_2001.tif', b'two thousand and one')

    def files(self, years=(2000, 2001)):
        return FileSet.from_template('lc_{year}.tif', root=self.dir).expand(year=list(years))

    def template(self, title='Land cover, {year_min} to {year_max}'):
        return Metadata(
            resource_type='dataset',
            title=title,
            publication_date='2024-01-01',
            creators=[Person('Silva, Ana')],
        )

    def record(self, **kwargs):
        kwargs.setdefault('files', self.files())
        kwargs.setdefault('metadata', self.template())
        return DatasetRecord(self.state, **kwargs)

    def writes(self):
        return [r for r in self.service.requests if r['method'] != 'GET' and r['method'] != 'HEAD']

    def published(self):
        record = self.record()
        record.sync(self.zen, quietly=True)
        record.publish(self.zen, quietly=True)
        return record


class TestWarnings(RecordTest):
    def caught(self, function):
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter('always')
            function()
        return [str(warning.message) for warning in caught]

    def test_sync_does_not_warn_about_the_files_it_sends_after_the_metadata(self):
        self.assertEqual(self.caught(lambda: self.record().sync(self.zen, quietly=True)), [])

    def test_sync_warns_about_an_invalid_field_once(self):
        record = self.record(metadata=Metadata(resource_type='dataset'))
        (message,) = self.caught(lambda: record.sync(self.zen, quietly=True))
        self.assertIn('metadata.title', message)
        self.assertNotIn('files.enabled', message)


class TestNewRecord(RecordTest):
    def test_plan_says_what_sync_would_do_and_changes_nothing(self):
        plan = self.record().plan(self.zen)
        self.assertEqual((plan.record, plan.metadata), ('new', True))
        self.assertEqual(plan.send, ['lc_2000.tif', 'lc_2001.tif'])
        self.assertEqual(plan.size, len(b'two thousand') + len(b'two thousand and one'))
        self.assertIn('new record', str(plan))
        self.assertEqual(self.writes(), [])
        self.assertFalse(os.path.exists(self.state))

    def test_sync_creates_the_draft_and_sends_the_metadata_and_the_files(self):
        record = self.record()
        record.sync(self.zen, quietly=True)
        draft = self.zen.get_draft(record.record_id)
        self.assertEqual(draft.metadata.title, 'Land cover, 2000 to 2001')
        self.assertEqual(sorted(draft.files.keys()), ['lc_2000.tif', 'lc_2001.tif'])
        with open(self.state) as file:
            state = json.load(file)
        self.assertEqual(state['record']['id'], record.record_id)
        self.assertEqual(state['service'], self.service.url)
        self.assertEqual(len(state['files']), 2)

    def test_a_second_sync_sends_nothing(self):
        self.record().sync(self.zen, quietly=True)
        before = len(self.writes())
        plan = self.record().sync(self.zen, quietly=True)
        self.assertFalse(plan.changes)
        self.assertEqual(len(self.writes()), before)

    def test_a_file_that_left_is_removed_and_a_changed_one_is_sent_again(self):
        self.record().sync(self.zen, quietly=True)
        self.path('lc_2000.tif', b'made again')
        record = self.record(files=self.files([2000]))
        plan = record.plan(self.zen)
        self.assertEqual((plan.send, plan.remove), (['lc_2000.tif'], ['lc_2001.tif']))
        record.sync(self.zen, quietly=True)
        draft = self.zen.get_draft(record.record_id)
        self.assertEqual(draft.files.keys(), ['lc_2000.tif'])
        self.assertEqual(draft.files['lc_2000.tif'].size, len(b'made again'))


class TestPublished(RecordTest):
    def test_publish_then_nothing_to_do(self):
        record = self.published()
        self.assertTrue(self.zen.get_record(record.record_id).is_published)
        self.assertEqual(record.plan(self.zen).record, 'published')
        self.assertFalse(record.plan(self.zen).changes)

    def test_publish_refuses_changes_not_sent(self):
        record = self.record()
        record.sync(self.zen, quietly=True)
        self.path('lc_2001.tif', b'changed after the sync')
        with self.assertRaisesRegex(ValueError, 'sync'):
            self.record().publish(self.zen, quietly=True)

    def test_publish_refuses_a_record_with_no_draft(self):
        with self.assertRaisesRegex(ValueError, 'no draft'):
            self.record().publish(self.zen, quietly=True)

    def test_a_metadata_change_is_an_edit_not_a_new_version(self):
        record = self.published()
        record = self.record(metadata=self.template('Land cover of the Cerrado'))
        plan = record.sync(self.zen, quietly=True)
        self.assertEqual((plan.record, plan.metadata, plan.blocked), ('published', True, False))
        self.assertEqual(self.service.sent('POST', '/versions'), [])
        record.publish(self.zen, quietly=True)
        published = self.zen.get_record(record.record_id)
        self.assertEqual(published.metadata.title, 'Land cover of the Cerrado')

    def test_a_file_change_stops_sync_and_asks_for_a_new_version(self):
        record = self.published()
        self.path('lc_2001.tif', b'a map made again')
        before = len(self.writes())
        plan = record.sync(self.zen, quietly=True)
        self.assertTrue(plan.blocked)
        self.assertIn('new_version', str(plan))
        self.assertEqual(len(self.writes()), before)

    def test_new_version_brings_the_files_and_sync_sends_only_the_changed_one(self):
        record = self.published()
        first = record.record_id
        self.path('lc_2001.tif', b'a map made again')
        record.new_version(self.zen, version='v2', quietly=True)
        self.assertNotEqual(record.record_id, first)
        plan = record.plan(self.zen)
        self.assertEqual((plan.record, plan.send, plan.metadata), ('draft', ['lc_2001.tif'], True))
        contents = len(self.service.sent('PUT', '/content'))
        record.sync(self.zen, quietly=True)
        self.assertEqual(len(self.service.sent('PUT', '/content')), contents + 1)
        record.publish(self.zen, quietly=True)
        new = self.zen.get_record(record.record_id)
        self.assertEqual(new.metadata.version, 'v2')
        self.assertEqual(new.concept_id, self.zen.get_record(first).concept_id)

    def test_new_version_needs_a_published_record(self):
        record = self.record()
        record.sync(self.zen, quietly=True)
        with self.assertRaisesRegex(ValueError, 'published'):
            record.new_version(self.zen, quietly=True)


class TestState(RecordTest):
    def test_a_lost_state_is_rebuilt_from_the_service(self):
        id = self.published().record_id
        os.remove(self.state)
        before = len(self.service.sent('PUT', '/content'))
        record = self.record(record=id)
        plan = record.plan(self.zen)
        self.assertEqual((plan.record, plan.send, plan.remove), ('published', [], []))
        self.assertEqual(len(self.service.sent('PUT', '/content')), before)

    def test_the_state_of_another_service_is_refused(self):
        self.record().sync(self.zen, quietly=True)
        with open(self.state) as file:
            state = json.load(file)
        state['service'] = 'https://zenodo.org'
        with open(self.state, 'w') as file:
            json.dump(state, file)
        with self.assertRaisesRegex(ValueError, 'zenodo.org'):
            self.record().plan(self.zen)

    def test_a_dataset_of_the_old_api_is_taken(self):
        id = self.published().record_id
        old = {
            'zenodo': {'id': id},
            'localfiles': [
                {
                    'filename': f'lc_{year}.tif',
                    'links': {'download': os.path.join(self.dir, f'lc_{year}.tif')},
                }
                for year in (2000, 2001)
            ],
        }
        with open(self.state, 'w') as file:
            json.dump(old, file)
        record = DatasetRecord(self.state)
        self.assertEqual(record.record_id, id)
        self.assertEqual(record.files.names, ['lc_2000.tif', 'lc_2001.tif'])
        plan = record.plan(self.zen)
        self.assertEqual((plan.record, plan.send, plan.metadata), ('published', [], False))

    def test_the_state_is_saved_after_each_file(self):
        saves = []
        record = self.record()
        original = record.save
        record.save = lambda: (saves.append(1), original())
        record.sync(self.zen, quietly=True)
        self.assertGreaterEqual(len(saves), 2 + 1)


class StateTest(RecordTest):
    def read_state(self):
        with open(self.state) as file:
            return json.load(file)

    def write_state(self, state):
        with open(self.state, 'w') as file:
            json.dump(state, file)

    def draft_of(self, record):
        return self.zen.get_draft(record.record_id)

    def described(self, **fields):
        metadata = self.template()
        for name, value in fields.items():
            setattr(metadata, name, value)
        return metadata

    def plain(self):
        """A metadata with no placeholder, for a record with no files."""
        return self.template('Land cover')

    def url(self, name):
        return f'{self.service.url}/public/{name}'


class TestChangedFileIsSent(StateTest):
    """M1: the checksum of the state goes only to a file of the same content."""

    def test_a_changed_file_is_sent_when_its_size_and_date_were_read_before(self):
        for read in ('size', 'date', 'both'):
            with self.subTest(read=read):
                self.setUp()
                self.record().sync(self.zen, quietly=True)
                self.path('lc_2001.tif', b'twenty-two thousand!')
                files = self.files()
                if read in ('size', 'both'):
                    self.assertIsNotNone(files['lc_2001.tif'].size)
                if read in ('date', 'both'):
                    self.assertIsNotNone(files['lc_2001.tif'].date)
                plan = self.record(files=files).plan(self.zen)
                self.assertEqual(plan.send, ['lc_2001.tif'])

    def test_a_file_with_the_same_size_and_another_date_is_sent_when_read_before(self):
        self.record().sync(self.zen, quietly=True)
        path = self.path('lc_2001.tif', b'TWO THOUSAND AND ONE')
        self.assertEqual(os.path.getsize(path), len(b'two thousand and one'))
        os.utime(path, (1_600_000_000, 1_600_000_000))
        files = self.files()
        self.assertIsNotNone(files['lc_2001.tif'].size)
        self.assertIsNotNone(files['lc_2001.tif'].date)
        plan = self.record(files=files).plan(self.zen)
        self.assertEqual(plan.send, ['lc_2001.tif'])

    def test_a_file_with_the_same_size_and_another_date_is_sent(self):
        self.record().sync(self.zen, quietly=True)
        path = self.path('lc_2001.tif', b'TWO THOUSAND AND ONE')
        os.utime(path, (1_600_000_000, 1_600_000_000))
        self.assertEqual(self.record().plan(self.zen).send, ['lc_2001.tif'])

    def test_a_file_that_did_not_change_keeps_its_checksum_and_is_not_read_again(self):
        self.record().sync(self.zen, quietly=True)
        files = self.files()
        self.assertIsNotNone(files['lc_2001.tif'].size)
        self.assertIsNotNone(files['lc_2001.tif'].date)
        with patch('zen.fileset.checksum') as read:
            record = self.record(files=files)
            plan = record.plan(self.zen)
        read.assert_not_called()
        self.assertEqual(plan.send, [])
        self.assertIn('checksum', record.files['lc_2001.tif'])

    def test_a_file_with_no_size_and_no_date_takes_the_three_values_of_the_state(self):
        self.record().sync(self.zen, quietly=True)
        saved = {file['name']: file for file in self.read_state()['files']}
        record = self.record()
        for name, old in saved.items():
            file = record.files[name]
            self.assertEqual(
                [file.get(k) for k in ('size', 'date', 'checksum')],
                [old['size'], old['date'], old['checksum']],
            )


class TestFilesOfTheRecordAreLeftAlone(StateTest):
    """M2: no files given and none in the state: the files of the record are not touched."""

    def forget_files(self):
        state = self.read_state()
        state['files'] = []
        self.write_state(state)

    def test_a_published_record_with_no_files_in_the_state_has_nothing_to_remove(self):
        self.published()
        self.forget_files()
        record = DatasetRecord(self.state, metadata=self.plain())
        plan = record.plan(self.zen)
        self.assertEqual((plan.record, plan.send, plan.remove), ('published', [], []))
        self.assertFalse(plan.blocked)

    def test_a_draft_with_no_files_in_the_state_keeps_its_files_on_sync_and_publish(self):
        record = self.record()
        record.sync(self.zen, quietly=True)
        self.forget_files()
        record = DatasetRecord(self.state, metadata=self.template('Another title'))
        plan = record.sync(self.zen, quietly=True)
        self.assertEqual((plan.send, plan.remove), ([], []))
        self.assertEqual(self.draft_of(record).files.keys(), ['lc_2000.tif', 'lc_2001.tif'])
        record.publish(self.zen, quietly=True)
        published = self.zen.get_record(record.record_id)
        self.assertEqual(published.files.keys(), ['lc_2000.tif', 'lc_2001.tif'])

    def test_a_new_version_keeps_the_files_when_there_are_none_in_the_state(self):
        self.published()
        self.forget_files()
        record = DatasetRecord(self.state, metadata=self.plain())
        record.new_version(self.zen, quietly=True)
        plan = record.sync(self.zen, quietly=True)
        self.assertEqual((plan.send, plan.remove), ([], []))
        self.assertEqual(self.draft_of(record).files.keys(), ['lc_2000.tif', 'lc_2001.tif'])
        record.publish(self.zen, quietly=True)

    def test_a_record_given_by_its_id_with_no_files_has_nothing_to_remove(self):
        id = self.published().record_id
        os.remove(self.state)
        record = DatasetRecord(self.state, metadata=self.plain(), record=id)
        plan = record.plan(self.zen)
        self.assertEqual((plan.send, plan.remove), ([], []))

    def test_files_added_later_count_as_usual(self):
        self.published()
        self.forget_files()
        record = DatasetRecord(self.state, metadata=self.plain())
        record.files.add([self.path('lc_2000.tif')])
        plan = record.plan(self.zen)
        self.assertEqual((plan.send, plan.remove), ([], ['lc_2001.tif']))


class TestEmptySet(StateTest):
    """M3: an empty FileSet given, when the record has files, is an error."""

    def test_an_empty_set_is_refused_by_plan_sync_and_publish_of_a_draft(self):
        self.record().sync(self.zen, quietly=True)
        calls = {
            'plan': lambda r: r.plan(self.zen),
            'sync': lambda r: r.sync(self.zen, quietly=True),
            'publish': lambda r: r.publish(self.zen, quietly=True),
        }
        for name, call in calls.items():
            with self.subTest(call=name):
                record = self.record(files=FileSet(), metadata=self.plain())
                before = len(self.writes())
                with self.assertRaisesRegex(ValueError, 'empty'):
                    call(record)
                self.assertEqual(len(self.writes()), before)
                self.assertEqual(self.draft_of(record).files.keys(), ['lc_2000.tif', 'lc_2001.tif'])

    def test_an_empty_set_is_refused_for_a_published_record_and_its_new_version(self):
        self.published()
        calls = {
            'plan': lambda r: r.plan(self.zen),
            'new_version': lambda r: r.new_version(self.zen, quietly=True),
        }
        for name, call in calls.items():
            with self.subTest(call=name):
                record = self.record(files=FileSet(), metadata=self.plain())
                before = len(self.writes())
                with self.assertRaisesRegex(ValueError, 'empty'):
                    call(record)
                self.assertEqual(len(self.writes()), before)

    def test_a_set_that_a_filter_left_empty_is_refused(self):
        self.record().sync(self.zen, quietly=True)
        nothing = self.files().filter(year=range(1900, 1910))
        with self.assertRaisesRegex(ValueError, 'empty'):
            self.record(files=nothing, metadata=self.plain()).plan(self.zen)

    def test_an_empty_set_is_fine_when_the_record_has_no_files(self):
        record = self.record(files=FileSet(), metadata=self.plain())
        plan = record.plan(self.zen)
        self.assertEqual((plan.record, plan.send, plan.remove), ('new', [], []))
        record.sync(self.zen, quietly=True)
        plan = self.record(files=FileSet(), metadata=self.plain()).plan(self.zen)
        self.assertEqual((plan.record, plan.send, plan.remove), ('draft', [], []))

    def test_files_not_in_a_set_that_has_files_are_removed_and_the_plan_tells_it(self):
        self.published()
        record = self.record(files=self.files([2000]))
        plan = record.plan(self.zen)
        self.assertEqual(plan.remove, ['lc_2001.tif'])
        self.assertIn('1 file(s) to remove', str(plan))


class TestUrlFiles(StateTest):
    """M4: a file at a URL takes the checksum of the service only if the state never knew it."""

    def setUp(self):
        super().setUp()
        self.service.public.update({'a.csv': b'aaaa', 'b.csv': b'bbbb'})

    def test_a_source_that_changed_is_downloaded_even_with_the_same_size(self):
        record = DatasetRecord(self.state, FileSet([self.url('a.csv')]))
        record.sync(self.zen, quietly=True)
        other = FileSet([{'name': 'a.csv', 'source': self.url('b.csv')}])
        plan = DatasetRecord(self.state, other).plan(self.zen)
        self.assertEqual(plan.send, ['a.csv'])

    def test_a_date_that_changed_is_downloaded_even_with_the_same_size(self):
        DatasetRecord(self.state, FileSet([self.url('a.csv')])).sync(self.zen, quietly=True)
        self.service.public['a.csv'] = b'cccc'
        state = self.read_state()
        state['files'][0]['date'] = '2023-01-01T00:00:00'
        self.write_state(state)
        plan = DatasetRecord(self.state, FileSet([self.url('a.csv')])).plan(self.zen)
        self.assertEqual(plan.send, ['a.csv'])

    def test_a_date_that_changed_with_the_same_content_is_downloaded_once(self):
        DatasetRecord(self.state, FileSet([self.url('a.csv')])).sync(self.zen, quietly=True)
        state = self.read_state()
        state['files'][0]['date'] = '2023-01-01T00:00:00'
        self.write_state(state)
        before = len(self.service.sent('GET', '/public/a.csv'))
        for _ in range(3):
            files = FileSet([self.url('a.csv')])
            plan = DatasetRecord(self.state, files).sync(self.zen, quietly=True)
            self.assertFalse(plan.changes)
        self.assertEqual(len(self.service.sent('GET', '/public/a.csv')) - before, 1)

    def test_a_state_that_cannot_be_written_does_not_stop_a_sync_with_nothing_to_do(self):
        DatasetRecord(self.state, FileSet([self.url('a.csv')])).sync(self.zen, quietly=True)
        state = self.read_state()
        state['files'][0]['date'] = '2023-01-01T00:00:00'
        self.write_state(state)
        record = DatasetRecord(self.state, FileSet([self.url('a.csv')]))
        with patch('zen.management.save_json', side_effect=PermissionError('closed')):
            self.assertFalse(record.sync(self.zen, quietly=True).changes)

    def test_a_change_is_seen_when_the_server_gives_neither_size_nor_date(self):
        with patch('zen.fileset.read_headers', return_value={}):
            DatasetRecord(self.state, FileSet([self.url('a.csv')])).sync(self.zen, quietly=True)
            same = DatasetRecord(self.state, FileSet([self.url('a.csv')])).plan(self.zen)
            self.service.public['a.csv'] = b'cccc'
            plan = DatasetRecord(self.state, FileSet([self.url('a.csv')])).plan(self.zen)
        self.assertEqual((same.send, plan.send), ([], ['a.csv']))

    def test_a_state_with_no_etag_needs_no_download_when_the_date_is_the_same(self):
        DatasetRecord(self.state, FileSet([self.url('a.csv')])).sync(self.zen, quietly=True)
        before = len(self.service.sent('GET', '/public/a.csv'))
        headers = {'Content-Length': '4', 'Last-Modified': 'Tue, 02 Jan 2024 03:04:05 GMT'}
        with patch('zen.fileset.read_headers', return_value={**headers, 'ETag': '"v1"'}):
            files = FileSet([self.url('a.csv')])
            self.assertEqual(files.size, 4)
            record = DatasetRecord(self.state, files)
            self.assertFalse(record.sync(self.zen, quietly=True).changes)
        self.assertEqual(len(self.service.sent('GET', '/public/a.csv')), before)
        self.assertEqual(self.read_state()['files'][0]['etag'], '"v1"')

    def test_a_dataset_of_the_old_api_gives_its_etag(self):
        file = {
            'filename': 'a.csv',
            'links': {'download': self.url('a.csv')},
            'etag': '"v1"',
            'checksum': 'abc',
        }
        self.assertEqual(FileSet([file])[0]['etag'], '"v1"')

    def test_an_etag_that_is_the_same_needs_no_download(self):
        with patch('zen.fileset.read_headers', return_value={'ETag': '"v1"'}):
            DatasetRecord(self.state, FileSet([self.url('a.csv')])).sync(self.zen, quietly=True)
            before = len(self.service.sent('GET', '/public/a.csv'))
            for read in (True, False):
                files = FileSet([self.url('a.csv')])
                if read:
                    self.assertIsNone(files[0].size)
                self.assertFalse(DatasetRecord(self.state, files).plan(self.zen).changes)
        self.assertEqual(len(self.service.sent('GET', '/public/a.csv')), before)

    def test_a_changed_file_is_still_known_after_a_download_that_failed(self):
        DatasetRecord(self.state, FileSet([self.url('a.csv')])).sync(self.zen, quietly=True)
        self.service.public['a.csv'] = b'cccc'
        state = self.read_state()
        state['files'][0]['date'] = '2023-01-01T00:00:00'
        self.write_state(state)
        self.service.failures.append(('GET', '/public/a.csv', 404))
        record = DatasetRecord(self.state, FileSet([self.url('a.csv')]))
        with self.assertRaisesRegex(Exception, '404'):
            record.plan(self.zen)
        record.save()
        plan = DatasetRecord(self.state, FileSet([self.url('a.csv')])).plan(self.zen)
        self.assertEqual(plan.send, ['a.csv'])

    def test_a_record_given_by_its_id_takes_the_checksum_with_no_download(self):
        self.service.add_record('x1', {'title': 'T'}, {'a.csv': b'aaaa'})
        record = DatasetRecord(self.state, FileSet([self.url('a.csv')]), record='x1')
        plan = record.plan(self.zen)
        self.assertEqual((plan.send, plan.remove), ([], []))
        self.assertEqual(self.service.sent('GET', '/public/a.csv'), [])

    def test_a_file_of_the_state_with_no_checksum_takes_it_with_no_download(self):
        self.service.add_record('x1', {'title': 'T'}, {'a.csv': b'aaaa'})
        self.write_state(
            {
                'record': {'id': 'x1'},
                'files': [{'name': 'a.csv', 'source': self.url('a.csv'), 'properties': {}}],
            }
        )
        plan = DatasetRecord(self.state, FileSet([self.url('a.csv')])).plan(self.zen)
        self.assertEqual(plan.send, [])
        self.assertEqual(self.service.sent('GET', '/public/a.csv'), [])


class TestVersion(StateTest):
    """M5: the version of new_version()."""

    def next_version(self, record, version=None):
        record.new_version(self.zen, version=version, quietly=True)
        record.sync(self.zen, quietly=True)
        found = self.draft_of(record).metadata.get('version')
        record.publish(self.zen, quietly=True)
        return found

    def test_a_new_version_with_no_version_forgets_the_one_before(self):
        record = self.published()
        self.assertEqual(self.next_version(record, 'v2'), 'v2')
        self.assertFalse(self.next_version(record))
        self.assertEqual(self.next_version(record, 'v4'), 'v4')
        self.assertFalse(self.next_version(record))

    def test_the_version_is_forgotten_after_the_state_is_read_again(self):
        record = self.published()
        self.next_version(record, 'v2')
        again = self.record()
        self.assertFalse(self.next_version(again))

    def test_the_version_given_wins_over_the_template_until_the_next_new_version(self):
        record = self.record(metadata=self.described(version='v1'))
        record.sync(self.zen, quietly=True)
        record.publish(self.zen, quietly=True)
        self.assertEqual(self.next_version(record, 'v9'), 'v9')
        self.assertEqual(self.next_version(record), 'v1')

    def test_with_no_metadata_the_version_goes_to_the_draft_at_once(self):
        self.published()
        record = self.record(metadata=None)
        record.new_version(self.zen, version='v3', quietly=True)
        metadata = self.draft_of(record).metadata
        self.assertEqual(metadata.version, 'v3')
        self.assertEqual(metadata.title, 'Land cover, 2000 to 2001')


class TestFieldsThatLeft(StateTest):
    """M6: a field sent before and not in the new metadata is removed from the draft."""

    def test_a_field_that_left_the_metadata_is_removed_from_a_draft(self):
        self.record(metadata=self.described(description='First')).sync(self.zen, quietly=True)
        record = self.record(metadata=self.template())
        record.sync(self.zen, quietly=True)
        self.assertIsNone(self.draft_of(record).metadata.get('description'))

    def test_a_field_that_left_the_metadata_is_removed_by_an_edit_of_a_published_record(self):
        record = self.record(metadata=self.described(description='First'))
        record.sync(self.zen, quietly=True)
        record.publish(self.zen, quietly=True)
        record = self.record(metadata=self.template())
        plan = record.sync(self.zen, quietly=True)
        self.assertEqual((plan.record, plan.metadata), ('published', True))
        self.assertIsNone(self.draft_of(record).metadata.get('description'))
        record.publish(self.zen, quietly=True)
        self.assertIsNone(self.zen.get_record(record.record_id).metadata.get('description'))

    def test_a_custom_field_that_left_the_metadata_is_removed(self):
        metadata = self.template()
        metadata.custom_fields.code_repository = 'https://example.org/code'
        self.record(metadata=metadata).sync(self.zen, quietly=True)
        record = self.record(metadata=self.template())
        record.sync(self.zen, quietly=True)
        custom = self.draft_of(record).metadata.custom_fields
        self.assertIsNone(custom.get('code:codeRepository'))

    def test_a_field_that_left_is_removed_after_a_new_version(self):
        record = self.record(metadata=self.described(description='First'))
        record.sync(self.zen, quietly=True)
        record.publish(self.zen, quietly=True)
        record.new_version(self.zen, version='v2', quietly=True)
        self.assertEqual(self.draft_of(record).metadata.description, 'First')
        record = self.record(metadata=self.template())
        record.sync(self.zen, quietly=True)
        self.assertIsNone(self.draft_of(record).metadata.get('description'))
        record.publish(self.zen, quietly=True)

    def test_a_custom_field_that_left_is_removed_after_a_new_version(self):
        metadata = self.template()
        metadata.custom_fields.code_repository = 'https://example.org/code'
        record = self.record(metadata=metadata)
        record.sync(self.zen, quietly=True)
        record.publish(self.zen, quietly=True)
        record.new_version(self.zen, quietly=True)
        record = self.record(metadata=self.template())
        record.sync(self.zen, quietly=True)
        custom = self.draft_of(record).metadata.custom_fields
        self.assertIsNone(custom.get('code:codeRepository'))

    def test_fields_that_zen_never_sent_stay(self):
        record = self.record()
        record.sync(self.zen, quietly=True)
        stored = self.service.records[record.record_id]
        stored['metadata']['subjects'] = [{'subject': 'by hand'}]
        stored.setdefault('custom_fields', {})['dwc:note'] = 'by hand'
        record = self.record(metadata=self.template('Another title'))
        plan = record.sync(self.zen, quietly=True)
        self.assertTrue(plan.metadata)
        draft = self.draft_of(record)
        self.assertEqual(draft.metadata.title, 'Another title')
        self.assertEqual(draft.metadata['subjects'], [{'subject': 'by hand'}])
        self.assertEqual(draft.metadata.custom_fields['dwc:note'], 'by hand')

    def test_the_publisher_is_never_removed(self):
        record = self.record(metadata=self.described(publisher='My lab'))
        record.sync(self.zen, quietly=True)
        self.assertEqual(self.draft_of(record).metadata.publisher, 'My lab')
        record = self.record(metadata=self.template('Another title'))
        record.sync(self.zen, quietly=True)
        self.assertEqual(self.draft_of(record).metadata.publisher, 'My lab')
        record.publish(self.zen, quietly=True)

    def test_the_state_of_0_7_2_after_a_new_version_removes_nothing_and_gives_no_error(self):
        record = self.record(metadata=self.described(description='First'))
        record.sync(self.zen, quietly=True)
        record.publish(self.zen, quietly=True)
        record.new_version(self.zen, version='v2', quietly=True)
        state = self.read_state()
        state['metadata'], state['custom_fields'] = None, None
        self.write_state(state)
        record = self.record(metadata=self.template())
        record.sync(self.zen, quietly=True)
        self.assertEqual(self.draft_of(record).metadata.description, 'First')
        record.publish(self.zen, quietly=True)


class TestStateBeforeTheDraft(StateTest):
    """M7: the state file is written before a draft is made."""

    def test_a_state_that_cannot_be_written_leaves_no_draft_on_sync(self):
        self.path('blocker', b'a file, not a folder')
        record = DatasetRecord(
            os.path.join(self.dir, 'blocker', 'lc.json'), self.files(), self.template()
        )
        with self.assertRaises(OSError):
            record.sync(self.zen, quietly=True)
        self.assertEqual(self.service.sent('POST', '/records'), [])
        self.assertEqual(self.service.records, {})

    def test_a_state_that_cannot_be_written_leaves_no_draft_on_reserve_doi(self):
        self.path('blocker', b'a file, not a folder')
        record = DatasetRecord(os.path.join(self.dir, 'blocker', 'lc.json'), self.files())
        with self.assertRaises(OSError):
            record.reserve_doi(self.zen, quietly=True)
        self.assertEqual(self.service.records, {})

    def test_a_state_that_cannot_be_written_opens_no_edit_of_a_published_record(self):
        id = self.published().record_id
        record = self.record(metadata=self.template('Another title'))
        os.remove(self.state)
        os.mkdir(self.state)
        with self.assertRaises(OSError):
            record.sync(self.zen, quietly=True)
        self.assertFalse(self.service.records[id]['is_draft'])


class TestDiscardedEdit(StateTest):
    """M8: an edit discarded on the website is seen. The fake service keeps one copy of the
    metadata, so a test restores the record from a copy made before the edit."""

    def edited(self):
        record = self.published()
        before = deepcopy(self.service.records[record.record_id])
        edit = self.record(metadata=self.template('Land cover of the Cerrado'))
        edit.sync(self.zen, quietly=True)
        return record.record_id, before

    def test_the_metadata_is_sent_again_after_the_edit_was_discarded(self):
        id, before = self.edited()
        self.service.records[id].update(before)
        record = self.record(metadata=self.template('Land cover of the Cerrado'))
        plan = record.plan(self.zen)
        self.assertEqual((plan.record, plan.metadata), ('published', True))
        record.sync(self.zen, quietly=True)
        self.assertEqual(self.draft_of(record).metadata.title, 'Land cover of the Cerrado')
        record.publish(self.zen, quietly=True)
        self.assertEqual(self.zen.get_record(id).metadata.title, 'Land cover of the Cerrado')

    def test_an_edit_published_on_the_website_gives_nothing_to_do(self):
        id, _ = self.edited()
        self.zen.get_draft(id).publish(quietly=True)
        record = self.record(metadata=self.template('Land cover of the Cerrado'))
        plan = record.plan(self.zen)
        self.assertEqual((plan.record, plan.metadata, plan.changes), ('published', False, False))

    def test_the_state_of_0_7_2_does_not_see_a_discarded_edit(self):
        id, before = self.edited()
        self.service.records[id].update(before)
        old = ('files', 'record', 'service', 'metadata', 'custom_fields', 'version')
        self.write_state({k: v for k, v in self.read_state().items() if k in old})
        record = self.record(metadata=self.template('Land cover of the Cerrado'))
        self.assertFalse(record.plan(self.zen).metadata)


class TestNewVersionThatStopped(StateTest):
    def test_it_goes_on_with_the_same_draft(self):
        for again in ('new_version', 'sync'):
            with self.subTest(again=again):
                self.setUp()
                self.published()
                self.service.failures.append(('POST', '/actions/files-import', 400))
                with self.assertRaises(InvenioRDMError):
                    self.record().new_version(self.zen, version='v2', quietly=True)
                id = self.record().record_id
                with self.assertRaisesRegex(ValueError, 'sync'):
                    self.record().publish(self.zen, quietly=True)
                if again == 'new_version':
                    self.record().new_version(self.zen, version='v2', quietly=True)
                before = len(self.service.sent('PUT', '/content'))
                self.record().sync(self.zen, quietly=True)
                self.assertEqual(len(self.service.sent('PUT', '/content')), before)
                self.assertEqual(self.record().record_id, id)
                published = self.record().publish(self.zen, quietly=True)
                self.assertEqual(published.metadata.version, 'v2')
                self.assertEqual(len(published.files), 2)


class TestRefusedFields(StateTest):
    """M9: metadata that the service refuses is not saved as sent."""

    def caught(self, function):
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter('always')
            function()
        return [str(warning.message) for warning in caught]

    def test_the_next_sync_sends_the_metadata_again_and_warns_again(self):
        record = self.record(metadata=Metadata(resource_type='dataset'))
        self.assertEqual(len(self.caught(lambda: record.sync(self.zen, quietly=True))), 1)
        again = self.record(metadata=Metadata(resource_type='dataset'))
        self.assertTrue(again.plan(self.zen).metadata)
        (message,) = self.caught(lambda: again.sync(self.zen, quietly=True))
        self.assertIn('metadata.title', message)

    def answer_with(self, **entry):
        route = self.service.route

        def with_entry(method, path, *args):
            status, data = route(method, path, *args)
            if method == 'PUT' and path.endswith('/draft'):
                data = {**data, 'errors': [*(data.get('errors') or []), entry]}
            return status, data

        self.service.route = with_entry

    def test_advice_of_the_service_does_not_stop_the_publish(self):
        for severity in ('info', 'warning'):
            with self.subTest(severity=severity), warnings.catch_warnings():
                self.setUp()
                warnings.simplefilter('ignore')
                self.answer_with(
                    field='metadata.rights', messages=['Add a license.'], severity=severity
                )
                self.record().sync(self.zen, quietly=True)
                self.assertFalse(self.record().plan(self.zen).changes)
                self.assertTrue(self.record().publish(self.zen, quietly=True).is_published)

    def test_publish_names_the_fields_that_the_service_refused(self):
        with warnings.catch_warnings():
            warnings.simplefilter('ignore')
            self.answer_with(field='metadata.rights', messages=['Bad.'], severity='error')
            self.record().sync(self.zen, quietly=True)
        with self.assertRaisesRegex(ValueError, 'metadata.rights: Bad.'):
            self.record().publish(self.zen, quietly=True)

    def test_a_fixed_metadata_is_sent_once_and_then_there_is_nothing_to_do(self):
        with warnings.catch_warnings():
            warnings.simplefilter('ignore')
            self.record(metadata=Metadata(resource_type='dataset')).sync(self.zen, quietly=True)
        record = self.record()
        self.assertEqual(self.caught(lambda: record.sync(self.zen, quietly=True)), [])
        self.assertFalse(self.record().plan(self.zen).metadata)

    def test_a_service_that_only_misses_the_files_does_not_make_it_send_again(self):
        record = self.record(files=FileSet(), metadata=self.plain())
        self.assertEqual(self.caught(lambda: record.sync(self.zen, quietly=True)), [])
        self.assertFalse(
            self.record(files=FileSet(), metadata=self.plain()).plan(self.zen).metadata
        )
