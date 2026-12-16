import functools
import hashlib
import http.server
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

import gitrepo
import lfs
import repo_import
import ue_diff
from test_ue import fixture


class GitServer(http.server.BaseHTTPRequestHandler):
    """Serve the synthetic bare repo via real Git smart HTTP and an LFS batch endpoint."""
    def do_GET(self):
        if self.path.startswith('/objects/'):
            data = self.server.assets[self.path.split('/')[-1]]
            self.server.downloads += 1
            self.send_response(200)
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        else:
            self.git(b'')

    def do_POST(self):
        data = self.rfile.read(int(self.headers['Content-Length']))
        if self.path == '/fixture.git/info/lfs/objects/batch':
            objects = json.loads(data)['objects']
            for obj in objects:
                obj['actions'] = {'download': {'href': self.server.origin + '/objects/' + obj['oid']}}
            self.send_response(200)
            self.send_header('Content-Type', 'application/vnd.git-lfs+json')
            self.end_headers()
            self.wfile.write(json.dumps(dict(objects=objects, transfer='basic')).encode())
        else:
            self.git(data)

    def git(self, data):
        url = urlsplit(self.path)
        env = dict(os.environ, GIT_PROJECT_ROOT=str(self.server.root), GIT_HTTP_EXPORT_ALL='1',
                   PATH_INFO=url.path, QUERY_STRING=url.query, REQUEST_METHOD=self.command,
                   CONTENT_TYPE=self.headers.get('Content-Type', ''), CONTENT_LENGTH=str(len(data)),
                   HTTP_GIT_PROTOCOL=self.headers.get('Git-Protocol', ''))
        result = subprocess.check_output(['git', 'http-backend'], input=data, env=env)
        headers, body = result.split(b'\r\n\r\n', 1)
        self.send_response(200)
        for line in headers.decode().splitlines():
            self.send_header(*line.split(': ', 1))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def make_server(root):
    server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), GitServer)
    server.root = root
    server.origin = f'http://127.0.0.1:{server.server_port}'
    server.url = server.origin + '/fixture.git'
    server.assets = {}
    server.downloads = 0
    work = root / 'source'
    work.mkdir()
    git = functools.partial(gitrepo.git, '-C', str(work))
    git('init', '-b', 'main')
    git('config', 'user.name', 'Reviewer')
    git('config', 'user.email', 'test@example.invalid')
    for num in (1, 2):
        data = fixture(True, number=num, sections=True)
        oid = hashlib.sha256(data).hexdigest()
        server.assets[oid] = data
        (work / 'BP_Test.uasset').write_text(f'{lfs.VERSION.decode()}\noid sha256:{oid}\nsize {len(data)}\n')
        (work / 'large.bin').write_bytes(bytes([num]) * (1024 * 1024 + 1))
        (work / 'example.txt').write_text(f'Version {num}')
        git('add', '.')
        git('commit', '-m', f'Change {num}')
    remote = root / 'fixture.git'
    subprocess.check_call(['git', 'clone', '-q', '--bare', str(work), str(remote)])
    gitrepo.git('config', 'uploadpack.allowFilter', 'true', repo=remote)
    gitrepo.git('config', 'uploadpack.allowAnySHA1InWant', 'true', repo=remote)
    return server


