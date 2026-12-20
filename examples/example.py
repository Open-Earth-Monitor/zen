from zen import LocalFiles, Zenodo

# To create your personal token
# Please, go to https://zenodo.org or https://sandbox.zenodo.org
zen = Zenodo(url=Zenodo.sandbox_url, token='your_api_token')

## step 1 - create a local dataset and a deposition for it

ds = LocalFiles(['examples/file1.csv', 'examples/file2.csv'], dataset_path='examples/dataset.json')
ds.set_deposition(zen, create_if_not_exists=True)
ds.save()

## step 2 - describe the deposition

dep = ds.deposition
dep.metadata.upload_type = 'dataset'
dep.metadata.title = 'Example dataset'
dep.metadata.description = 'Files from index {index_min} to {index_max}.'
dep.metadata.creators.add('Doe, John')
dep.update(replacements={'index_min': 1, 'index_max': 2})

## step 3 - upload the files; review the deposition on the site before dep.publish()

ds.upload()
