import os

from tests.test_draft import ServiceTest
from zen import DatasetCollection, FileSet, Metadata, Person


class CollectionTest(ServiceTest):
    def setUp(self):
        super().setUp()
        self.folder = os.path.join(self.dir, 'lc')
        for year in range(2000, 2004):
            self.path(f'lc_{year}.tif', f'year {year}'.encode())
        self.preview = self.path('preview.png', b'a figure')

    def files(self):
        return FileSet.from_template('lc_{year}.tif', root=self.dir).expand(
            year=list(range(2000, 2004))
        )

    def collection(self, **kwargs):
        kwargs.setdefault(
            'metadata',
            Metadata(
                resource_type='dataset',
                title='Land cover: {part}, {year_min} to {year_max}',
                publication_date='2024-01-01',
                creators=[Person('Silva, Ana')],
            ),
        )
        lc = DatasetCollection(self.folder, **kwargs)
        files = self.files()
        lc.add('Early years', files.filter(year=range(2000, 2002)), preview=self.preview)
        lc.add('Late years', files.filter(year=range(2002, 2004)), preview=self.preview)
        return lc

    def writes(self):
        return [r for r in self.service.requests if r['method'] not in ('GET', 'HEAD')]

    def published(self):
        lc = self.collection()
        lc.sync(self.zen, quietly=True)
        lc.publish(self.zen, quietly=True)
        return lc

    def related(self, record):
        draft = self.zen.get_record(record.record_id)
        return [
            (r['relation_type']['id'], r['identifier']) for r in draft.metadata.related_identifiers
        ]


class TestCollection(CollectionTest):
    def test_one_state_file_per_part_in_order(self):
        lc = self.collection()
        self.assertEqual(
            [os.path.basename(r.path) for r in lc.records], ['part_01.json', 'part_02.json']
        )
        self.assertEqual(lc.records[0].files.names, ['lc_2000.tif', 'lc_2001.tif', 'preview.png'])

    def test_plan_reads_only(self):
        plans = self.collection().plan(self.zen)
        self.assertEqual([plan.record for plan in plans], ['new', 'new'])
        self.assertIn('2 record(s), 6 file(s) to send', str(plans))
        self.assertEqual(self.writes(), [])
        self.assertFalse(os.path.exists(self.folder))

    def test_sync_fills_the_part_and_links_the_records_in_order(self):
        lc = self.collection()
        lc.sync(self.zen, quietly=True)
        first, second = lc.records
        draft = self.zen.get_draft(first.record_id)
        self.assertEqual(draft.metadata.title, 'Land cover: Early years, 2000 to 2001')
        self.assertEqual(
            self.zen.get_draft(second.record_id).metadata.title,
            'Land cover: Late years, 2002 to 2003',
        )
        self.assertIsNotNone(first.doi)
        self.assertEqual(self.related(first), [('iscontinuedby', second.doi)])
        self.assertEqual(self.related(second), [('continues', first.doi)])

    def test_parts_published_before_are_taken_by_their_ids(self):
        ids = [record.record_id for record in self.published().records]
        for name in os.listdir(self.folder):
            os.remove(os.path.join(self.folder, name))
        lc = DatasetCollection(self.folder, metadata=self.collection().metadata)
        files = self.files()
        lc.add('Early years', files.filter(year=range(2000, 2002)), self.preview, record=ids[0])
        lc.add('Late years', files.filter(year=range(2002, 2004)), self.preview, record=ids[1])
        plans = lc.plan(self.zen)
        self.assertEqual([plan.record for plan in plans], ['published', 'published'])
        self.assertEqual([plan.send for plan in plans], [[], []])

    def test_a_second_sync_sends_nothing(self):
        self.collection().sync(self.zen, quietly=True)
        before = len(self.writes())
        plans = self.collection().sync(self.zen, quietly=True)
        self.assertFalse(plans.changes)
        self.assertEqual(len(self.writes()), before)

    def test_publish_publishes_all_and_keeps_the_dois(self):
        lc = self.published()
        dois = [record.doi for record in lc.records]
        for record in lc.records:
            self.assertTrue(self.zen.get_record(record.record_id).is_published)
        self.assertFalse(self.collection().plan(self.zen).changes)
        self.assertEqual([r.doi for r in self.collection().records], dois)

    def test_publish_refuses_unsent_changes_and_publishes_nothing(self):
        lc = self.collection()
        lc.sync(self.zen, quietly=True)
        self.path('lc_2003.tif', b'changed')
        with self.assertRaisesRegex(ValueError, 'Run sync'):
            self.collection().publish(self.zen, quietly=True)
        self.assertFalse(self.zen.get_draft(lc.records[0].record_id).is_published)


class TestChecks(CollectionTest):
    def test_a_part_too_large_is_refused_before_anything_is_sent(self):
        with self.assertRaisesRegex(ValueError, r'Part 1 \(Early years\)'):
            self.collection(limit=20).sync(self.zen, quietly=True)
        self.assertEqual(self.writes(), [])

    def test_a_file_in_two_parts_is_refused(self):
        lc = DatasetCollection(self.folder)
        lc.add('A', self.files().filter(year=range(2000, 2002)))
        lc.add('B', self.files().filter(year=range(2001, 2003)))
        with self.assertRaisesRegex(ValueError, 'lc_2001.tif is in the parts 1 and 2'):
            lc.check()


class TestVersions(CollectionTest):
    def test_a_changed_file_stops_sync_of_all(self):
        self.published()
        self.path('lc_2003.tif', b'changed')
        before = len(self.writes())
        plans = self.collection().sync(self.zen, quietly=True)
        self.assertTrue(plans.blocked)
        self.assertEqual(len(self.writes()), before)

    def test_new_version_of_all_relinks_the_records(self):
        old = self.published()
        self.path('lc_2003.tif', b'changed')
        lc = self.collection()
        lc.new_version(self.zen, version='v2', quietly=True)
        plans = lc.sync(self.zen, quietly=True)
        self.assertEqual([plan.send for plan in plans], [[], ['lc_2003.tif']])
        first, second = lc.records
        self.assertNotEqual(first.record_id, old.records[0].record_id)
        self.assertEqual(self.related(first), [('iscontinuedby', second.doi)])
        self.assertEqual(self.zen.get_draft(second.record_id).metadata.version, 'v2')
        lc.publish(self.zen, quietly=True)
        self.assertFalse(self.collection().plan(self.zen).changes)

    def test_new_version_needs_all_published(self):
        lc = self.collection()
        lc.sync(self.zen, quietly=True)
        with self.assertRaisesRegex(ValueError, 'Only published'):
            lc.new_version(self.zen, quietly=True)
