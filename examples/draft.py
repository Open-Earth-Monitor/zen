# Create a draft with its metadata and upload a file. The draft is not published: review it on the
# website first. The script can be run again: it goes on with the same draft, and a file that is
# already there is not sent again.
#
# To create your personal token, go to https://sandbox.zenodo.org (or https://zenodo.org)
import os

from zen import Zenodo

zen = Zenodo(url=Zenodo.sandbox_url, token=os.environ['ZENODO_TOKEN'])

## step 1 - create the draft, or load it if 'draft.json' exists

draft = zen.load_or_create_draft('draft.json')

## step 2 - fill the metadata, in the format of InvenioRDM

draft.metadata.update(
    {
        'resource_type': {'id': 'dataset'},
        'title': 'Example dataset',
        'description': '<p>An example.</p>',
        'publication_date': '2026-01-31',
        'creators': [{'person_or_org': {'type': 'organizational', 'name': 'My project'}}],
        'rights': [{'id': 'cc-by-nc-sa-4.0'}],
        'subjects': [{'subject': 'land use'}, {'subject': 'land cover'}],
        'version': 'v0.1',
    }
)
draft.update()

## step 3 - upload the file

draft.upload_file('examples/file1.csv')

## step 4 - review the draft on the website

print(f"Review the draft at {draft.links['self_html']}")

# After the review, publish it on the website or with `draft.publish()`
