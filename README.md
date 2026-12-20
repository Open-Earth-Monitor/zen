# zen

<img src="https://raw.githubusercontent.com/rolfsimoes/zen/main/docs/_images/zen-logo.png" alt="zen icon" align="right" height="80" />

[![PyPI](https://img.shields.io/pypi/v/zen-rdm)](https://pypi.org/project/zen-rdm/)
[![Python](https://img.shields.io/badge/python-3.11%2B-blue)](https://github.com/rolfsimoes/zen/blob/main/pyproject.toml)
[![License](https://img.shields.io/badge/license-MIT-green)](https://github.com/rolfsimoes/zen/blob/main/LICENSE)

Publish and fetch research data on [Zenodo](https://zenodo.org) from Python.

Zenodo keeps your dataset and gives it a DOI. zen does from a script what you would do on the
website: create the record, describe it, upload the files, publish, and make new versions. Large
files are checked after the upload and sent again when the connection fails. A dataset of thousands
of files, in many records, is kept in step with a few lines.

## Install

```bash
pip install zen-rdm
```

The package is `zen-rdm`; the code imports `zen`.

Times, tries and limits are options that you can change in a file. After the installation, run `python -m zen settings --create` once to make the file. See
[docs/settings.md](https://github.com/rolfsimoes/zen/blob/main/docs/settings.md).

Did you install zen from GitHub before? Run `pip uninstall zen` first. See
[docs/migrate.md](https://github.com/rolfsimoes/zen/blob/main/docs/migrate.md).

## Read a record

No account is needed to read what is public:

```python
from zen import Zenodo

record = Zenodo().get_record('4996812')
print(record.title)
print(record.doi)
```

```text
Data from: Understanding patterns of land-cover change in the Brazilian Cerrado from 2000 to 2015
10.5061/dryad.53h16
```

Download its files:

```python
for file in record.files:
    print(file.download())
```

```text
Espírito-Santo et al (2016) - DRYAD.xlsx
```

## Search

```python
page = Zenodo().search_records('cerrado land cover', size=3)
for hit in page['hits']['hits']:
    print(hit['id'], hit['metadata']['title'])
```

```text
4996812 Data from: Understanding patterns of land-cover change in the Brazilian Cerrado from 2000 to 2015
10035746 Data from: Geographic Object-Based Image Analysis Framework for Mapping Vegetation ...
18778918 Field Observations of Agricultural Water Infrastructure and Crop Types ...
```

## Publish a dataset

Try it first on the [sandbox](https://sandbox.zenodo.org), a Zenodo for tests. Create a token there
in *Applications > Personal access tokens*, with the scopes `deposit:write` and `deposit:actions`, and
keep it in the variable `ZENODO_TOKEN`.

```python
import os
from zen import Metadata, Person, Zenodo

zen = Zenodo(url=Zenodo.sandbox_url, token=os.environ['ZENODO_TOKEN'])

draft = zen.load_or_create_draft('draft.json')
draft.metadata = Metadata(
    resource_type='dataset',
    title='Land cover of my region',
    publication_date='2026-12-17',
    creators=[Person('Silva, Ana', orcid='0000-0002-1825-0097')],
    rights=['cc-by-4.0'],
)
draft.update()
draft.upload_file('land_cover.tif')

print(draft.links['self_html'])
```

The draft is private until you publish it. Review it on the website, then:

```python
draft.publish()
```

Run the script again and it goes on with the same draft, saved in `draft.json`. A file already there
is not sent again. When it works, go to the real Zenodo: change `Zenodo.sandbox_url` to `Zenodo.url`,
use a token made at https://zenodo.org, and another file in place of `draft.json`, which is of the
sandbox.

Each field of `Metadata` is documented: `help(Metadata.creators)` says what it takes. The values of
a field such as `resource_type` or `rights` come from the vocabularies of Zenodo:

```python
from zen import vocabulary

for license in vocabulary('licenses', q='creative commons attribution 4.0')[:2]:
    print(license['id'])
```

```text
cc-by-4.0
cc-by-nc-4.0
```

## A new version

A new version starts without `publication_date` and `version`, so set both:

```python
record = zen.get_record('123456')
draft = record.new_version()
draft.import_files()               # the files of the version before
draft.metadata.publication_date = '2027-01-15'
draft.metadata.version = 'v2'
draft.update()
draft.upload_file('land_cover.tif')
draft.publish()
```

Both versions share one DOI that points to the latest.

## A large dataset

When the files are many, name them by a template. Each part of the name becomes a value, for the
metadata and to choose files:

```python
from zen import DatasetRecord, FileSet, Metadata, Person

files = FileSet.from_template('lc_{year}.tif', root='maps/')
files.expand(year=list(range(2000, 2021)))
lc = DatasetRecord('lc.json', files, Metadata(
    resource_type='dataset',
    title='Land cover of my region, {year_min} to {year_max}',
    publication_date='2026-12-17',
    creators=[Person('Silva, Ana')],
))
print(lc.plan(zen))     # what would change, without changing anything
lc.sync(zen)            # create the draft, send the metadata and the files
lc.publish(zen)         # after your review on the website
```

`lc.json` keeps the record and the checksums. Change a file and run it again: `sync` sends only what
changed. It never publishes, and on a published record it asks for `lc.new_version(zen)` first.

When the service limits the requests, zen says so in the log, waits the time that the service tells
and goes on.

A record holds up to 50 GB on Zenodo. A larger dataset goes in parts, one record each, linked in
order:

```python
from zen import DatasetCollection

lc = DatasetCollection('lc/', metadata=Metadata(
    resource_type='dataset',
    title='Land cover of my region: {part}, {year_min} to {year_max}',
    publication_date='2026-12-17',
    creators=[Person('Silva, Ana')],
))
for first in range(2000, 2021, 5):
    lc.add('Yearly maps', files.filter(year=range(first, first + 5)))
print(lc.plan(zen))
lc.sync(zen)
lc.publish(zen)
```

Each record "continues" the one before. `sync` checks first that each part fits and that no file is
in two parts.

## Other services

Any service that runs [InvenioRDM](https://inveniordm.docs.cern.ch/), as Zenodo does, works the same
way:

```python
from zen import InvenioRDM

rdm = InvenioRDM('https://rdm.example.org', token=os.environ['RDM_TOKEN'])
draft = rdm.create_draft()
```

## More

- [examples/draft.py](https://github.com/rolfsimoes/zen/blob/main/examples/draft.py): a complete
  script that stops before publishing.
- Notebooks in [examples/](https://github.com/rolfsimoes/zen/tree/main/examples): `basics.ipynb`
  (search and publish), `files.ipynb` (files and datasets in parts), `licenses.ipynb` (licenses) and
  `new_version.ipynb` (new versions).
- [docs/settings.md](https://github.com/rolfsimoes/zen/blob/main/docs/settings.md): the options of
  zen, such as times, tries and limits, and the file that sets them.
- [docs/migrate.md](https://github.com/rolfsimoes/zen/blob/main/docs/migrate.md): from the old API to
  this one, case by case.
- [docs/old-api.md](https://github.com/rolfsimoes/zen/blob/main/docs/old-api.md): the old deposition
  API, which still works.
- [docs/design-0.7.md](https://github.com/rolfsimoes/zen/blob/main/docs/design-0.7.md): how zen is
  built, in three layers.
- [CONTRIBUTING.md](https://github.com/rolfsimoes/zen/blob/main/CONTRIBUTING.md): report a problem or
  propose a change.

## License and funding

zen began in [Open-Earth-Monitor/zen](https://github.com/Open-Earth-Monitor/zen), at the OpenGeoHub
Foundation. Since 2026 its author maintains it as a volunteer.

MIT, © OpenGeoHub Foundation, 2023-2025, and Rolf Simoes, 2026. The work at the foundation was funded
by the European Commission through
[Open-Earth-Monitor](https://earthmonitor.org/) ([101059548](https://cordis.europa.eu/project/id/101059548))
and [AI4SoilHealth](https://ai4soilhealth.eu/) ([101086179](https://cordis.europa.eu/project/id/101086179)).