class Imports(unittest.TestCase):
    def test_partial_and_lfs(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with make_server(root) as server:
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                try:
                    self.check_partial(root, server)
                finally:
                    server.shutdown()
                    thread.join()

    def check_partial(self, root, server):
        for mode in ('limit', 'blobless'):
            repo = root / (mode + '.git')
            progress = []
            spec = repo_import.filter_spec(mode, 1)
            repo_import.clone(server.url, repo, spec, lambda *args: progress.append(args))
            self.assertEqual(progress[-1][0], 'Finishing')
            self.assertEqual(gitrepo.git('config', 'remote.origin.promisor', repo=repo).strip(), b'true')
            self.assertIn('large.bin', gitrepo.files(repo, 'HEAD^', 'HEAD'))
            self.assertEqual(len(gitrepo.recent_commits(repo, '', 0)[0]), 2)
            missing = gitrepo.git('rev-list', '--objects', '--all', '--missing=print', repo=repo)
            self.assertEqual(sum(l.startswith(b'?') for l in missing.splitlines()), 2 if mode == 'limit' else 6)
            if mode == 'limit':
                self.assertIsNone(lfs.lookup(repo, 'HEAD', 'large.bin'))
                self.assertEqual(missing, gitrepo.git('rev-list', '--objects', '--all', '--missing=print', repo=repo))
            self.assertIn(b'Version 2', gitrepo.git('show', 'HEAD:example.txt', repo=repo))
            self.assertEqual(len(gitrepo.git('show', 'HEAD:large.bin', repo=repo)), 1024 * 1024 + 1)
            before = server.downloads
            view = ue_diff.compare(repo, 'BP_Test.uasset', {0:'HEAD^', 1:'HEAD'}, {})
            self.assertEqual(view['kind'], 'Blueprint')
            self.assertEqual(server.downloads, before + 2)
            ue_diff.read(repo, 'HEAD', 'BP_Test.uasset')
            self.assertEqual(server.downloads, before + 2)
            pointer = lfs.lookup(repo, 'HEAD', 'BP_Test.uasset')
            lfs.materialize(repo, pointer).write_bytes(bytes(pointer.size))
            with self.assertRaisesRegex(gitrepo.GitError, 'SHA-256'):
                lfs.materialize(repo, pointer)
        work = root / 'source'
        (work / 'large.bin').write_bytes(b'z' * (2 * 1024 * 1024))
        gitrepo.git('-C', str(work), 'commit', '-am', 'New large file')
        subprocess.check_call(['git', '--git-dir=' + str(root / 'fixture.git'), 'fetch', '-q', '--update-head-ok',
                               str(work), 'main:main'])
        for mode in ('limit', 'blobless'):
            repo = root / (mode + '.git')
            gitrepo.git('fetch', '--atomic', '--prune', '--tags', 'origin', '+refs/heads/*:refs/heads/*', repo=repo)
            self.assertEqual(gitrepo.commit(repo, 'main'), gitrepo.commit(work / '.git', 'HEAD'))
            new_blob = gitrepo.git('rev-parse', 'main:large.bin', repo=repo).strip()
            self.assertIn(b'?' + new_blob, gitrepo.git('rev-list', '--objects', '--all', '--missing=print', repo=repo))

    def test_interrupted_import_and_cancellation(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            db = sqlite3.connect(':memory:')
            self.addCleanup(db.close)
            db.row_factory = sqlite3.Row
            db.executescript(Path(__file__).with_name('schema.sql').read_text(encoding='utf-8-sig'))
            db.execute("INSERT INTO users VALUES (1,'demo','unused')")
            key = 'a' * 32
            db.execute("""INSERT INTO repo_imports(id,url,owner,filter_spec,state)
                          VALUES (?,'https://example.invalid/repo.git',1,'','running')""", (key,))
            target = root / (key + '.git')
            target.mkdir()
            (target / 'interrupted').touch()

            def cancel(url, path, spec, report):
                self.assertFalse(path.exists())
                path.mkdir()
                db.execute('UPDATE repo_imports SET cancel=1')
                db.commit()
                report('Receiving objects', 10)

            with patch('repo_import.clone', side_effect=cancel):
                self.assertTrue(repo_import.process_next(db, root))
            self.assertFalse(target.exists())
            self.assertEqual(db.execute('SELECT stage FROM repo_imports').fetchone()[0], 'Clone cancelled.')
            self.assertIsNone(db.execute('SELECT id FROM repos').fetchone())
            self.assertFalse(repo_import.process_next(db, root))

    def test_filter_validation(self):
        for mode, value in [('limit', 0), ('limit', 1025), ('limit', None), ('invalid', 1)]:
            with self.assertRaises(ValueError):
                repo_import.filter_spec(mode, value)
        self.assertIsNone(lfs.parse(lfs.VERSION + b'\noid sha256:../../bad\nsize 4\n'))
        self.assertEqual(repo_import.PROGRESS.match('Receiving objects:  37% (4/11), 9 MiB')[2], '37')
