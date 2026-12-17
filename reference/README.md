# reference

What zen follows, kept here to read and to test against. It is not part of the package.

| File | What | From |
|---|---|---|
| `rdm-record-v6.0.0.json`, `rdm-definitions-v2.0.0.json`, `rdm-parent-v3.0.0.json` | the metadata of a record in InvenioRDM | invenio-rdm-records |
| `rdm-contrib/` | the fields for journal, meeting, imprint, thesis and software | invenio-rdm-records |
| `zenodo-rdm/custom_fields-*.py` | the fields that only Zenodo has | zenodo-rdm |
| `zenodo-rdm/legacy-deserializers-*.py` | how Zenodo turns old metadata into new | zenodo-rdm |
| `zenodo-legacyrecord.json` | the metadata of the old API | zenodo |
| `vocabularies/` | the values that Zenodo accepts, on the day of the download | the Zenodo API |

The commits are in `fetch.py`. To download again:

```bash
make reference
git diff --stat reference
```
