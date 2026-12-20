import os

from tests.test_draft import ServiceTest
from zen import DatasetCollection, FileSet, InvenioRDMError, Metadata, Person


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


class TestPreview(CollectionTest):
    """M10: a preview with the name of a file of the part."""

    def other_file(self):
        folder = os.path.join(self.dir, 'other')
        os.makedirs(folder)
        path = os.path.join(folder, 'lc_2000.tif')
        with open(path, 'wb') as file:
            file.write(b'another file with the same name')
        return path

    def test_a_preview_with_the_name_of_a_file_and_another_source_is_refused(self):
        lc = DatasetCollection(self.folder)
        files = self.files().filter(year=range(2000, 2002))
        with self.assertRaisesRegex(ValueError, 'lc_2000.tif'):
            lc.add('Early years', files, preview=self.other_file())

    def test_a_preview_with_the_same_source_is_the_file_of_the_part_and_is_sent_once(self):
        lc = self.collection()
        lc = DatasetCollection(self.folder, metadata=lc.metadata)
        files = self.files().filter(year=range(2000, 2002))
        record = lc.add('Early years', files, preview=os.path.join(self.dir, 'lc_2000.tif'))
        self.assertEqual(record.files.names, ['lc_2000.tif', 'lc_2001.tif'])
        lc.sync(self.zen, quietly=True)
        self.assertEqual(len(self.service.sent('PUT', '/lc_2000.tif/content')), 1)

    def test_the_file_of_the_part_that_is_the_preview_is_not_taken_for_another_one(self):
        lc = DatasetCollection(self.folder)
        files = self.files()
        lc.add(
            'A', files.filter(year=range(2000, 2002)), preview=os.path.join(self.dir, 'lc_2000.tif')
        )
        lc.add('B', files.filter(year=range(2001, 2003)))
        with self.assertRaisesRegex(ValueError, 'lc_2001.tif is in the parts 1 and 2'):
            lc.check()


class TestPlaceholdersOfFiles(CollectionTest):
    """M11: the placeholders of the files are computed when the metadata is made."""

    @staticmethod
    def later(path):
        return {'name': 'lc_2005.tif', 'source': path, 'properties': {'year': 2005}}

    def test_a_file_added_later_to_a_part_counts(self):
        lc = self.collection()
        path = self.path('lc_2005.tif', b'a later map')
        lc.records[0].files.add([self.later(path)])
        lc.sync(self.zen, quietly=True)
        draft = self.zen.get_draft(lc.records[0].record_id)
        self.assertEqual(draft.metadata.title, 'Land cover: Early years, 2000 to 2005')

    def test_the_plan_sees_a_file_added_later(self):
        lc = self.collection()
        lc.sync(self.zen, quietly=True)
        path = self.path('lc_2005.tif', b'a later map')
        lc = self.collection()
        lc.records[0].files.add([self.later(path)])
        plans = lc.plan(self.zen)
        self.assertEqual((plans[0].metadata, plans[0].send), (True, ['lc_2005.tif']))
        self.assertEqual((plans[1].metadata, plans[1].send), (False, []))

    def test_the_values_of_the_collection_win(self):
        lc = self.collection(values={'year_max': 'the last'})
        lc.sync(self.zen, quietly=True)
        draft = self.zen.get_draft(lc.records[0].record_id)
        self.assertEqual(draft.metadata.title, 'Land cover: Early years, 2000 to the last')

    def test_the_values_of_the_part_win(self):
        lc = DatasetCollection(self.folder, metadata=self.collection().metadata)
        files = self.files().filter(year=range(2000, 2002))
        lc.add('Early years', files, values={'year_max': 'the end'})
        lc.sync(self.zen, quietly=True)
        draft = self.zen.get_draft(lc.records[0].record_id)
        self.assertEqual(draft.metadata.title, 'Land cover: Early years, 2000 to the end')


