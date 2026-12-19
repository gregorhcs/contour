import functools
import hashlib
import http.server
import json
import os
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path

state = tempfile.TemporaryDirectory()
os.environ['REVIEW_DATA'] = state.name

from app import app, thread_replies
from test_ue import fixture


class Workflow(unittest.TestCase):
    def test_deep_thread(self):
        messages = [dict(id=i, comment=1, parent=i-1 or None, is_read=i == 2) for i in range(1, 2001)]
        messages.append(dict(id=2001, comment=1, parent=1, is_read=False))
        ordered = thread_replies(messages)[1]
        self.assertEqual(ordered[-2][1:], (2000, True))
        self.assertEqual(ordered[-1][1:], (2, False))

    def test_review_from_remote(self):
        with tempfile.TemporaryDirectory() as root:
            work = Path(root) / 'source'
            work.mkdir()

            def git(*args):
                return subprocess.check_output(['git', '-C', str(work), *args],
                                               stderr=subprocess.DEVNULL).decode().strip()

            git('init', '-b', 'main')
            git('config', 'user.name', 'Fixture')
            git('config', 'user.email', 'fixture@example.com')
            path = work / 'example.txt'
            context = ''.join(f'Context line {i}\n' for i in range(2, 31))
            path.write_text('original\n' + context)
            unchanged = work / 'stable.txt'
            unchanged.write_text(''.join(f'Stable line {i}\n' for i in range(1, 21)))
            second = work / 'second.txt'
            second.write_text('Another original\n')
            actor = work / 'z_lamp.uasset'
            actor.write_bytes(fixture())
            bp = work / 'z_light.uasset'
            bp.write_bytes(fixture(True, sections=True))
            for asset in ('material', 'instance', 'data', 'collection'):
                (work / f'z_{asset}.uasset').write_bytes(fixture(asset=asset))
            binary_files = {
                'z_asset.uasset': b'old package pointer',
                'z_photo.jpeg': b'old jpeg pointer',
                'z_texture.PNG': b'\x89PNG\r\n\x1a\n\x00',
                'z_unknown.bin': b'\0old bytes',
            }
            for name, content in binary_files.items():
                (work / name).write_bytes(content)
            lfs_asset = b'Synthetic image data'
            digest = hashlib.sha256(lfs_asset).hexdigest()
            (work / 'z_large.png').write_text('version https://git-lfs.github.com/spec/v1\n'
                                             f'oid sha256:{digest}\nsize {len(lfs_asset)}\n')
            git('add', '.')
            git('commit', '-m', 'Base')
            git('switch', '-c', 'topic')
            path.write_text('second snapshot\n' + context.replace('Context line 20', 'Changed line 20'))
            second.write_text('Another changed file\n')
            actor.write_bytes(fixture(number=2))
            bp.write_bytes(fixture(True, 7, False, sections=True))
            for asset in ('material', 'instance', 'data', 'collection'):
                (work / f'z_{asset}.uasset').write_bytes(fixture(asset=asset, number=1 if asset == 'collection' else 2, reverse=True))
            for name, content in binary_files.items():
                (work / name).write_bytes(content + b'new bytes')
            (work / 'z_large.png').unlink()
            git('commit', '-am', 'First change')
            first = git('rev-parse', 'HEAD')
            git('branch', 'first')
            path.write_text('third snapshot\n' + context.replace('Context line 20', 'Changed line 20'))
            git('commit', '-am', 'Second change')
            git('switch', '-c', 'alternate', 'main')
            git('commit', '--allow-empty', '-m', 'Alternate change')
            git('commit', '--allow-empty', '-m', 'Archived snapshot')
            git('tag', 'archive-point')
            git('reset', '--hard', 'HEAD^')
            git('switch', '-c', 'gaps', 'main')
            self.base = git('rev-parse', 'HEAD')
            self.gapped = []
            def save(message):
                git('add', '.')
                git('commit', '-m', message)
                self.gapped.append(git('rev-parse', 'HEAD'))

            path.write_text('Selected A\n' + context)
            save('Start selection')
            git('config', 'user.name', 'Intervening')
            path.write_text(path.read_text().replace('Context line 12', 'Skipped B'))
            bp.write_bytes(fixture(True, 4, sections=True))
            unchanged.write_text('Omitted edit before deletion\n')
            (work / 'skipped.txt').write_text('Entirely skipped\n')
            save('Omitted commit')
            git('config', 'user.name', 'Fixture')
            path.write_text(path.read_text().replace('Context line 25', 'Selected C'))
            save('End selection')
            second.write_text('Selected D\n')
            save('Add a revision')
            path.write_text(path.read_text().replace('Skipped B', 'Depends on B'))
            bp.write_bytes(fixture(True, 8, sections=True))
            unchanged.unlink()
            second.write_text('Clean change\n')
            save('Dependent edit')
            path.write_text(path.read_text().replace('Depends on B', 'Final edit'))
            save('Clean follow-up')
            git('switch', 'topic')
            git('clone', '--bare', str(work), str(Path(root) / 'fixture.git'))
            git('--git-dir=' + str(Path(root) / 'fixture.git'), 'update-server-info')
            handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=root)
            with http.server.ThreadingHTTPServer(('127.0.0.1', 0), handler) as server:
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                try:
                    self.workflow(f'http://127.0.0.1:{server.server_port}/fixture.git', first, digest, lfs_asset)
                finally:
                    server.shutdown()
                    thread.join()

    def workflow(self, remote, first, digest, lfs_asset):
        owner, reviewer = app.test_client(), app.test_client()
        self.assertEqual(owner.get('/signup').status_code, 200)

        def post(client, route, **fields):
            with client.session_transaction() as session:
                fields['csrf'] = session['csrf']
            response = client.post(route, data=fields)
            self.assertEqual(response.status_code, 302, response.get_data(as_text=True)[:800])
            return response

        def page(client, route, *texts):
            response = client.get(route)
            self.assertEqual(response.status_code, 200)
            body = response.get_data(as_text=True)
            for text in texts:
                self.assertIn(text, body, f'Missing {text!r} in {route}')
            return body

        def patch(client, route, **fields):
            with client.session_transaction() as session:
                fields['csrf'] = session['csrf']
            response = client.post(route, data=fields, headers={'Accept': 'application/json'})
            self.assertEqual(response.status_code, 200, response.get_data(as_text=True)[:800])
            return response.json

        for client, user in ((owner, 'owner'), (reviewer, 'reviewer')):
            client.get('/signup')
            post(client, '/signup', name=user, password='sample-secret')
            client.get('/')
        def wait_import(route, expected):
            endpoint = '/imports/' + route.split('new_repo=')[1]
            for _ in range(150):
                result = owner.get(endpoint).json
                if result['state'] in ('ready', 'failed'):
                    break
                time.sleep(.1)
            self.assertEqual(result['state'], expected, result)
            return result

        limited = post(owner, '/repos', url=remote, mode='limit', limit=1)
        self.assertIn('filtering', wait_import(limited.location, 'failed')['stage'])
        page(owner, '/', 'Try again', 'Full clone')
        queued = post(owner, '/repos', url=remote, mode='full')
        self.assertEqual(post(owner, '/repos', url=remote, mode='full').location, queued.location)
        result = wait_import(queued.location, 'ready')
        storage = owner.get(result['storage_url']).json
        self.assertGreater(storage['total'], 0)
        self.assertEqual(storage['mode'], 'Full clone')
        home = page(owner, '/', 'Jira settings', 'Revision #1', 'Search reviews',
                    'All requesters', 'All states', 'data-clear-filters>Reset</a>', 'All authors', 'All branches')
        self.assertNotIn('selected>owner', home)
        self.assertNotIn('selected>Open', home)
        self.assertNotIn('data-edit-commit', home)
        self.assertEqual(home.count('data-pick-commit'), 1)
        import re
        repo = re.search(r'<option value="([a-f0-9]+)"', home)[1]
        choices = owner.get(f'/repos/{repo}/commits?q=First+change').json['commits']
        self.assertEqual([item['oid'] for item in choices], [first])
        self.assertEqual(choices[0]['author'], 'Fixture')
        self.assertTrue(choices[0]['branch'])
        self.assertTrue(choices[0]['date'])
        archived_commit = owner.get(f'/repos/{repo}/commits?q=archive-point').json['commits']
        self.assertEqual([item['subject'] for item in archived_commit], ['Archived snapshot'])
        picker = owner.get(f'/repos/{repo}/commits?filters=1&branch=first').json
        self.assertEqual({item['subject'] for item in picker['commits']}, {'First change', 'Base'})
        self.assertIn('gaps', picker['branches'])
        author = 'Intervening <fixture@example.com>'
        self.assertIn(author, picker['authors'])
        filters = dict(author=author, branch='gaps', q='omitted')
        self.assertEqual([c['subject'] for c in owner.get(f'/repos/{repo}/commits',
                         query_string=filters).json['commits']], ['Omitted commit'])
        filters.update(branch='topic', q=self.gapped[1])
        self.assertFalse(owner.get(f'/repos/{repo}/commits', query_string=filters).json['commits'])
        refreshed = patch(reviewer, f'/repos/{repo}/fetch', force='1')
        self.assertIsNone(refreshed['error'])
        self.assertIsInstance(refreshed['checked'], int)
        post(owner, '/settings/jira', jira_url='https://nightingames.atlassian.net/')
        url = post(owner, '/reviews', title='**Compare the file** F0-252', repo=repo, commits=[first]).location
        self.assertTrue(url.startswith('/reviews/'))
        first_view = page(owner, url, 'original', 'second snapshot', 'second.txt',
                          f'#1 · {first[:8]} · First change', 'Owners', 'id="revision-dialog"',
                          'File outline', 'Show full file', 'In review for', 'Updated', 'data-gap="1"',
                          '<strong>Compare the file</strong>', 'https://nightingames.atlassian.net/browse/F0-252')
        self.assertNotIn('id="revision-dialog"', page(reviewer, url))
        with reviewer.session_transaction() as session:
            for action in ('approve', 'deny', 'archive-review'):
                self.assertEqual(reviewer.post(url, data=dict(csrf=session['csrf'], action=action)).status_code, 403)
        self.assertNotIn('Another changed file', first_view)
        cached = Path(state.name) / 'repos' / f'{repo}.git' / 'lfs' / 'objects' / digest[:2] / digest[2:4] / digest
        cached.parent.mkdir(parents=True, exist_ok=True)
        cached.write_bytes(lfs_asset)
        page(owner, url + '?fragment=1&path=z_large.png', 'Download Base · LFS')
        with owner.get(url + '/lfs/0?path=z_large.png') as response:
            self.assertEqual(response.data, lfs_asset)
            self.assertIn('attachment', response.headers['Content-Disposition'])
        self.assertEqual(owner.get(url + '/lfs/1?path=z_large.png').status_code, 404)
        self.assertEqual(owner.get(url + '/lfs/0?path=example.txt').status_code, 404)
        self.assertNotIn('Context line 10', first_view)
        page(owner, url + '?fragment=1&path=example.txt&gap=1', 'Context line 10', 'data-expanded-gap')
        page(owner, url + '?fragment=1&path=example.txt&gap=2', 'Context line 30')
        self.assertEqual(owner.get(url + '?fragment=1&path=example.txt&gap=99').status_code, 404)
        page(owner, '/', 'In review for', 'Updated')
        page(owner, url + '?fragment=1&path=second.txt',
             'Another changed file', 'data-line="1"')
        for path, label in (('z_asset.uasset', 'Unreal Engine binary asset'), ('z_photo.jpeg', 'JPEG image'),
                            ('z_texture.PNG', 'PNG image'), ('z_unknown.bin', 'Binary file')):
            html = page(owner, f'{url}?fragment=1&path={path}', 'Line diff unavailable', label, '+ File comment')
            self.assertNotIn('data-line=', html)
            page(owner, f'{url}?fragment=1&full=1&path={path}', 'Line diff unavailable', label)
        candidates = owner.get(url + '/revision-commits').json['commits']
        self.assertEqual([item['subject'] for item in candidates], ['Second change'])
        post(reviewer, url, action='join')
        post(reviewer, url, action='vote', vote='-1')
        page(reviewer, url, 'Approve review')
        post(reviewer, url, action='approve')
        page(owner, url, 'Approved by reviewer', 'Thumbs up (1)', 'Thumbs down (0)')
        post(reviewer, url, action='revision', commits=[candidates[0]['oid']])
        page(owner, url + '?old=1&new=2', 'second snapshot', 'third snapshot', '· Second change')
        page(owner, url, 'Approved by reviewer')
        for side, content in ((1, 'On the left'), (2, 'On the right')):
            post(reviewer, url, action='comment', side=side, line=1, comment=content,
                 old=1, new=2, path='example.txt')
        page(owner, url + '?old=1&new=2', 'On the left', 'On the right')
        self.assertNotIn('On the left', page(owner, url + '?old=0&new=2'))
        post(owner, url, action='state', comment_id=1, value='addressed')
        post(owner, url, action='read:1', comment_id=1)
        response = post(reviewer, url, action='reply', comment_id=1, comment='Reply on the left',
                        old=1, new=2, path='example.txt')
        self.assertTrue(response.location.endswith('#reply-1'))
        self.assertEqual(patch(reviewer, url, action='state:resolved', comment_id=1, reply_id=1),
                         {'state': 'resolved'})
        self.assertEqual(patch(owner, url, action='read:1', comment_id=1, reply_id=1), {'read': True})
        page(owner, url + '?tab=comments', 'id="reply-1" class="reply is-read"', 'title="Approved"')
        self.assertEqual(patch(owner, url, action='state:none', comment_id=1, reply_id=1), {'state': 'none'})
        self.assertNotIn('comment is-read" id="comment-1"',
                         page(owner, url + '?old=1&new=2', 'Reply on the left', '<time datetime='))
        post(owner, url, action='archive:1', comment_id=1)
        self.assertNotIn('On the left', page(owner, url + '?tab=comments'))
        page(owner, url + '?tab=comments&archive=1', 'On the left', 'Reply on the left', 'Restore', 'Addressed')
        page(reviewer, url + '?tab=comments', 'On the left')
        post(owner, url, action='archive', comment_id=1, value='0')
        post(owner, url, action='read:1', comment_id=1)
        page(owner, url + '?tab=comments', 'On the left', 'is-read')
        self.assertEqual(patch(owner, url, action='file-read', old=1, new=2, file='example.txt', value='1'),
                         {'read': True})
        page(owner, url + '?old=1&new=2', 'file-read')
        page(owner, url + '?tab=commits&old=1&new=2', 'Second change')
        page(owner, url + '?tab=activity', 'published #2', 'approved the review')
        page(owner, url + '?all_files=1', 'stable.txt')
        page(owner, url + '?old=1&new=2&path=stable.txt', 'Stable line 19', 'data-line="19"')
        post(reviewer, url, action='comment', side=2, line=19,
             comment='On an unchanged line', old=1, new=2, path='stable.txt', full='1')
        page(owner, url + '?old=1&new=2&path=stable.txt', 'On an unchanged line')
        post(reviewer, url, action='comment', side=2, comment='Whole-file discussion', kind='comment',
             old=1, new=2, path='stable.txt')
        html = page(reviewer, url + '?tab=comments', 'Whole-file discussion')
        plain = html.split('id="comment-4"', 1)[1].split('</article>', 1)[0]
        self.assertIn('title="No task"', plain)
        self.assertIn('data-set-status="open"', plain)
        post(reviewer, url, action='leave')
        page(reviewer, url, 'id="revision-dialog"')
        fallback = post(reviewer, '/reviews', repo=repo, commits=[candidates[0]['oid']]).location
        page(owner, fallback, '<h1>Second change</h1>')
        self.assertNotIn('View review', page(owner, '/', 'Compare the file', 'Second change'))
        reviewer_home = page(reviewer, '/?requester=2&state=open', 'Second change', '<option value="2" selected>reviewer</option>')
        self.assertNotIn('<strong>Compare the file</strong>', reviewer_home)
        page(owner, '/?requester=&state=', '<strong>Compare the file</strong>', 'Second change')
        matches = page(owner, f'/?repo={repo}&requester=1&state=approved&q=THE+FILE+F0-252',
                       '<strong>Compare the file</strong>')
        self.assertNotIn('Second change', matches)
        fragment = page(owner, f'/?fragment=reviews&repo={repo}&requester=1&state=approved&q=F0-252',
                        '<strong>Compare the file</strong>', 'badge approved', 'href="' + url + '"')
        self.assertNotIn('Second change', fragment)
        self.assertNotIn('<form', fragment)
        page(owner, '/?fragment=reviews&state=denied', 'No matching reviews.')
        page(owner, '/?fragment=reviews', 'Compare the file', 'Second change')
        page(owner, f'/?repo={repo}&requester=2&state=approved', 'No matching reviews.')
        page(owner, '/?q=missing+title', 'No matching reviews.')
        post(reviewer, url, action='comment', side=2, path='example.txt', kind='comment',
             comment='**Bold** F0-253 `F0-254` [link](https://example.com) <script>alert(1)</script>')
        rendered = page(owner, url + '?tab=comments', '<strong>Bold</strong>', '<code>F0-254</code>',
                        'https://nightingames.atlassian.net/browse/F0-253', 'href="https://example.com"', '&lt;script&gt;')
        self.assertNotIn('/browse/F0-254', rendered)
        post(reviewer, url, action='comment', side=2, path='z_asset.uasset', kind='comment',
             comment='Whole-file comment on the asset')
        page(owner, url + '?path=z_asset.uasset', 'Line diff unavailable', 'Whole-file comment on the asset')
        lamp = page(owner, url + '?fragment=1&path=z_lamp.uasset',
                    'External actor', 'RelativeLocation', 'X 2', '1 changed field')
        key = re.search(r'data-asset-key="([a-f0-9]+)"', lamp)[1]
        post(reviewer, url, action='comment', side=1, old=0, new=1, path='z_lamp.uasset',
             asset_key=key, comment='Check the light location')
        page(owner, url + '?old=1&new=2&path=z_lamp.uasset', 'Check the light location',
             'No changes in decoded fields')
        self.assertNotIn('Check the light location', page(owner, url + '?path=z_lamp.uasset'))
        page(owner, url + '?tab=comments', 'Root / RelativeLocation')
        light = page(owner, url + '?fragment=1&path=z_light.uasset',
                     'Blueprint', 'data-graph-data', 'data-bp-side="both" aria-pressed="true"',
                     'Choose functions', 'Choose macros', 'Choose event graph', 'SpotLightComponent')
        self.assertNotIn('bp-unchanged', light)
        self.assertNotIn('← VariableGet', light)
        graphs = [json.loads(data) for data in re.findall(r'data-graph-data>(.*?)</script>', light)]
        event = next(g for g in graphs if g['0'])
        pin = event['0'][1]['pins'][0]['key']
        self.assertEqual(event['0'][0]['pins'][0]['links'], [pin])
        self.assertEqual(event['2'][1]['pins'][0]['default'], '7')
        self.assertIn(f'data-edit="{pin}" data-state="edited"', light)
        post(owner, url, action='comment', side=0, path='z_light.uasset',
             asset_key=pin, comment='Check the original pin')
        light = page(reviewer, url + '?path=z_light.uasset', 'Check the original pin',
                     f'data-bp-thread="{pin}" data-side="0"', 'In · Input')
        self.assertEqual(light.count('Check the original pin'), 1)
        self.assertNotIn('Check the original pin', page(reviewer, url + '?path=z_light.uasset&old=1&new=2'))
        post(reviewer, url, action='comment', side=1, old=1, new=2, path='z_light.uasset',
             asset_key=pin, comment='Unchanged pin thread')
        page(reviewer, url + '?path=z_light.uasset&old=1&new=2', 'Unchanged pin thread',
             f'data-bp-thread="{pin}" data-side="1"')
        with owner.session_transaction() as session:
            data = dict(csrf=session['csrf'], action='comment', side=0, comment='Invalid',
                        asset_key=pin, path='z_lamp.uasset')
        self.assertEqual(owner.post(url, data=data).status_code, 400)
        self.assertEqual(owner.post(url, data=dict(data, asset_key=key, line=1)).status_code, 400)

        for asset, kind, field in (('material', 'Material', 'DefaultValue'),
                                   ('instance', 'Material instance', 'Tint'),
                                   ('collection', 'Material parameter collection', 'Light'),
                                   ('data', 'Data asset', 'Stats.Health')):
            path = f'z_{asset}.uasset'
            html = page(owner, url + '?fragment=1&path=' + path, kind, field, '1 changed field')
            if asset == 'material':
                key = re.search(r'data-edit="([a-f0-9]+)" data-state="edited"', html)[1]
                self.assertIn('data-graph-data', html)
            else:
                key = re.search(r'data-asset-key="([a-f0-9]+)"', html)[1]
                self.assertIn('unchanged field', html)
            added = patch(reviewer, url, action='comment', side=0, path=path, asset_key=key,
                          comment='Review ' + field, kind='comment')
            self.assertEqual(added['asset_field'], field)
            page(owner, url + '?path=' + path, 'Review ' + field)
            self.assertNotIn('Review ' + field, page(owner, url + '?old=1&new=2&path=' + path))
            if asset == 'collection':
                renamed = patch(reviewer, url, action='comment', old=0, new=1, side=1, path=path, asset_key=key,
                                comment='Review renamed parameter', kind='comment')
                self.assertEqual(renamed['asset_field'], 'Intensity')
                page(owner, url + '?old=1&new=2&path=' + path, 'Review renamed parameter')

        # Async writes return just the new item, including tools for its exact parent.
        added = patch(reviewer, url, action='comment', side=0, path='z_light.uasset',
                      asset_key=pin, comment='New pin **note**', kind='comment')
        self.assertIn('<strong>note</strong>', added['html'])
        self.assertEqual(added['asset_field'], 'In · Input')
        self.assertNotIn('<html', added['html'])
        root = int(re.search(r'id="comment-(\d+)"', added['html'])[1])
        first = patch(owner, url, action='reply', comment_id=root, comment='First child')
        parent = int(re.search(r'id="reply-(\d+)"', first['html'])[1])
        patch(owner, url, action='reply', comment_id=root, comment='Sibling')
        patch(owner, url, action='read:1', comment_id=root, reply_id=parent)
        patch(owner, url, action='read:1', comment_id=root)
        nested = patch(reviewer, url, action='reply', comment_id=root, reply_id=parent, comment='Nested')
        self.assertIn(f'href="#reply-{parent}"', nested['html'])
        self.assertIn('title="No task"', nested['html'])
        child = int(re.search(r'id="reply-(\d+)"', nested['html'])[1])
        patch(owner, url, action='reply', comment_id=root, reply_id=child, comment='Third level')
        edit = patch(reviewer, url, action='edit', comment_id=root, reply_id=child,
                     comment='**Revised** F0-255 <script>bad()</script>')
        self.assertTrue(edit['edited'])
        self.assertIn('<strong>Revised</strong>', edit['html'])
        self.assertIn('/browse/F0-255', edit['html'])
        self.assertNotIn('<script>', edit['html'])
        patch(reviewer, url, action='edit', comment_id=root, comment='Edited root')
        with owner.session_transaction() as session:
            data = dict(csrf=session['csrf'], comment_id=root, action='edit', comment='Wrong author')
        self.assertEqual(owner.post(url, data=data).status_code, 403)
        self.assertEqual(owner.post(url, data=dict(data, reply_id=child)).status_code, 403)
        self.assertEqual(owner.post(url, data=dict(data, action='reply', reply_id=1)).status_code, 404)
        with reviewer.session_transaction() as session:
            data.update(csrf=session['csrf'], reply_id=child)
        for invalid in (data, dict(data, version=edit['version'], comment='   ')):
            self.assertEqual(reviewer.post(url, data=invalid, headers={'Accept':'application/json'}).status_code, 422)
        html = page(owner, url + '?tab=comments', 'Edited root', 'data-depth="3"', '(edited)')
        branch = html.split(f'id="comment-{root}"', 1)[1].split('</article>', 1)[0]
        self.assertLess(branch.index('Third level'), branch.index('Sibling'))
        self.assertNotIn('is-read', branch)
        self.assertIn('<strong>Revised</strong>', branch)
        patch(reviewer, url, action='edit', comment_id=root, reply_id=child, version=edit['version'],
              comment='Edited again')
        page(owner, url + '?path=z_light.uasset', 'Edited again', 'Third level')
        page(owner, url + '?tab=activity', 'edited a comment on z_light.uasset')

        for action, state_name in [('deny', 'denied'), ('archive-review', 'archived'), ('reopen', 'open')]:
            post(owner, url, action=action)
            page(owner, '/?state=' + state_name, 'Compare the file')
            page(owner, url, f'badge {state_name}')
        self.assertNotIn('Compare the file', page(owner, '/?state=approved'))
        a, b, c, d, e, f = self.gapped
        with owner.session_transaction() as session:
            for invalid in ([], [a, a], [a, candidates[0]['oid']]):
                response = owner.post('/reviews', data=dict(csrf=session['csrf'], repo=repo, commits=invalid),
                                      headers={'Accept': 'application/json'})
                self.assertEqual(response.status_code, 422)
        selected = patch(owner, '/reviews', repo=repo, commits=[c, a])['url']
        html = page(owner, selected + '?full=1', 'Selected A', 'Selected C', 'Context line 12',
                    '2 commits', self.base[:8], 'End selection')
        for omitted in ('skipped.txt', 'Skipped B', 'without highlighting'):
            self.assertNotIn(omitted, html)
        history = page(owner, selected + '?tab=commits', a[:8], c[:8], 'Start selection')
        self.assertNotIn('Omitted commit', history)
        self.assertNotIn(b[:8], history)
        patch(owner, selected, action='revision', commits=[e, d])
        conflict = page(owner, selected + '?old=1&new=2', 'without highlighting', 'Depends on B',
                        'Context line 12', 'data-line="30"')
        for absent in ('diff-cell add', 'diff-cell delete', 'skipped.txt', '&lt;&lt;&lt;&lt;&lt;&lt;&lt;'):
            self.assertNotIn(absent, conflict)
        page(owner, selected + '?old=1&new=2&path=second.txt&fragment=1', 'diff-cell add', 'Clean change')
        graph = page(owner, selected + '?old=1&new=2&path=z_light.uasset&fragment=1',
                     'without highlighting', 'data-graph-data', 'File states')
        self.assertNotIn('data-edit=', graph)
        deleted = page(owner, selected + '?old=1&new=2&path=stable.txt&fragment=1',
                       'without highlighting', 'Stable line 20')
        self.assertNotIn('diff-cell delete', deleted)
        patch(owner, selected, action='comment', side=2, line=12, old=1, new=2,
              path='example.txt', comment='Discuss this file state')
        page(owner, selected + '?old=1&new=2', 'Discuss this file state')
        patch(owner, selected, action='revision', commits=[f])
        self.assertNotIn('without highlighting', page(owner, selected + '?old=2&new=3', 'diff-cell add', 'Final edit'))
        page(owner, selected + '?old=0&new=3', 'without highlighting', 'Final edit')
        root_review = patch(owner, '/reviews', repo=repo, commits=[self.base])['url']
        page(owner, root_review, 'Empty repository', 'diff-cell add')


if __name__ == '__main__':
    unittest.main()
