"""A small InvenioRDM service for the tests. It speaks real HTTP on a local port.

`failures` is a list of (method, end of the path, action). Each one is used once. The action is an
HTTP status, 'drop' (close the connection in the middle of the request), 'corrupt' (store other
bytes) or 'lost' (do the work, then close the connection without an answer).

`limit()` makes the service answer 429 with given headers, for the next requests that match. A
refused request does nothing: it stores nothing, but its body is read. Its record in `requests` has
`limited` set. `extra_headers` are added to every answer, as the rate headers of the real service.
The answer of a limit has the message of the real service only when `limit()` is given one.

`public` holds the files that anyone can read, at /public/<name>.

The links are written with `address`, the address that the clients use; by default, the local one.
`tokens` are the tokens that the service accepts. As in the real service, the published records,
their files and the search are read without one.

As the real service does, a new version has the metadata and the custom fields of the record but
no `publication_date` and no `version`. The answer of an update lists the missing resource type,
title, publication date and creators in `errors`. A publish is refused when one of these, the
publisher or the files are missing.

In the old API, a publish is refused without a file or one of `DEPOSIT_REQUIRED`, and a published
deposition is not deleted. A license is read by its id only in the vocabulary: /api/licenses has the
list, and answers 404 for each id.
"""

import hashlib
import itertools
import json
import threading
from copy import deepcopy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlsplit

TOKEN = 'good-token'
NATIVE = 'application/vnd.inveniordm.v1+json'

# What a publish needs, in the order of the checks, and what the service says when it is missing
REQUIRED = (
    ('resource_type', 'Missing data for required field.'),
    ('title', 'Missing data for required field.'),
    ('publication_date', 'Missing data for required field.'),
    ('creators', 'Missing data for required field.'),
    ('publisher', 'Missing publisher field required for DOI registration.'),
)
DEPOSIT_REQUIRED = ('title', 'upload_type', 'description', 'creators')
# What a new version does not take from the record
NOT_COPIED = ('publication_date', 'version')


