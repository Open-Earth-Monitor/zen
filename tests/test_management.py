import json
import os
import warnings

from tests.test_draft import ServiceTest
from zen import DatasetRecord, FileSet, Metadata, Person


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