class TestLostPart(CollectionTest):
    """M6: the link to a part that left goes away."""

    def test_the_link_to_the_last_part_goes_away_when_the_part_is_gone(self):
        old = self.published()
        first = old.records[0]
        self.assertEqual(self.related(first), [('iscontinuedby', old.records[1].doi)])
        lc = DatasetCollection(self.folder, metadata=self.collection().metadata)
        lc.add('Early years', self.files().filter(year=range(2000, 2002)), preview=self.preview)
        plans = lc.sync(self.zen, quietly=True)
        self.assertEqual((plans[0].record, plans[0].metadata), ('published', True))
        draft = self.zen.get_draft(lc.records[0].record_id)
        self.assertEqual([r['relation_type']['id'] for r in draft.metadata.related_identifiers], [])


class TestNewVersionAgain(CollectionTest):
    """M12: a new_version() that failed in the middle can be run again."""

    def versions(self, record_id):
        return self.service.sent('POST', f'/{record_id}/versions')

    def test_a_run_that_failed_in_the_second_part_goes_on_with_it(self):
        old = self.published()
        ids = [record.record_id for record in old.records]
        self.service.failures.append(('POST', f'/{ids[1]}/versions', 400))
        first = self.collection()
        with self.assertRaises(InvenioRDMError):
            first.new_version(self.zen, version='v2', quietly=True)
        draft_of_first = first.records[0].record_id
        self.assertNotEqual(draft_of_first, ids[0])
        again = self.collection()
        again.new_version(self.zen, version='v2', quietly=True)
        self.assertEqual(again.records[0].record_id, draft_of_first)
        self.assertNotEqual(again.records[1].record_id, ids[1])
        self.assertEqual(len(self.versions(ids[0])), 1)
        plans = again.sync(self.zen, quietly=True)
        self.assertEqual([plan.record for plan in plans], ['draft', 'draft'])
        again.publish(self.zen, quietly=True)
        for record in again.records:
            published = self.zen.get_record(record.record_id)
            self.assertEqual(published.metadata.version, 'v2')
        self.assertFalse(self.collection().plan(self.zen).changes)

    def test_with_no_part_left_to_do_it_raises(self):
        self.published()
        lc = self.collection()
        lc.new_version(self.zen, version='v2', quietly=True)
        before = len(self.writes())
        with self.assertRaisesRegex(ValueError, 'Only published'):
            self.collection().new_version(self.zen, version='v2', quietly=True)
        self.assertEqual(len(self.writes()), before)

    def test_a_draft_that_is_not_a_new_version_still_raises_before_anything_is_done(self):
        lc = self.collection()
        lc.sync(self.zen, quietly=True)
        lc.records[0].publish(self.zen, quietly=True)
        with self.assertRaisesRegex(ValueError, 'Only published'):
            self.collection().new_version(self.zen, quietly=True)
        self.assertEqual(self.service.sent('POST', '/versions'), [])

    def test_a_new_part_still_raises_before_anything_is_done(self):
        self.published()
        lc = self.collection()
        extra = FileSet([self.path('lc_2010.tif', b'a new part')], template='lc_{year}.tif')
        lc.add('Extra', extra)
        with self.assertRaisesRegex(ValueError, 'Only published'):
            lc.new_version(self.zen, quietly=True)
        self.assertEqual(self.service.sent('POST', '/versions'), [])

    def test_an_open_edit_still_raises_before_anything_is_done(self):
        self.published()
        lc = DatasetCollection(
            self.folder,
            metadata=Metadata(
                resource_type='dataset',
                title='Another title: {part}',
                publication_date='2024-01-01',
                creators=[Person('Silva, Ana')],
            ),
        )
        files = self.files()
        lc.add('Early years', files.filter(year=range(2000, 2002)), preview=self.preview)
        lc.add('Late years', files.filter(year=range(2002, 2004)), preview=self.preview)
        lc.sync(self.zen, quietly=True)
        self.assertEqual([plan.record for plan in lc.plan(self.zen)], ['editing', 'editing'])
        with self.assertRaisesRegex(ValueError, 'Only published'):
            lc.new_version(self.zen, quietly=True)
        self.assertEqual(self.service.sent('POST', '/versions'), [])
