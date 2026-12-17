# The old deposition API

> This is the old API. It still works, and gives a `DeprecationWarning` on first use. To move to
> the new one, see [migrate.md](migrate.md).

Zenodo still has its old API, of *depositions*. zen keeps it for scripts written before the drafts of
InvenioRDM. New scripts should use drafts, as in the [README](../README.md).

## A deposition

```python
import os
from zen import Zenodo

zen = Zenodo(url=Zenodo.sandbox_url, token=os.environ['ZENODO_TOKEN'])

dep = zen.depositions.create()
dep.files.create('examples/file1.csv')
print(dep.id)
```

## Metadata

```python
dep.metadata.title = 'My title'
dep.metadata.description = 'Files from {index_min} to {index_max}.'
dep.metadata.creators.clear()
dep.metadata.creators.add('My Name')

dep.update(replacements={'index_min': 1, 'index_max': 3})
```

The text between braces is a placeholder. `update` fills it with `replacements`.

## Local datasets

`LocalFiles` is a list of files tied to a deposition. It is saved in a JSON file, and `upload` sends only
the files that are new or changed. Files at a URL are downloaded just before the upload.

```python
from zen import LocalFiles

ds = LocalFiles(['examples/file1.csv', 'examples/file2.csv'], dataset_path='examples/dataset.json')
ds.set_deposition(api=zen, create_if_not_exists=True)
ds.save()
ds.upload()

ds = LocalFiles.from_file('examples/dataset.json')
ds.set_deposition(api=zen)
ds.add(['examples/file3.csv'])
ds.save()
ds.upload()
```

## Placeholders from file names

A file name template reads values from the names:

```python
ds = LocalFiles(['examples/file1.csv', 'examples/file2.csv', 'examples/file3.csv'],
                template='file{index}.csv', dataset_path='examples/dataset.json')
print(ds.summary())
```

```text
{'index_min': '1', 'index_max': '3'}
```

Or it makes the names:

```python
ds = LocalFiles.from_template('file{index}.csv')
ds.expand(index=[1, 2, 3])
ds.modify_url(prefix='examples/')
print([f.url for f in ds])
```

```text
['examples/file1.csv', 'examples/file2.csv', 'examples/file3.csv']
```

In both cases, `ds.summary()` gives the values for the placeholders of the metadata:

```python
dep.update(replacements=ds.summary())
```

## Notebooks

- [examples/basics.ipynb](../examples/basics.ipynb), [examples/files.ipynb](../examples/files.ipynb),
  [examples/licenses.ipynb](../examples/licenses.ipynb) and
  [examples/new_version.ipynb](../examples/new_version.ipynb)
- [examples/example.py](../examples/example.py): a script of the whole path
