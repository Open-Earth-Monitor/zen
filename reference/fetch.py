"""Downloads the reference files of zen again: the metadata schemas of InvenioRDM and of the old
Zenodo API, the code where Zenodo defines its own fields, and the vocabularies of Zenodo.

The GitHub files come from the commits below. Change a commit to follow a newer version, run
`make reference`, and read the diff. The vocabularies are always the current ones.
"""

import json
import os
import sys
import time
import urllib.request

RDM_RECORDS = 'fbb47ca55ad6b0cbc292e9f1a9dea3a50c09a1fe'  # inveniosoftware/invenio-rdm-records
ZENODO_RDM = 'bd21a9693c3d6a9c27c79aea7c186d9aaa3b82f5'  # zenodo/zenodo-rdm
ZENODO_LEGACY = '2d0bd3527dcb851613a00391d674be1d004c9459'  # zenodo/zenodo

RAW = 'https://raw.githubusercontent.com'
RDM = f'{RAW}/inveniosoftware/invenio-rdm-records/{RDM_RECORDS}/invenio_rdm_records'
SCHEMAS = f'{RDM}/records/jsonschemas'
CONTRIB = f'{RDM}/contrib'
SITE = f'{RAW}/zenodo/zenodo-rdm/{ZENODO_RDM}/site/zenodo_rdm'
LEGACY = f'{RAW}/zenodo/zenodo/{ZENODO_LEGACY}/zenodo/modules/deposit/jsonschemas/deposits/records'

FILES = {
    'rdm-record-v6.0.0.json': f'{SCHEMAS}/records/record-v6.0.0.json',
    'rdm-definitions-v2.0.0.json': f'{SCHEMAS}/records/definitions-v2.0.0.json',
    'rdm-parent-v3.0.0.json': f'{SCHEMAS}/records/parent-v3.0.0.json',
    'zenodo-legacyrecord.json': f'{LEGACY}/legacyrecord.json',
    'zenodo-rdm/custom_fields-__init__.py': f'{SITE}/custom_fields/__init__.py',
    'zenodo-rdm/custom_fields-domain_fields.py': f'{SITE}/custom_fields/domain_fields.py',
    'zenodo-rdm/custom_fields-legacy.py': f'{SITE}/custom_fields/legacy.py',
    'zenodo-rdm/custom_fields-publishing.py': f'{SITE}/custom_fields/publishing.py',
    'zenodo-rdm/legacy-deserializers-schemas.py': f'{SITE}/legacy/deserializers/schemas.py',
    'zenodo-rdm/legacy-deserializers-metadata.py': f'{SITE}/legacy/deserializers/metadata.py',
    **{
        f'rdm-contrib/{name}.py': f'{CONTRIB}/{name}/custom_fields.py'
        for name in ('codemeta', 'imprint', 'journal', 'meeting', 'thesis')
    },
}

# Zenodo answers 500 to a page of more than 25 entries, so the pages are small.
VOCABULARIES = [
    'resourcetypes',
    'creatorsroles',
    'contributorsroles',
    'relationtypes',
    'datetypes',
    'descriptiontypes',
    'titletypes',
]
ZENODO = 'https://zenodo.org/api/vocabularies'


def get(url: str) -> bytes:
    for attempt in range(5):
        try:
            with urllib.request.urlopen(url, timeout=60) as response:
                return response.read()
        except OSError as error:
            client_error = 400 <= getattr(error, 'code', 0) < 500
            if attempt == 4 or client_error:
                raise SystemExit(f'Could not download {url}: {error}') from error
            time.sleep(10)
    raise AssertionError


def vocabulary(name: str) -> list[dict]:
    entries, url = [], f'{ZENODO}/{name}?size=25'
    while url:
        page = json.loads(get(url))
        for hit in page['hits']['hits']:
            entries.append({key: hit[key] for key in ('id', 'title', 'props') if key in hit})
        url = page.get('links', {}).get('next')
    return sorted(entries, key=lambda entry: entry['id'])


def main() -> None:
    here = os.path.dirname(os.path.abspath(__file__))
    for name, url in FILES.items():
        path = os.path.join(here, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'wb') as file:
            file.write(get(url))
        print(name, file=sys.stderr)
    os.makedirs(os.path.join(here, 'vocabularies'), exist_ok=True)
    for name in VOCABULARIES:
        entries = vocabulary(name)
        with open(os.path.join(here, 'vocabularies', f'{name}.json'), 'w') as file:
            json.dump(entries, file, indent=2, ensure_ascii=False)
            file.write('\n')
        print(f'vocabularies/{name}.json: {len(entries)}', file=sys.stderr)


if __name__ == '__main__':
    main()
