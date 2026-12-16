__version__ = '0.6.0'

from .api import Zenodo
from .dataset import LocalFiles
from .draft import (
    create_draft,
    get_draft,
    get_record,
    list_drafts,
    load_draft,
    load_or_create_draft,
    search_records,
)
from .errors import InvenioRDMError
from .invenioRDM import InvenioRDM, access, access_public, access_restricted
from .record import Draft, Record

__all__ = [
    'Draft',
    'InvenioRDM',
    'InvenioRDMError',
    'LocalFiles',
    'Record',
    'Zenodo',
    'access',
    'access_public',
    'access_restricted',
    'create_draft',
    'get_draft',
    'get_record',
    'list_drafts',
    'load_draft',
    'load_or_create_draft',
    'search_records',
]
