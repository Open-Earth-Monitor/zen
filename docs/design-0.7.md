# zen 0.7.0: three layers

This is the design of 0.7.0, as released.

zen was made to publish large datasets: hundreds of files, named by a convention, in many records
that each make sense alone and link to the others. You describe the dataset once. zen knows what is
already on Zenodo, and sends only what is missing or changed. That calm is the point of the name.

zen 0.6 brought drafts, the API that Zenodo runs now, but only at the lowest layer. 0.7.0 rebuilds
the layers above on drafts. Each layer uses the one below, and each can be used alone:

| Layer | For | Objects |
|---|---|---|
| 3. Management | a record and its files, or many records | `DatasetRecord`, `DatasetCollection` |
| 2. Description | files and metadata, from templates | `FileSet`, `Metadata`, `Person`, `Organization`, placeholders |
| 1. Client | one record at a time | `Zenodo`, `InvenioRDM`, `Draft`, `Record` |

The README shows layer 1 and then layer 3. Layer 2 is what layer 3 is made of.

## Layer 1: client

As in 0.6: create a draft, update it, upload a file with a check, publish, make a new version. New:
`draft.import_files()`, to bring the files of the version before. Two fixes: a read is tried again
after a server failure, as an upload is; and a file name with accents is found however Zenodo
normalized it.

## Layer 2: description

### Files from a naming convention

The name of a file says what it holds. A template reads that, and makes the names:

```python
from zen import FileSet

OEMC = '{var}_{procedure}_{stat}_1km_s_{start}_{end}_go_epsg.4326_v20230619.tif'

monthly = FileSet.from_template(OEMC, root='wv/')
monthly.expand(var='wv', procedure='mcd19a2v061.seasconv')
monthly.expand(stat=['m', 'sd'])
monthly.expand(start=starts, end=ends)      # values given together go together
print(len(monthly), monthly.size)
print(monthly.summary())                     # {'start_min': '20000101', 'end_max': '20221231', ...}
part = monthly.filter(start=('20000101', '20021231'))
```

- `expand` works as before: values given in one call go together; calls in sequence combine.
  `merge` joins two sets.
- Each file keeps its values as properties. `filter` selects by them, with a value, a list, a range
  or a function.
- `summary` gives the values for the placeholders of the metadata.
- A file can be local or at a URL. One at a URL is downloaded just before its upload.

`FileSet` takes the place of `LocalFiles`, without the tie to a deposition, and `SourceFile` the
place of `LocalFile`. `LocalFiles` stays for the old API. `FileSet.from_file` reads the
`dataset.json` of `LocalFiles`.

### Documented metadata

Each field is a property whose help says its keys and values, from the InvenioRDM schema and the
Zenodo code in `reference/`. A test compares them, so a field that Zenodo adds shows up when the
files are downloaded again.

```python
from zen import Metadata, Person, Organization

meta = Metadata(resource_type='dataset', title='Land cover of the Cerrado')
meta.creators.add('Silva, Ana', orcid='0000-0002-1825-0097', affiliation='OpenGeoHub')
meta.creators = [Person('Silva, Ana', orcid='0000-0002-1825-0097'), Organization('OpenGeoHub')]
meta.rights.add('cc-by-4.0')
help(meta.creators)
```

`creators` is the container; `Person` and `Organization` are what goes in it. Both ways give the same
metadata. The fields that only Zenodo has (journal, meeting, imprint, thesis, software) are in
`meta.custom_fields`. `zen.vocabulary('resourcetypes')` asks Zenodo for the values of a field.

`Metadata` is still a dict, so `draft.metadata['title'] = ...` from 0.6 keeps working.

### Placeholders

`{name}` in a text, and `Placeholder('name')` for a value of any type. `render` fills them, and fails
before anything is sent when one has no value:

```python
template = Metadata(title='Water vapor ({start_min}-{end_max})')
template.render(part.summary())
```

## Layer 3: dataset records and collections

A `DatasetRecord` is one record and its files: a `FileSet` (your base, local files or URLs) joined to the
record on Zenodo, draft or published. It keeps both in its own state file, as `LocalFiles` kept
`localfiles` and `zenodo` in `dataset.json`.

A `DatasetCollection` is many dataset records in order, run in a few lines. It adds nothing of its own: it calls the
records below it, and each keeps its own file. When the collection is in your way, use the records.

### A dataset record

```python
from zen import FileSet, Metadata, Person, DatasetRecord, Zenodo

zen = Zenodo(url=Zenodo.sandbox_url, token=token)
files = FileSet.from_template('lc_{year}.tif', root='maps/')
files.expand(year=range(2000, 2021))

lc = DatasetRecord('lc.json', files, metadata=Metadata(
    resource_type='dataset',
    title='Land cover of the Cerrado, {year_min} to {year_max}',
    publication_date='2026-12-17',
    creators=[Person('Silva, Ana')],
))
lc.plan(zen)       # what would change, without changing anything
lc.sync(zen)       # create the draft or open it, send the metadata and the changed files
lc.publish(zen)    # after your review on the website
```

### A collection

