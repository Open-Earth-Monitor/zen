# From the old API to zen 0.7

The old API still works. On first use in a session, each part of it gives a `DeprecationWarning`
that names the new way. Nothing is removed in 0.7.

| Old | New |
|---|---|
| `zen.depositions.create()` | `zen.create_draft()` |
| `zen.metadata.Dataset(...)` | `Metadata(resource_type='dataset', ...)` |
| `dep.update(replacements=...)` | `draft.metadata = template.render(...)` |
| `LocalFiles(...)`, `ds.set_deposition(api=zen)`, `ds.upload()` | `DatasetRecord('ds.json', files)`, `ds.sync(zen)` |
| many depositions linked by hand | `DatasetCollection`, `sync` |
| `zen.licenses` | `zen.vocabulary('licenses')` |

## The package is now zen-rdm

Since 0.7.2, zen is on PyPI, as `zen-rdm`. The import is still `zen`.

If you installed zen from GitHub, uninstall it first and then install the new package, in this
order, because both packages own the folder `zen/`:

```bash
pip uninstall zen
pip install zen-rdm
```

If you did it in the other order and `import zen` fails, repair it:

```bash
pip install --force-reinstall --no-deps zen-rdm
```

A requirement `zen @ git+https://...` becomes `zen-rdm`: from 0.7.2 on, pip refuses the old name. A
pin to v0.7.1 or older still works.

## A record

Before:

```python
dep = zen.depositions.create()
dep.metadata.title = 'My dataset'
dep.metadata.creators.add('Silva, Ana')
dep.update()
dep.files.create('data.csv')
```

After:

```python
from zen import Metadata, Person

draft = zen.create_draft()
draft.metadata = Metadata(
    resource_type='dataset',
    title='My dataset',
    publication_date='2026-12-17',
    creators=[Person('Silva, Ana')],
)
draft.update()
draft.upload_file('data.csv')
```

## A template

Before:

```python
from zen import LocalFiles
from zen.metadata import Dataset

ds = LocalFiles.from_template('maps/lc_{year}.tif')
ds.expand(year=list(range(2000, 2021)))
meta = Dataset(title='Land cover, {year_min} to {year_max}')
dep.update(metadata=meta, replacements=ds.summary())
```

After:

```python
from zen import FileSet, Metadata, Person

files = FileSet.from_template('lc_{year}.tif', root='maps/')
files.expand(year=list(range(2000, 2021)))
template = Metadata(
    resource_type='dataset',
    title='Land cover, {year_min} to {year_max}',
    publication_date='2026-12-17',
    creators=[Person('Silva, Ana')],
)
draft.metadata = template.render(files.summary())
draft.update()
```

## A local dataset

Before:

```python
from zen import LocalFiles

ds = LocalFiles.from_template('maps/lc_{year}.tif', dataset_path='dataset.json')
ds.expand(year=list(range(2000, 2021)))
ds.set_deposition(api=zen, create_if_not_exists=True)
ds.save()
ds.upload()
```

After:

```python
from zen import DatasetRecord

lc = DatasetRecord('dataset.json', files, template)
print(lc.plan(zen))
lc.sync(zen)
lc.publish(zen)     # after your review
```

`DatasetRecord` reads the `dataset.json` of `LocalFiles`. It keeps the record and the checksums,
so nothing is sent again. The first `sync()` rewrites the file in the new format, so keep a copy if
an old script still uses it.

## Records published before

Give the ids. Each part is matched to its record, and the first `sync()` sends the metadata of the
template as an edit, with no new version:

```python
from zen import DatasetCollection

wv = DatasetCollection('wv/', metadata=template)
wv.add('Maps 2000 to 2010', files.filter(year=range(2000, 2011)), record='8226282')
wv.add('Maps 2011 to 2020', files.filter(year=range(2011, 2021)), record='8226283')
print(wv.plan(zen))
```

## A draft made with 0.7.0

In 0.7.0 a draft could lose its publisher, and `publish()` was then refused. For such a draft, set
`draft.metadata.publisher = 'Zenodo'`, call `draft.update()`, and publish again.

## What changed in 0.8.0

Versions 0.7.2 and older can lose or replace files with no warning, so update. Scripts need no change, but for these cases:

- zen needs Python 3.11 or later.
- The times, the number of tries and the limits are options in a file that you can change. See [settings.md](https://github.com/rolfsimoes/zen/blob/main/docs/settings.md).
- Every request has a limit of time now, from the options. Before, the old API and the downloads from other addresses had none, so a service that did not answer stopped a script for ever.
- `zen.http.max_waits` and `zen.http.max_wait` are gone. Use the options `rate_limit.max_waits` and `rate_limit.max_wait`.
- The arguments and the attributes of the client, such as `max_retries`, `limit`, `timeout` and `read_tries`, still win. With no value given, they are now `None`, which means the option, so a script that reads them gets `None`. `client.timeout = None` was no limit of time: write `(None, None)` for it.
- A `DatasetRecord` with an empty `FileSet` raises an error when the record has files. Before, `sync()` removed them all. With no `files` at all, the files of the record are not touched.
- `draft.publish()` raises an error when the draft has changes that were not sent. Call `draft.update()` first, or `draft.refresh()` to leave them.
- `DatasetRecord.publish()` raises an error while the service refuses a field of the metadata, and names the field.
- `new_version()` with no `version` uses the one of the metadata, and not the one given to the `new_version()` before.
- A field that left the metadata of a `DatasetRecord` is removed from the record. The publisher stays.
- An embargo date alone means an active embargo.
- `draft.upload_file()` and the old API give a file at a URL its real name: a link `.../files/a.tif/content` is `a.tif`. Before, it was `content`.
- In the old API, a file takes its exact name, also with `?`, `#` or `%` in it, so do not encode the name yourself. The `filename` that you give to a file is the name used, also for a local file.
- In the old API, `ds.upload()` raises an error when two files would take the same name, or when a `filename` has a folder in it, such as `a/x.tif`. Before, one file could replace another.
- A file at a URL whose server gives no date and no ETag is downloaded again to see if it changed, once or more in each `plan()`, `sync()`, `upload()` and `publish()`. Before, a change that the server did not tell was not seen. A server that gives an ETag and no date costs one download, the first time.
- In the old API, the publication type `thesis` is sent as `dissertation`, its name in the vocabulary of Zenodo, and is read back so.
- On Windows, a `:` in the name of a downloaded file becomes `%3A`.
- `FileSet.from_template()` with a URL, an absolute path or a template that starts with `./` or `../`, and no `root`, gives the last part as the name of the file. Before, the name was the whole text. For a record made that way, give each file the name that it has there: `FileSet([{'name': '/data/lc_2000.tif', 'source': '/data/lc_2000.tif'}])`. When only the folder has a placeholder, the files would have one name, and it raises an error.
- A file that is protected from writing, also a state file, is not replaced: it raises an error. Run `chmod u+w` on it.
- A download raises an error, and saves nothing, when the size or the checksum is not the one of the record.
- A preview with the name of another file of the part raises an error.
- `filter()` with numbers compares as numbers: `part=(2, 10)` finds 2 to 10, also in names read from files. `summary()` does the same, so a title such as `Tiles {part_min} to {part_max}` can change.

Some files change their names, as said above. In a draft begun with 0.7.2 or older, the file with the old name, such as `content`, stays beside the new one. Look at the draft, and delete the old file before you publish. `DatasetRecord.sync()` removes it by itself.

## The token of the old API

Since 0.7.1, the old API sends the token only in the header. Scripts need no change.

## The titles of a vocabulary

Since 0.7.1, the entries of `vocabulary()` have `title`, a dict with the text in each language, as in
`entry['title']['en']`. In 0.7.0 they had `title_l10n`, a text in one language.

## Metadata fields

Zenodo maps the old fields to the new ones as in `reference/zenodo-rdm/legacy-deserializers-*.py`:

| Old | New |
|---|---|
| `upload_type`, `publication_type`, `image_type` | `resource_type`, such as `'publication-article'` |
| `creators`: `name`, `orcid`, `gnd`, `affiliation` | `creators.add(Person(name, orcid=..., affiliation=...))` |
| `keywords` | `subjects` |
| `license` | `rights` |
| `grants` | `funding` |
| `imprint_publisher` | `publisher` |
| `notes`, `method` | `additional_descriptions` |
| `thesis_supervisors` | `contributors`, with the role `'supervisor'` |
| `language` | `languages` |
| `related_identifiers` with `isAlternateIdentifier` | `identifiers` |
| `locations`: `lat`, `lon`, `place` | `locations.add(place=..., lat=..., lon=...)` |
| `dates`: `start`, `end` | `dates.add('2000-01-01/2022-12-31', 'collected')` |
| `journal_*`, `conference_*`, `imprint_*`, `partof_*` | `custom_fields.journal`, `meeting`, `imprint` |
| `access_right`, `embargo_date` | the access of the draft: `access_public()`, `access_restricted()` |