class FakeService:
    def __init__(self, address=None, tokens=(TOKEN,)):
        self.records, self.files, self.failures, self.requests = {}, {}, [], []
        self.depositions, self.public = {}, {}
        self.limits, self.extra_headers = [], {}
        licenses = {
            'cc-by-4.0': 'Creative Commons Attribution 4.0 International',
            'cc-by-nc-sa-4.0': 'Creative Commons Attribution Non Commercial Share Alike 4.0',
            'cc0-1.0': 'Creative Commons Zero v1.0 Universal',
        }
        self.vocabularies = {
            'licenses': [{'id': id, 'title': {'en': title}} for id, title in licenses.items()]
        }
        self.tokens, self._numbers = tokens, itertools.count(1)
        service = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'

            def log_message(self, *args):
                pass

            def handle_any(self):
                service.handle(self)

            do_GET = do_HEAD = do_POST = do_PUT = do_DELETE = handle_any

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.server.daemon_threads = True
        self.url = f'http://127.0.0.1:{self.server.server_port}'
        self.address = address or self.url
        threading.Thread(target=self.server.serve_forever, args=(0.01,), daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def sent(self, method, end=''):
        return [r for r in self.requests if r['method'] == method and r['path'].endswith(end)]

    def limit(self, times=1, method=None, end='', headers=None, message=None):
        """Refuses the next `times` requests of `method` (any, by default) whose path ends with
        `end`. The answer is 429 with `headers`, and `message` as the message of the service."""
        self.limits.append(
            dict(left=times, method=method, end=end, headers=headers or {}, message=message)
        )

    def _limit(self, method, path):
        for limit in self.limits:
            if (
                limit['left'] > 0
                and limit['method'] in (None, method)
                and path.endswith(limit['end'])
            ):
                limit['left'] -= 1
                return limit

    def _action(self, method, path):
        for failure in self.failures:
            if failure[0] == method and path.endswith(failure[1]):
                self.failures.remove(failure)
                return failure[2]

    def _record(self, id):
        draft = self.address + f'/api/records/{id}/draft'
        record = self.records[id]
        links = {
            'self': draft,
            'self_html': self.address + f'/uploads/{id}',
            'files': draft + '/files',
            'publish': draft + '/actions/publish',
            'reserve_doi': draft + '/pids/doi',
            'draft': draft,
            'versions': self.address + f'/api/records/{id}/versions',
        }
        if record['is_published'] and not record['is_draft']:
            links['self'] = self.address + f'/api/records/{id}'
            links['self_html'] = self.address + f'/records/{id}'
            links['files'] = links['self'] + '/files'
        return dict(record, links=links)

    def _files(self, id, draft='/draft'):
        base = self.address + f'/api/records/{id}{draft}/files'
        entries = [
            dict(
                entry,
                links={
                    'self': f"{base}/{key}",
                    'content': f"{base}/{key}/content",
                    'commit': f"{base}/{key}/commit",
                },
            )
            for key, (entry, _) in self.files[id].items()
        ]
        return {'enabled': True, 'links': {'self': base}, 'entries': entries}

    @staticmethod
    def _shown(entry, http):
        """The entry as the real service shows it. With the native type in `Accept`, the texts of
        an entry are `title_l10n` and `description_l10n`, in English, and there is no `title`."""
        first = (http.headers.get('Accept') or '').split(',')[0].strip()
        if not first.startswith(NATIVE):
            return entry
        shown = dict(entry)
        for field in ('title', 'description'):
            if field in shown:
                shown[field + '_l10n'] = (shown.pop(field) or {}).get('en', '')
        return shown

    def _vocabulary(self, name, query, http):
        q = query.get('q', [''])[0]
        entries = [
            entry
            for entry in self.vocabularies.get(name, [])
            if all(word in json.dumps(entry).lower() for word in q.lower().split())
        ]
        page, size = int(query.get('page', ['1'])[0]), int(query.get('size', ['10'])[0])
        links = {}
        if page * size < len(entries):
            links['next'] = (
                self.address + f'/api/vocabularies/{name}?page={page + 1}&size={size}&q={q}'
            )
        hits = [self._shown(entry, http) for entry in entries[(page - 1) * size : page * size]]
        return 200, {'hits': {'hits': hits, 'total': len(entries)}, 'links': links}

    def _search(self, query):
        """The published records, page by page. The words of the query are not read."""
        ids = [id for id, record in self.records.items() if record['is_published']]
        page, size = int(query.get('page', ['1'])[0]), int(query.get('size', ['10'])[0])
        hits = [self._record(id) for id in ids[(page - 1) * size : page * size]]
        links = {}
        if page * size < len(ids):
            links['next'] = self.address + f'/api/records?page={page + 1}&size={size}'
        return 200, {'hits': {'hits': hits, 'total': len(ids)}, 'links': links}

    def add_record(self, id, metadata, files, doi=None):
        """Adds a published record. `files` has the content of each file, by its name."""
        pids = {'doi': {'identifier': doi or f'10.5072/{id}', 'provider': 'datacite'}}
        access = {'record': 'public', 'files': 'public'}
        self._new(id, metadata=metadata, access=access, pids=pids)
        self.records[id].update(is_published=True, is_draft=False)
        for name, content in files.items():
            md5 = hashlib.md5(content).hexdigest()
            self.files[id][name] = self._completed(name, md5, len(content), content)

    @staticmethod
    def _completed(key, md5, size, content):
        entry = {'key': key, 'status': 'completed', 'size': size, 'checksum': f'md5:{md5}'}
        return entry, (md5, size, content)

    def _new(self, id=None, **fields):
        id = id or f'r{next(self._numbers)}'
        self.records[id] = {
            'id': id,
            'is_published': False,
            'is_draft': True,
            'pids': {},
            'parent': {'id': 'p' + id},
            'files': {'enabled': True},
            **fields,
        }
        self.files[id] = {}
        return id

    # The old API, /api/deposit/depositions

    def _deposition(self, id):
        stored = self.depositions[id]
        base = self.address + f'/api/deposit/depositions/{id}'
        files = [
            {
                'id': stored['ids'][name],
                'filename': name,
                'filesize': len(content),
                'checksum': hashlib.md5(content).hexdigest(),
                'links': {
                    'self': f'{base}/files/{stored["ids"][name]}',
                    'download': f'{self.address}/api/deposit-files/{id}/{name}/draft/files',
                },
            }
            for name, content in stored['contents'].items()
        ]
        links = {'self': base, 'bucket': self.address + f'/api/files/{id}'}
        if stored['latest_draft']:
            links['latest_draft'] = (
                self.address + f'/api/deposit/depositions/{stored["latest_draft"]}'
            )
        return {
            'id': id,
            'conceptrecid': stored['conceptrecid'],
            'state': stored['state'],
            'submitted': stored['submitted'],
            'title': stored['metadata'].get('title', ''),
            'metadata': {
                **stored['metadata'],
                'prereserve_doi': {'doi': f'10.5072/zenodo.{id}', 'recid': id},
            },
            'files': files,
            'links': links,
        }

    def _new_deposition(self, metadata, conceptrecid=None, contents=None, ids=None):
        id = max(self.depositions, default=0) + 1
        self.depositions[id] = {
            'conceptrecid': conceptrecid or str(1000 + id),
            'state': 'unsubmitted',
            'submitted': False,
            'metadata': metadata,
            'contents': dict(contents or {}),
            'ids': dict(ids or {}),
            'latest_draft': None,
        }
        return id

    def _deposit_content(self, id, name, body, md5, size):
        self.depositions[id]['contents'][name] = body
        # As in the real service, a file that is sent again has another id
        self.depositions[id]['ids'][name] = f'f-{next(self._numbers)}'
        return 201, {'key': name, 'checksum': f'md5:{md5}', 'size': size}

    def _deposit(self, method, parts, body, query):
        if not parts and method == 'POST':
            return 201, self._deposition(self._new_deposition((body or {}).get('metadata', {})))
        if not parts:
            page, size = int(query.get('page', ['1'])[0]), int(query.get('size', ['10'])[0])
            ids = list(self.depositions)[(page - 1) * size : page * size]
            return 200, [self._deposition(id) for id in ids]
        id, rest = int(parts[0]), parts[1:]
        if id not in self.depositions:
            return 404, {'status': 404, 'message': 'The deposition does not exist.'}
        stored = self.depositions[id]
        if rest and rest[0] == 'files':
            names = {file: name for name, file in stored['ids'].items()}
            if len(rest) == 1:
                if method == 'PUT':
                    if any(item['id'] not in names for item in body):
                        return 404, {'status': 404, 'message': 'File not found.'}
                    for part in ('contents', 'ids'):
                        stored[part] = {n: stored[part][n] for n in (names[i['id']] for i in body)}
                return 200, self._deposition(id)['files']
            name = names.get(rest[1])
            if name is None:
                return 404, {'status': 404, 'message': 'File not found.'}
            if method == 'DELETE':
                del stored['contents'][name], stored['ids'][name]
                return 204, None
            return 200, next(f for f in self._deposition(id)['files'] if f['filename'] == name)
        if rest and rest[0] == 'actions':
            if rest[1] == 'publish':
                errors = [
                    {'field': f'metadata.{name}', 'messages': ['Missing data for required field.']}
                    for name in DEPOSIT_REQUIRED
                    if not stored['metadata'].get(name)
                ]
                if not stored['contents']:
                    errors.append({'field': 'files', 'messages': ['Missing uploaded files.']})
                if errors:
                    return 400, {'status': 400, 'message': 'Validation error.', 'errors': errors}
                stored.update(state='done', submitted=True)
            elif rest[1] == 'edit':
                stored.update(state='inprogress')
            elif rest[1] == 'discard' and stored['submitted']:
                stored.update(state='done')
            elif rest[1] == 'discard':  # It was never published: nothing stays
                data = self._deposition(id)
                del self.depositions[id]
                return 201, data
            elif rest[1] == 'newversion':
                stored['latest_draft'] = self._new_deposition(
                    dict(stored['metadata']),
                    stored['conceptrecid'],
                    stored['contents'],
                    stored['ids'],
                )
            return 201, self._deposition(id)
        if method == 'PUT':
            stored['metadata'] = body['metadata']
        if method == 'DELETE' and stored['submitted']:
            return 403, {'status': 403, 'message': 'A published deposition cannot be deleted.'}
        if method == 'DELETE':
            del self.depositions[id]
            return 204, None
        return 200, self._deposition(id)

    def _licenses(self, parts, query):
        entries = self.vocabularies.get('licenses', [])
        if parts:
            return 404, {'status': 404, 'message': 'The license does not exist.'}
        page, size = int(query.get('page', ['1'])[0]), int(query.get('size', ['2'])[0])
        hits = entries[(page - 1) * size : page * size]
        links = {}
        if page * size < len(entries):
            links['next'] = self.address + f'/api/licenses?page={page + 1}&size={size}'
        return 200, {'hits': {'hits': hits, 'total': len(entries)}, 'links': links}

    def handle(self, http):
        path, method = unquote(urlsplit(http.path).path), http.command
        self.requests.append(
            {
                'method': method,
                'path': path,
                'headers': dict(http.headers),
                'query': urlsplit(http.path).query,
            }
        )
        limit = self._limit(method, path)
        action = 429 if limit else self._action(method, path)
        self.requests[-1]['limited'] = limit is not None
        length = int(http.headers.get('Content-Length') or 0)
        if action == 'drop':
            http.rfile.read(min(length, 1000))
            http.close_connection = True
            http.connection.close()
            return
        body, digest, size = b'', hashlib.md5(), 0
        is_content = method == 'PUT' and (path.endswith('/content') or '/api/files/' in path)
        while size < length:
            chunk = http.rfile.read(min(1 << 20, length - size))
            size += len(chunk)
            if is_content:
                digest.update(chunk)
            body += chunk
        if body and not is_content and 'json' in (http.headers.get('Content-Type') or ''):
            self.requests[-1]['json'] = json.loads(body)
        if action == 'corrupt':
            digest.update(b'x')
        if isinstance(action, int):
            status, data = action, None
        else:
            status, data = self.route(method, path, http, body, digest.hexdigest(), size)
        if action == 'lost':
            http.close_connection = True
            http.connection.close()
            return
        if limit and limit['message']:
            content = json.dumps({'status': 429, 'message': limit['message']}).encode()
            content_type = 'application/json'
        elif isinstance(data, bytes):
            content, content_type = data, 'application/octet-stream'
        elif isinstance(action, int):  # A proxy in front of the service answers with HTML
            content, content_type = b'<html>error</html>', 'text/html'
        else:
            content = b'' if data is None else json.dumps(data).encode()
            content_type = 'application/json'
        http.send_response(status)
        http.send_header('Content-Type', content_type)
        http.send_header('Content-Length', str(len(content)))
        if status == 302:
            http.send_header('Location', self.address + '/public/' + path.rsplit('/', 1)[1])
        for name, value in {**self.extra_headers, **(limit['headers'] if limit else {})}.items():
            http.send_header(name, str(value))
        if path.startswith('/public/'):
            http.send_header('Last-Modified', 'Tue, 02 Jan 2024 03:04:05 GMT')
        http.end_headers()
        if method != 'HEAD':
            http.wfile.write(content)

    def _is_public(self, method, parts):
        """Is it the search, a published record or a file of one? An unknown id gives a 404."""
        if method not in ('GET', 'HEAD') or parts[0] != 'records':
            return False
        record = self.records.get(parts[1]) if len(parts) > 1 else None
        return record is None or (record['is_published'] and 'draft' not in parts[2:3])

    def route(self, method, path, http, body, md5, size):
        parts = path.strip('/').split('/')[1:]  # without 'api'
        query = parse_qs(urlsplit(http.path).query)
        if path.startswith('/redirect/'):  # To the file with the same name in /public/
            return 302, None
        if path.startswith('/public/'):
            return (200, self.public[parts[0]]) if parts[0] in self.public else (404, None)
        if parts[0] == 'vocabularies' and len(parts) > 2:
            for entry in self.vocabularies.get(parts[1], []):
                if entry['id'] == parts[2]:
                    return 200, self._shown(entry, http)
            return 404, {'status': 404, 'message': 'The entry does not exist.'}
        if parts[0] == 'vocabularies':
            return self._vocabulary(parts[1], query, http)
        # The token goes in the header. The address of a draft file may still carry it, so that
        # the tests show where the token went: they read the recorded requests
        in_header = http.headers.get('Authorization') in [
            f'Bearer {token}' for token in self.tokens
        ]
        in_query = query.get('access_token', [''])[0] in self.tokens
        if not (
            in_header
            or (in_query and parts[0] == 'deposit-files')
            or self._is_public(method, parts)
        ):
            return 403, {'status': 403, 'message': 'Permission denied.'}
        if parts[0] == 'deposit-files':
            return 200, self.depositions[int(parts[1])]['contents'][parts[2]]
        if parts[0] == 'files':
            return self._deposit_content(int(parts[1]), parts[2], body, md5, size)
        content = body
        body = json.loads(body) if body and not path.endswith('/content') else None
        if parts[0] == 'deposit':
            return self._deposit(method, parts[2:], body, query)
        if parts[0] == 'licenses':
            return self._licenses(parts[1:], query)
        if (
            'files' in parts
            and NATIVE in http.headers['Accept']
            and 'application/json' not in http.headers['Accept']
        ):
            return 406, {'status': 406, 'message': 'Not acceptable.'}
        if parts == ['user', 'records']:
            hits = [self._record(id) for id in self.records]
            return 200, {'hits': {'hits': hits, 'total': len(hits)}, 'links': {}}
        if parts == ['records'] and method == 'POST':
            id = self._new(access=body['access'], metadata=body['metadata'])
            return 201, self._record(id)
        if parts == ['records']:
            return self._search(query)
        id, rest = parts[1], parts[2:]
        if id not in self.records:
            return 404, {'status': 404, 'message': 'The persistent identifier does not exist.'}
        record, files = self.records[id], self.files[id]
        if rest == []:
            return 200, self._record(id)
        if rest == ['versions']:
            metadata = {
                k: v for k, v in deepcopy(record['metadata']).items() if k not in NOT_COPIED
            }
            copied = (
                {'custom_fields': deepcopy(record['custom_fields'])}
                if 'custom_fields' in record
                else {}
            )
            return 201, self._record(
                self._new(
                    parent=record['parent'], access=record['access'], metadata=metadata, **copied
                )
            )
        if rest == ['draft']:
            if method == 'POST':
                record['is_draft'] = True
                return 201, self._record(id)
            if not record['is_draft']:
                return 404, {'status': 404, 'message': 'The draft does not exist.'}
            if method == 'PUT':
                fields = ('metadata', 'custom_fields', 'access', 'pids')
                record.update({k: body[k] for k in fields if k in body})
                rights = body['metadata'].get('rights', [])
                # As Zenodo does: it gives an icon with a known license and does not accept it back
                unknown = any('icon' in right for right in rights)
                record['metadata']['rights'] = [
                    dict(right, icon='an-icon') if 'id' in right else right for right in rights
                ]
                data = self._record(id)
                errors = []
                if unknown:
                    errors.append(
                        {'field': 'metadata.rights.0.icon', 'messages': ['Unknown field.']}
                    )
                for name, message in REQUIRED:
                    if name != 'publisher' and not record['metadata'].get(name):
                        errors.append({'field': f'metadata.{name}', 'messages': [message]})
                if not files:  # As Zenodo does, before the first file is sent
                    errors.append(
                        {'field': 'files.enabled', 'messages': ['Missing uploaded files.']}
                    )
                if errors:
                    data['errors'] = errors
                return 200, data
            if method == 'DELETE' and record['is_published']:  # Only its edit ends
                record['is_draft'] = False
                return 204, None
            if method == 'DELETE':
                del self.records[id], self.files[id]
                return 204, None
            return 200, self._record(id)
        if rest == ['draft', 'pids', 'doi']:
            record['pids'] = {'doi': {'identifier': f'10.5072/{id}', 'provider': 'datacite'}}
            return 201, self._record(id)
        if rest == ['draft', 'actions', 'files-import'] and method == 'POST':
            before = [
                other
                for other, data in self.records.items()
                if other != id and data['parent'] == record['parent'] and data['is_published']
            ]
            if not before:
                return 400, {'status': 400, 'message': 'There is no version before to import from.'}
            files.update(self.files[before[-1]])
            return 201, self._files(id)
        if rest == ['draft', 'actions', 'publish']:
            errors = [
                {'field': f'metadata.{name}', 'messages': [message]}
                for name, message in REQUIRED
                if not record['metadata'].get(name)
            ]  # As Zenodo does, the publisher is for the DOI
            if not files:
                errors.append({'field': 'files.enabled', 'messages': ['Missing uploaded files.']})
            if errors:
                message = 'A validation error occurred.'
                return 400, {'status': 400, 'message': message, 'errors': errors}
            record.update(is_published=True, is_draft=False)
            if not record['pids']:  # As Zenodo does: a DOI is given if none was reserved
                record['pids'] = {'doi': {'identifier': f'10.5072/{id}', 'provider': 'datacite'}}
            return 202, self._record(id)
        if rest[0] == 'files':  # Of the published record
            if len(rest) > 1 and rest[1] not in files:
                return 404, {'status': 404, 'message': 'File not found.'}
            if rest[-1] == 'content':
                return 200, files[rest[1]][1][2]
            data = self._files(id, draft='')
            if len(rest) > 1:
                return 200, next(e for e in data['entries'] if e['key'] == rest[1])
            return 200, data
        if rest[-1] == 'files':
            for item in body or []:
                if item['key'] in files:
                    return 400, {'status': 400, 'message': 'File already exists.'}
                files[item['key']] = ({'key': item['key'], 'status': 'pending'}, None)
            return (201 if method == 'POST' else 200), self._files(id)
        key = rest[2]
        if key not in files:
            return 404, {'status': 404, 'message': 'File not found.'}
        if method == 'DELETE':
            del files[key]
            return 204, None
        if rest[-1] == 'content' and method in ('GET', 'HEAD'):
            return 200, files[key][1][2]
        if rest[-1] == 'content':
            files[key] = ({'key': key, 'status': 'pending'}, (md5, size, content))
        elif rest[-1] == 'commit':
            files[key] = self._completed(key, *files[key][1])
        return 200, next(e for e in self._files(id)['entries'] if e['key'] == key)