The water vapor dataset of 2023, published in 11 records
([10.5281/zenodo.8226282](https://doi.org/10.5281/zenodo.8226282) and the ten after it), written as a
collection:

```python
from zen import DatasetCollection, Metadata, Person, Zenodo

wv = DatasetCollection(
    'wv/',      # one state file per record in this folder
    metadata=Metadata(
        resource_type='dataset',
        publication_date='2026-12-17',
        creators=[Person('Silva, Ana')],
        title='Monthly aggregated Water Vapor MODIS MCD19A2 (1 km): {part} ({start_min}-{end_max})',
        description=open('wv/description.html').read(),
        dates=[{'date': '2000/2022', 'type': {'id': 'collected'}}],
    ),
)
wv.add('Long-term data', long_term, preview='wv/preview_long-term.png')
for first in range(2000, 2023, 3):
    years = (f'{first}0101', f'{first + 2}1231')
    wv.add('Monthly time-series', monthly.filter(start=years), preview='wv/preview_monthly.png')
for years in (('20000101', '20111231'), ('20120101', '20221231')):
    wv.add('Yearly time-series', yearly.filter(start=years), preview='wv/preview_yearly.png')

zen = Zenodo(url=Zenodo.sandbox_url, token=token)
wv.plan(zen)
wv.sync(zen)
wv.publish(zen)     # after your review
```

`monthly` is the set of files above; `long_term` and `yearly` are made the same way.

`plan` says what `sync` would do, part by part. With the sizes of those records:

```text
wv/part_01.json: new record, metadata, 97 file(s) to send, 25.8 GB
wv/part_02.json: new record, metadata, 252 file(s) to send, 48.1 GB
...
wv/part_11.json: new record, metadata, 89 file(s) to send, 25.2 GB
11 record(s), 2221 file(s) to send, 452.3 GB.
```

On top of what each dataset record does, the collection:

- links the records in order: each one "continues" the one before and "is continued by" the next,
  by DOIs reserved before publishing (`DatasetRecord.reserve_doi`);
- checks, before anything is sent, that each part fits in a record (50 GB on Zenodo) and that no file
  is in two parts, and says which part does not. The limit of 100 files is only for the form of the
  website: the API takes more, and those records have about 250;
- runs `new_version`, `sync` and `publish` on all the records.

The parts are chosen by you: each one a unit that can be explained, as "2000 to 2002", never a cut
by size.

### What sync does, by the state of the record

`sync` never publishes, and never makes a new version on its own: both are visible to whoever uses
the DOI. It stops for your review.

| What changed | Record | What `sync` does |
|---|---|---|
| nothing | any | nothing |
| anything | draft, not yet published | sends it |
| only the metadata (a typo, more detail) | published | opens it for editing and sends the metadata; no new version |
| files (a thumbnail forgotten, a map made again) | published | stops, and says that a new version is needed |

```python
wv.new_version(zen, version='v20240619')     # a new version of every record, with the files before
wv.sync(zen)                                  # only what changed is sent
wv.publish(zen)
```

### The state file

The state file of a dataset record is a small database. For each file it keeps one checksum, with the
size and the date of the file. It also keeps what the service answered about the record, and the last
metadata sent. Each time, `sync` asks the service for the record and its files, and compares their
checksums with the ones of the state. So it knows what is new, what changed, what was removed, and
what is already there.

This covers what happens while a dataset is made:

- **A file changes in the middle of a sync.** Someone finds a problem, the file is made again. If it
  was already sent, the next `sync` sees the new checksum and sends it again. If it changes during its
  upload, the check after the upload fails. The next try reads the size, the date and the checksum of
  the file again, warns that it changed, and sends the new content. If it changes in each try, the
  sync stops with an error. Run it again when the file is ready.
- **A file leaves the dataset.** `plan` shows it, and `sync` removes it from the draft.
- **A new version.** Zenodo starts a new version without files. `new_version` brings the files of the
  version before (the action `files-import`, the same that the website uses), so `sync` sends only the
  files that changed, and removes the ones that left.
- **A sync that stops.** The file is saved after each upload, so the next run goes on from there.

If the state file is lost, give the id of the record:
`DatasetRecord('lc.json', files, metadata, record='<id>')`. The files already there are not sent
again. Without the id, `sync` makes a new record.

## The old API

Everything old keeps working. Its first use in a session gives a `DeprecationWarning` that names the
new way and links `docs/migrate.md`. Nothing is removed in 0.7.0; a removal comes only after the
warning has been in at least one release, and is told in the notes.

| Old | New |
|---|---|
| `zen.depositions.create()` | `zen.create_draft()` |
| `zen.metadata.Dataset(...)` | `Metadata(resource_type='dataset', ...)` |
| `dep.update(replacements=...)` | `draft.metadata = template.render(...)` |
| `LocalFiles(...)`, `ds.set_deposition(api=zen)`, `ds.upload()` | `DatasetRecord('ds.json', files)`, `ds.sync(zen)` |
| many depositions linked by hand | `DatasetCollection`, `sync` |

`docs/migrate.md` shows each case before and after, with the metadata fields that changed name (from
the mapping that Zenodo itself uses, in `reference/zenodo-rdm/`). `docs/old-api.md` stays, with a note
at the top that points to it.

## reference/

The schemas and the Zenodo code that zen follows, each from a fixed commit, and the vocabularies of
the day. `make reference` downloads them again. They stay in the repository, out of the package.

## Decided

- Names: `DatasetRecord` (a record and its local base) and `DatasetCollection` (many dataset records). `Dataset` alone is
  left out, since `zen.metadata.Dataset` of the old API has it.
- One state file per dataset record, as before; the collection keeps them in one folder.
- `sync` stops for a review. `publish` and `new_version` are always asked for.
- `creators` (the container) and `Person` / `Organization` (the content): both ways.
- Links in sequence by default.
