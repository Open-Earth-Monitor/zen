__version__ = '0.8.0'

from .api import Zenodo
from .dataset import LocalFiles
from .description import CustomFields, Metadata, Organization, Person
from .draft import (
    create_draft,
    get_draft,
    get_record,
    list_drafts,
    load_draft,
    load_or_create_draft,
    search_records,
    vocabulary,
)
from .errors import InvenioRDMError
from .fileset import FileSet, SourceFile
from .invenioRDM import InvenioRDM, access, access_public, access_restricted
from .management import CollectionPlan, DatasetCollection, DatasetRecord, Plan
from .record import Draft, Record
from .settings import configure
from .utils import Placeholder

__all__ = [
    'CollectionPlan',
    'CustomFields',
    'DatasetCollection',
    'DatasetRecord',
    'Draft',
    'FileSet',
    'InvenioRDM',
    'InvenioRDMError',
    'LocalFiles',
    'Metadata',
    'Organization',
    'Person',
    'Placeholder',
    'Plan',
    'Record',
    'SourceFile',
    'Zenodo',
    'access',
    'access_public',
    'access_restricted',
    'configure',
    'create_draft',
    'get_draft',
    'get_record',
    'list_drafts',
    'load_draft',
    'load_or_create_draft',
    'search_records',
    'vocabulary',
]
