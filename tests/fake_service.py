"""A small InvenioRDM service for the tests. It speaks real HTTP on a local port.

`failures` is a list of (method, end of the path, action). Each one is used once. The action is an
HTTP status, 'drop' (close the connection in the middle of the request), 'corrupt' (store other
bytes) or 'lost' (do the work, then close the connection without an answer).

`public` holds the files that anyone can read, at /public/<name>.
"""

import hashlib
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlsplit

TOKEN = 'good-token'
NATIVE = 'application/vnd.inveniordm.v1+json'


class FakeService:
    def __init__(self):
        self.records, self.files, self.failures, self.requests = {}, {}, [], []
        self.depositions, self.public, self.vocabularies = {}, {}, {}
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
        threading.Thread(target=self.server.serve_forever, args=(0.01,), daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def sent(self, method, end=''):
        return [r for r in self.requests if r['method'] == method and r['path'].endswith(end)]

    def _action(self, method, path):
        for failure in self.failures:
            if failure[0] == method and path.endswith(failure[1]):
                self.failures.remove(failure)
                return failure[2]

    def _record(self, id):
        draft = self.url + f'/api/records/{id}/draft'
        record = self.records[id]
        links = {
            'self': draft,
            'files': draft + '/files',
            'publish': draft + '/actions/publish',
            'reserve_doi': draft + '/pids/doi',
            'draft': draft,
            'versions': self.url + f'/api/records/{id}/versions',
        }
        if record['is_published'] and not record['is_draft']:
            links['self'] = self.url + f'/api/records/{id}'
            links['files'] = links['self'] + '/files'
        return dict(record, links=links)

    def _files(self, id):
        base = self.url + f'/api/records/{id}/draft/files'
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

    def _vocabulary(self, name, query):
        q = query.get('q', [''])[0]
        entries = [entry for entry in self.vocabularies.get(name, []) if q in entry['id']]
        page, size = int(query.get('page', ['1'])[0]), int(query.get('size', ['10'])[0])
        links = {}
        if page * size < len(entries):
            links['next'] = self.url + f'/api/vocabularies/{name}?page={page + 1}&size={size}&q={q}'
        hits = entries[(page - 1) * size : page * size]
        return 200, {'hits': {'hits': hits, 'total': len(entries)}, 'links': links}

    def _new(self, **fields):
        id = f'r{len(self.records) + 1}'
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
        base = self.url + f'/api/deposit/depositions/{id}'
        files = [
            {
                'id': f'f-{name}',
                'filename': name,
                'filesize': len(content),
                'checksum': hashlib.md5(content).hexdigest(),
                'links': {
                    'self': f'{base}/files/f-{name}',
                    'download': f'{self.url}/api/deposit-files/{id}/{name}/draft/files',
                },
            }
            for name, content in stored['contents'].items()
        ]
        links = {'self': base, 'bucket': self.url + f'/api/files/{id}'}
        if stored['latest_draft']:
            links['latest_draft'] = self.url + f'/api/deposit/depositions/{stored["latest_draft"]}'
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

    def _new_deposition(self, metadata, conceptrecid=None, contents=None):
        id = len(self.depositions) + 1
        self.depositions[id] = {
            'conceptrecid': conceptrecid or str(1000 + id),
            'state': 'unsubmitted',
            'submitted': False,
            'metadata': metadata,
            'contents': dict(contents or {}),
            'latest_draft': None,
        }
        return id

    def _deposit_content(self, id, name, body, md5, size):
        self.depositions[id]['contents'][name] = body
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
            if len(rest) == 1:
                if method == 'PUT':
                    names = [item['id'][2:] for item in body]
                    stored['contents'] = {name: stored['contents'][name] for name in names}
                return 200, self._deposition(id)['files']
            name = rest[1][2:]
            if name not in stored['contents']:
                return 404, {'status': 404, 'message': 'File not found.'}
            if method == 'DELETE':
                del stored['contents'][name]
                return 204, None
            return 200, next(f for f in self._deposition(id)['files'] if f['filename'] == name)
        if rest and rest[0] == 'actions':
            if rest[1] == 'publish':
                stored.update(state='done', submitted=True)
            elif rest[1] == 'edit':
                stored.update(state='inprogress')
            elif rest[1] == 'discard':
                stored.update(state='done')
            elif rest[1] == 'newversion':
                stored['latest_draft'] = self._new_deposition(
                    dict(stored['metadata']), stored['conceptrecid'], stored['contents']
                )
            return 201, self._deposition(id)
        if method == 'PUT':
            stored['metadata'] = body['metadata']
        if method == 'DELETE':
            del self.depositions[id]
            return 204, None
        return 200, self._deposition(id)

    def _licenses(self, parts, query):
        ids = ['cc-by-4.0', 'cc-by-nc-sa-4.0', 'cc-zero']
        if parts:
            if parts[0] in ids:
                return 200, {'id': parts[0]}
            return 404, {'status': 404, 'message': 'The license does not exist.'}
        page, size = int(query.get('page', ['1'])[0]), int(query.get('size', ['2'])[0])
        hits = [{'id': id} for id in ids[(page - 1) * size : page * size]]
        links = {}
        if page * size < len(ids):
            links['next'] = self.url + f'/api/licenses?page={page + 1}&size={size}'
        return 200, {'hits': {'hits': hits, 'total': len(ids)}, 'links': links}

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
        action = self._action(method, path)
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
            if not path.endswith('/content'):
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
        if isinstance(data, bytes):
            content, content_type = data, 'application/octet-stream'
        elif isinstance(action, int):  # A proxy in front of the service answers with HTML
            content, content_type = b'<html>error</html>', 'text/html'
        else:
            content = b'' if data is None else json.dumps(data).encode()
            content_type = 'application/json'
        http.send_response(status)
        http.send_header('Content-Type', content_type)
        http.send_header('Content-Length', str(len(content)))
        if path.startswith('/public/'):
            http.send_header('Last-Modified', 'Tue, 02 Jan 2024 03:04:05 GMT')
        http.end_headers()
        if method != 'HEAD':
            http.wfile.write(content)

    def route(self, method, path, http, body, md5, size):
        parts = path.strip('/').split('/')[1:]  # without 'api'
        query = parse_qs(urlsplit(http.path).query)
        if path.startswith('/public/'):
            return (200, self.public[parts[0]]) if parts[0] in self.public else (404, None)
        if parts[0] == 'vocabularies':
            return self._vocabulary(parts[1], query)
        if parts[0] == 'deposit-files' and query.get('access_token') == [TOKEN]:
            return 200, self.depositions[int(parts[1])]['contents'][parts[2]]
        if http.headers.get('Authorization') != f'Bearer {TOKEN}':
            return 403, {'status': 403, 'message': 'Permission denied.'}
        if parts[0] == 'files':
            return self._deposit_content(int(parts[1]), parts[2], body, md5, size)
        body = json.loads(body) if body else None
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
        id, rest = parts[1], parts[2:]
        if id not in self.records:
            return 404, {'status': 404, 'message': 'The persistent identifier does not exist.'}
        record, files = self.records[id], self.files[id]
        if rest == []:
            return 200, self._record(id)
        if rest == ['versions']:
            return 201, self._record(
                self._new(
                    parent=record['parent'],
                    access=record['access'],
                    metadata=dict(record['metadata']),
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
                if unknown:
                    data['errors'] = [
                        {'field': 'metadata.rights.0.icon', 'messages': ['Unknown field.']}
                    ]
                if not record['metadata'].get('title'):
                    data['errors'] = [
                        {
                            'field': 'metadata.title',
                            'messages': ['Missing data for required field.'],
                        }
                    ]
                return 200, data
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
            if not record['metadata'].get('publisher'):  # As Zenodo does, for the DOI
                return 400, {
                    'status': 400,
                    'message': "A validation error occurred. Field 'metadata.publisher'. "
                    + 'Missing publisher field required for DOI registration.',
                }
            record.update(is_published=True, is_draft=False)
            if not record['pids']:  # As Zenodo does: a DOI is given if none was reserved
                record['pids'] = {'doi': {'identifier': f'10.5072/{id}', 'provider': 'datacite'}}
            return 202, self._record(id)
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
        if rest[-1] == 'content':
            files[key] = ({'key': key, 'status': 'pending'}, (md5, size))
        elif rest[-1] == 'commit':
            md5, size = files[key][1]
            files[key] = (
                {'key': key, 'status': 'completed', 'size': size, 'checksum': f'md5:{md5}'},
                files[key][1],
            )
        return 200, next(e for e in self._files(id)['entries'] if e['key'] == key)
