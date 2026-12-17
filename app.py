import hmac
import os
import re
import secrets
import sqlite3
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import unquote, urlsplit

from flask import Flask, abort, flash, g, jsonify, redirect, render_template, request, send_file, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash

import gitrepo
import lfs
import repo_import
import revisions as selection
import rich_text
import ue_diff

ROOT = Path(__file__).parent
DATA = Path(os.environ.get('REVIEW_DATA', ROOT / 'data'))
DATA.mkdir(parents=True, exist_ok=True)
(DATA / 'repos').mkdir(exist_ok=True)
secret = DATA / 'session-secret'
if not secret.exists():
    candidate = DATA / f'.secret-{uuid.uuid4().hex}'
    candidate.write_text(secrets.token_hex(32), encoding='ascii')
    try:
        candidate.chmod(0o600)
        os.link(candidate, secret)
    except FileExistsError:
        pass
    finally:
        candidate.unlink()
app = Flask(__name__)
app.add_template_filter(rich_text.plain_title)
app.add_template_filter(gitrepo.binary_format)
app.add_template_filter(repo_import.mode_label)
app.config.update(SECRET_KEY=secret.read_text(), MAX_CONTENT_LENGTH=64_000,
                  SESSION_COOKIE_NAME=os.getenv('REVIEW_COOKIE_NAME', 'session'),
                  SESSION_COOKIE_SAMESITE='Lax', SESSION_COOKIE_HTTPONLY=True,
                  SESSION_COOKIE_SECURE=os.getenv('REVIEW_SECURE_COOKIE') == '1')

with sqlite3.connect(DATA / 'review.db', timeout=20) as database:
    database.execute('PRAGMA journal_mode=WAL')
    database.executescript((ROOT / 'schema.sql').read_text(encoding='utf-8-sig'))
    database.execute('BEGIN IMMEDIATE')
    if not any(column[1] == 'state' for column in database.execute('PRAGMA table_info(reviews)')):
        database.execute("""ALTER TABLE reviews ADD COLUMN state TEXT NOT NULL DEFAULT 'open'
                            CHECK(state IN ('open','approved','denied','archived'))""")
        database.execute("UPDATE reviews SET state='approved' WHERE approved_by IS NOT NULL")
    if not any(column[1] == 'is_task' for column in database.execute('PRAGMA table_info(comments)')):
        database.execute('ALTER TABLE comments ADD COLUMN is_task INTEGER NOT NULL DEFAULT 1 CHECK(is_task IN (0,1))')
    if not any(column[1] == 'asset_key' for column in database.execute('PRAGMA table_info(comments)')):
        database.execute('ALTER TABLE comments ADD COLUMN asset_key TEXT')
        database.execute('ALTER TABLE comments ADD COLUMN asset_label TEXT')
    if not any(column[1] == 'state' for column in database.execute('PRAGMA table_info(comment_replies)')):
        database.execute("ALTER TABLE comment_replies ADD COLUMN state TEXT NOT NULL DEFAULT 'none'")
    if not any(column[1] == 'parent' for column in database.execute('PRAGMA table_info(comment_replies)')):
        database.execute('ALTER TABLE comment_replies ADD COLUMN parent INTEGER REFERENCES comment_replies(id)')
    for table in ('comments', 'comment_replies'):
        if not any(column[1] == 'edited' for column in database.execute(f'PRAGMA table_info({table})')):
            database.execute(f'ALTER TABLE {table} ADD COLUMN edited TEXT')
    if any(column[1] == 'name' for column in database.execute('PRAGMA table_info(repos)')):
        database.execute('ALTER TABLE repos DROP COLUMN name')


@app.template_filter('display_time')
def display_time(value):
    if not value:
        return ''
    return datetime.fromisoformat(value).strftime('%d %b %Y, %H:%M UTC')


@app.template_filter('revision_label')
def revision_label(number):
    return f'#{number}' if number else 'Base'


@app.template_filter('activity_text')
def activity_text(text):
    return re.sub(r'^(published|approved) (?:revision |x)([0-9]+)$', r'\1 #\2', text)


@app.template_filter('review_age')
def review_age(value):
    minutes = max(0, int((datetime.now(timezone.utc) - datetime.fromisoformat(value).replace(
        tzinfo=timezone.utc)).total_seconds() // 60))
    if minutes >= 1440:
        return f'{minutes // 1440}d'
    if minutes >= 60:
        return f'{minutes // 60}h'
    return f'{minutes}m' if minutes else '<1m'


REVIEW_TIMES = '''(SELECT created FROM events WHERE review=reviews.id ORDER BY id LIMIT 1) AS opened,
                  (SELECT created FROM events WHERE review=reviews.id ORDER BY id DESC LIMIT 1) AS updated'''


def db():
    if 'db' not in g:
        g.db = sqlite3.connect(DATA / 'review.db', timeout=20)
        g.db.row_factory = sqlite3.Row
        g.db.execute('PRAGMA foreign_keys=ON')
    return g.db


@app.teardown_appcontext
def close_db(_error):
    if 'db' in g:
        g.db.close()


def one(sql, *args):
    return db().execute(sql, args).fetchone()


def rows(sql, *args):
    return db().execute(sql, args).fetchall()


def jira_origin():
    if 'jira_origin' not in g:
        setting = one("SELECT value FROM workspace_settings WHERE key='jira_origin'")
        g.jira_origin = setting['value'] if setting else ''
    return g.jira_origin


@app.template_filter('markdown')
def markdown(text, inline=False):
    return rich_text.render(text, jira_origin(), inline)


@app.template_filter('repo_name')
def repo_name(value):
    return unquote(urlsplit(value).path.rstrip('/').rsplit('/', 1)[-1]).removesuffix('.git') or value


def field(name, limit=500):
    value = request.form.get(name, '').strip()
    if not value or len(value) > limit:
        raise ValueError(f'Provide {name} (up to {limit} characters).')
    return value


@app.before_request
def identify():
    if request.endpoint in ('static', 'health'):
        return
    g.user = one('SELECT id,name FROM users WHERE id=?', session.get('user'))
    if request.method == 'POST':
        token = session.get('csrf')
        if not token or not hmac.compare_digest(token, request.form.get('csrf', '')):
            abort(400, 'Invalid form token. Reload the page and retry.')
    session.setdefault('csrf', secrets.token_urlsafe(24))
    if not g.user and request.endpoint not in ('signin', 'signup'):
        return redirect(url_for('signin'))


@app.get('/health')
def health():
    return 'ok'


@app.route('/signin', methods=['GET', 'POST'])
@app.route('/signup', methods=['GET', 'POST'], endpoint='signup')
def signin():
    signup = request.endpoint == 'signup'
    if request.method == 'POST':
        try:
            name = field('name', 40)
            password = request.form.get('password', '')
            if signup:
                code = os.getenv('REVIEW_INVITE_CODE', '')
                if code and not hmac.compare_digest(code, request.form.get('invite', '')):
                    raise ValueError('The invite code is incorrect.')
                if not re.fullmatch(r'[A-Za-z0-9._-]{2,40}', name) or not 8 <= len(password) <= 128:
                    raise ValueError('Use a username with 2–40 letters, digits, dots, dashes or underscores and a password of 8–128 characters.')
                with db():
                    db().execute('INSERT INTO users(name,password) VALUES (?,?)',
                                 (name, generate_password_hash(password)))
            user = one('SELECT * FROM users WHERE name=?', name)
            if not user or len(password) > 128 or not check_password_hash(user['password'], password):
                raise ValueError('Invalid username or password.')
            session.clear()
            session['user'] = user['id']
            return redirect(url_for('home'))
        except sqlite3.IntegrityError:
            flash('That username is already in use.')
        except ValueError as exc:
            flash(str(exc))
    return render_template('auth.html', signup=signup, invite=bool(os.getenv('REVIEW_INVITE_CODE')))


@app.post('/logout')
def logout():
    session.clear()
    return redirect(url_for('signin'))


@app.get('/')
def home():
    query = request.args.get('q', '').strip()[:120]
    repo = request.args.get('repo', '')
    requester = request.args.get('requester', type=int)
    state = request.args.get('state', '')
    reviews = rows(f'''SELECT reviews.*,repos.url repo_url,users.name requester,{REVIEW_TIMES}
                       FROM reviews JOIN repos ON repos.id=reviews.repo
                       JOIN users ON users.id=reviews.owner
                       WHERE (?='' OR reviews.repo=?) AND (? IS NULL OR reviews.owner=?)
                         AND (?='' OR reviews.state=?)
                       ORDER BY reviews.id DESC''', repo, repo, requester, requester, state, state)
    if query:
        needle = query.casefold()
        reviews = [review for review in reviews if needle in rich_text.plain_title(review['title']).casefold()]
    filtered = bool(query or repo or requester or state)
    if request.args.get('fragment') == 'reviews':
        return render_template('review_list.html', reviews=reviews, filtered=filtered)
    repos = sorted(rows('SELECT id,url FROM repos'), key=lambda r: (repo_name(r['url']).casefold(), r['url']))
    requesters = rows('''SELECT id,name FROM users WHERE id=? OR id IN (SELECT owner FROM reviews)
                         ORDER BY name''', g.user['id'])
    imports = rows("""SELECT * FROM repo_imports WHERE state IN ('queued','running')
                      OR (state='failed' AND owner=?) ORDER BY created,rowid""", g.user['id'])
    return render_template('home.html', repos=repos, imports=imports, reviews=reviews, requesters=requesters, query=query,
                           selected_repo=repo, selected_requester=requester, selected_state=state, filtered=filtered,
                           new_repo=request.args.get('new_repo', ''), jira_url=jira_origin())


@app.post('/settings/jira')
def configure_jira():
    url = request.form.get('jira_url', '').strip().rstrip('/')
    try:
        if url:
            parts = urlsplit(url)
            if (len(url) > 250 or re.search(r'[\s\x00-\x1f\\]', url) or parts.scheme != 'https'
                    or not parts.hostname or parts.path or parts.query or parts.fragment or parts.username is not None):
                raise ValueError()
            _ = parts.port
        with db():
            db().execute("INSERT INTO workspace_settings VALUES ('jira_origin',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (url,))
        flash('Jira URL saved.' if url else 'Jira links turned off.')
    except ValueError:
        flash('Enter a Jira HTTPS origin such as https://example.atlassian.net.')
    return redirect(url_for('home'))


def repo_path(repo_id):
    return DATA / 'repos' / f'{repo_id}.git'


@app.post('/repos')
def add_repo():
    try:
        url = gitrepo.remote_url(field('url', 2048))
        spec = repo_import.filter_spec(request.form.get('mode', 'limit'), request.form.get('limit', type=int))
        with db():
            db().execute('BEGIN IMMEDIATE')
            existing = one('SELECT id FROM repos WHERE url=?', url)
            if existing:
                return redirect(url_for('home', new_repo=existing['id']))
            db().execute("DELETE FROM repo_imports WHERE url=? AND state='failed'", (url,))
            db().execute("""INSERT INTO repo_imports(id,url,owner,filter_spec,state) VALUES (?,?,?,?,'queued')
                            ON CONFLICT(url) DO NOTHING""", (uuid.uuid4().hex, url, g.user['id'], spec))
            current = one('SELECT id FROM repo_imports WHERE url=?', url)
        repo_import.start(DATA)
        return redirect(url_for('home', new_repo=current['id']))
    except ValueError as exc:
        flash(str(exc))
        return redirect(url_for('home'))


@app.get('/imports/<job_id>')
def import_status(job_id):
    job = one('SELECT * FROM repo_imports WHERE id=?', job_id)
    if not job:
        abort(404)
    return jsonify(state=job['state'], stage=job['stage'], percent=job['percent'],
                   commit_url=url_for('pick_commits', repo_id=job_id),
                   fetch_url=url_for('fetch_repo', repo_id=job_id),
                   storage_url=url_for('repo_storage', repo_id=job_id))


@app.post('/imports/<job_id>/cancel')
def cancel_import(job_id):
    with db():
        db().execute('BEGIN IMMEDIATE')
        job = one('SELECT * FROM repo_imports WHERE id=?', job_id)
        if not job or job['owner'] != g.user['id']:
            abort(403)
        if job['state'] in ('failed', 'queued'):
            db().execute('DELETE FROM repo_imports WHERE id=?', (job_id,))
        elif job['state'] == 'running':
            db().execute('UPDATE repo_imports SET cancel=1 WHERE id=?', (job_id,))
    return redirect(url_for('home'))


@app.get('/repos/<repo_id>/storage')
def repo_storage(repo_id):
    row = one('''SELECT repos.id,filter_spec FROM repos LEFT JOIN repo_imports ON repo_imports.id=repos.id
                 WHERE repos.id=?''', repo_id)
    if not row:
        abort(404)
    path = repo_path(repo_id)
    return jsonify(mode=repo_import.mode_label(row['filter_spec']), total=repo_import.disk_usage(path),
                   lfs=repo_import.disk_usage(path / 'lfs'))


@app.post('/repos/<repo_id>/fetch')
def fetch_repo(repo_id):
    if not one('SELECT id FROM repos WHERE id=?', repo_id):
        abort(404)
    now = int(time.time())
    force = request.form.get('force') == '1'
    with db():
        db().execute('BEGIN IMMEDIATE')
        cached = one('SELECT * FROM repo_refresh WHERE repo=?', repo_id)
        if cached and cached['started'] and now - cached['started'] < 45:
            return jsonify(pending=True), 202
        if cached and not force and cached['checked'] and now - cached['checked'] < 30:
            return jsonify(checked=cached['checked'], error=cached['error'])
        db().execute('''INSERT INTO repo_refresh(repo,started) VALUES (?,?)
                        ON CONFLICT(repo) DO UPDATE SET started=excluded.started''', (repo_id, now))
    error = None
    try:
        gitrepo.git('fetch', '--atomic', '--prune', '--tags', 'origin', '+refs/heads/*:refs/heads/*',
                    repo=repo_path(repo_id), timeout=25)
    except gitrepo.GitError:
        error = 'Could not refresh the remote. Showing locally available commits.'
    checked = int(time.time())
    with db():
        db().execute('UPDATE repo_refresh SET started=NULL,checked=?,error=? WHERE repo=? AND started=?',
                     (checked, error, repo_id, now))
    return jsonify(checked=checked, error=error)


def event(review_id, text):
    db().execute('INSERT INTO events(review,user,text) VALUES (?,?,?)',
                 (review_id, g.user['id'], text))


@app.post('/reviews')
def create_review():
    try:
        repo_id = field('repo')
        if not one('SELECT id FROM repos WHERE id=?', repo_id):
            abort(404)
        repo = repo_path(repo_id)
        revision = selection.build(repo, request.form.getlist('commits'))
        head = revision.commits[-1]
        title = request.form.get('title', '').strip()
        if len(title) > 120:
            raise ValueError('Keep the title to 120 characters.')
        if not title:
            title = gitrepo.subjects(repo, [head]).get(head, '')[:120].strip() or f'Review {head[:8]}'
        with db():
            review_id = db().execute(
                'INSERT INTO reviews(repo,title,owner) VALUES (?,?,?)',
                (repo_id, title, g.user['id'])).lastrowid
            selection.save(db(), repo, review_id, 1, revision)
            event(review_id, 'created the review')
        if request.accept_mimetypes.best == 'application/json':
            return jsonify(url=url_for('review', review_id=review_id))
        return redirect(url_for('review', review_id=review_id))
    except ValueError as exc:
        if request.accept_mimetypes.best == 'application/json':
            return jsonify(error=str(exc)), 422
        flash(str(exc))
        return redirect(url_for('home'))


def get_review(review_id):
    record = one(f'''SELECT reviews.*,repos.url repo_url, users.name approver,{REVIEW_TIMES}
                    FROM reviews JOIN repos ON repos.id=reviews.repo
                    LEFT JOIN users ON users.id=approved_by WHERE reviews.id=?''', review_id)
    if not record:
        abort(404)
    revisions = rows('''SELECT r.*, COUNT(c.oid) AS count,
                               COALESCE((SELECT oid FROM revision_commits WHERE review=r.review AND number=r.number
                                         ORDER BY position DESC LIMIT 1),r.oid) AS source
                        FROM revisions r LEFT JOIN revision_commits c ON c.review=r.review AND c.number=r.number
                        WHERE r.review=? GROUP BY r.number ORDER BY r.number''', review_id)
    return record, revisions


def selected(revisions, params):
    low = params.get('old', default=0, type=int)
    high = params.get('new', default=len(revisions)-1, type=int)
    if not 0 <= low < high < len(revisions):
        raise ValueError('Select an earlier and a later snapshot.')
    return low, high, revisions[low]['oid'], revisions[high]['oid']


def review_comments(review_id, archived, comment_id=None):
    where = 'c.id=?' if comment_id else 'COALESCE(m.archived,0)=?'
    return rows('''SELECT c.*,u.name,COALESCE(m.read,0) is_read,
                          CASE WHEN c.is_task THEN c.state ELSE 'none' END AS status
                   FROM comments c JOIN users u ON u.id=c.author
                   LEFT JOIN comment_marks m ON m.comment=c.id AND m.user=?
                   WHERE c.review=? AND ''' + where + ' ORDER BY c.id',
                g.user['id'], review_id, comment_id or archived)


def review_replies(review_id, reply_id=None):
    return rows('''SELECT r.*,u.name,r.state AS status,COALESCE(m.read,0) is_read,p.name parent_name
                   FROM comment_replies r JOIN users u ON u.id=r.author
                   JOIN comments c ON c.id=r.comment
                   LEFT JOIN comment_replies parent ON parent.id=r.parent
                   LEFT JOIN users p ON p.id=parent.author
                   LEFT JOIN reply_marks m ON m.reply=r.id AND m.user=?
                   WHERE c.review=?''' + (' AND r.id=?' if reply_id else '') + ' ORDER BY r.id',
                g.user['id'], review_id, *([reply_id] if reply_id else []))


def thread_replies(messages):
    # Flat preorder keeps both the template and browser DOM independent of thread depth.
    children = {}
    for reply in messages:
        children.setdefault((reply['comment'], reply['parent']), []).append(reply)
    threads = {}
    for (root, parent), siblings in children.items():
        if parent is not None:
            continue
        ordered = threads[root] = []
        stack = [(r, 1, False) for r in reversed(siblings)]
        while stack:
            reply, depth, hidden = stack.pop()
            ordered.append((reply, depth, hidden))
            stack.extend((child, depth + 1, hidden or reply['is_read'])
                         for child in reversed(children.get((root, reply['id']), ())))
    return threads


def review_owners(record):
    return {user['id']: user['name'] for user in rows('''SELECT id,name FROM users
        WHERE id=? OR id IN (SELECT user FROM review_owners WHERE review=?) ORDER BY name''',
        record['owner'], record['id'])}


def can_publish(record, owners):
    return g.user['id'] in owners or one('SELECT 1 FROM members WHERE review=? AND user=?',
                                        record['id'], g.user['id']) is not None


@app.get('/repos/<repo_id>/commits')
@app.get('/reviews/<int:review_id>/revision-commits')
def pick_commits(repo_id=None, review_id=None):
    after = None
    if review_id is not None:
        record, revisions = get_review(review_id)
        if not can_publish(record, review_owners(record)):
            abort(403)
        repo_id, after = record['repo'], revisions[-1]['source']
    elif not one('SELECT id FROM repos WHERE id=?', repo_id):
        abort(404)
    try:
        offset = max(0, min(request.args.get('offset', 0, type=int), 1000))
        repo = repo_path(repo_id)
        branch = request.args.get('branch', '')
        author = request.args.get('author', '')
        commits, next_offset = gitrepo.recent_commits(
            repo, request.args.get('q', '')[:160], offset, after, branch=branch, author=author)
        filters = gitrepo.commit_filters(repo) if request.args.get('filters') == '1' else {}
    except gitrepo.GitError as exc:
        return jsonify(error=str(exc)), 422
    return jsonify(commits=commits, next_offset=next_offset, **filters)


@app.get('/reviews/<int:review_id>/lfs/<int:side>')
def download_lfs(review_id, side):
    record, revisions = get_review(review_id)
    if side >= len(revisions):
        abort(404)
    path = request.args.get('path', '')
    repo = repo_path(record['repo'])
    oid = revisions[side]['oid']
    try:
        if not path or not gitrepo.has_file(repo, oid, path):
            abort(404)
        pointer = lfs.lookup(repo, oid, path)
        if not pointer:
            abort(404)
        result = send_file(lfs.materialize(repo, pointer), as_attachment=True,
                           download_name=Path(path).name, mimetype='application/octet-stream')
        result.headers['X-Content-Type-Options'] = 'nosniff'
        return result
    except gitrepo.GitError as exc:
        return str(exc), 502


@app.get('/reviews/<int:review_id>')
def review(review_id):
    record, revisions = get_review(review_id)
    tab = request.args.get('tab', 'files')
    if tab not in ('files', 'commits', 'activity', 'comments'):
        abort(404)
    archived = tab == 'comments' and request.args.get('archive') == '1'
    current, members = g.user['id'], rows(
        'SELECT m.*,u.name FROM members m JOIN users u ON u.id=m.user WHERE m.review=? ORDER BY u.name', review_id)
    member = next((person for person in members if person['user'] == current), None)
    all_comments = review_comments(review_id, int(archived))
    owners = review_owners(record)
    replies = thread_replies(review_replies(review_id))
    path, groups, paths, history, activity = '', [], [], [], []
    marked, inline = set(), {}
    outline, file_sides, gaps = [], set(), {}
    non_diffable = None
    pointers = {}
    asset = None
    all_files = request.args.get('all_files') == '1'
    full = request.args.get('full') == '1'
    fragment = tab == 'files' and request.args.get('fragment') == '1'
    try:
        low, high, before, after = selected(revisions, request.args)
        conflicts = {row['path'] for row in rows(
            'SELECT path FROM revision_conflicts WHERE review=? AND number>? AND number<=?',
            review_id, low, high)}
        repo = repo_path(record['repo'])
        if tab == 'files':
            changed = gitrepo.files(repo, before, after)
            visible = [c for c in all_comments if c['revision'] in (low, high)]
            paths = sorted(set(changed) | {c['path'] for c in visible})
            path = request.args.get('path', paths[0] if paths else '')
            if all_files and not fragment:
                outline = sorted(gitrepo.tree_files(repo, before) | gitrepo.tree_files(repo, after))
            if path:
                file_sides = {side for side, oid in ((low, before), (high, after))
                              if gitrepo.has_file(repo, oid, path)}
                if path not in paths:
                    if not file_sides:
                        abort(404)
                    paths.insert(0, path)
                full = full or path not in changed or path in conflicts
                for comment in visible:
                    if comment['path'] == path:
                        target = comment['asset_key'] or comment['line']
                        inline.setdefault((comment['revision'], target), []).append(comment)
                if path.lower().endswith('.uasset'):
                    sides = {s: oid for s, oid in ((low, before), (high, after)) if s in file_sides}
                    try:
                        asset = ue_diff.compare(repo, path, sides, inline, highlight=path not in conflicts)
                    except (ue_diff.Unsupported, gitrepo.GitError) as exc:
                        non_diffable = f'Unreal Engine binary asset. {exc}'
                else:
                    groups, non_diffable = gitrepo.comparison(repo, before, after, path, full)
                if non_diffable or any(entry and entry[1].startswith('version https://git-lfs.github.com/spec/')
                                       for _, lines in groups for pair in lines for entry in pair):
                    for side, oid in ((low, before), (high, after)):
                        if side in file_sides:
                            try:
                                pointer = lfs.lookup(repo, oid, path)
                            except gitrepo.GitError:
                                continue
                            if pointer:
                                pointers[side] = pointer
                    if pointers and not non_diffable:
                        groups, non_diffable = [], 'Git LFS asset'
                if not full and groups and high in file_sides:
                    gaps = gitrepo.context_gaps(repo, after, path, groups)
                if 'gap' in request.args:
                    gap = gaps.get(request.args.get('gap', type=int))
                    if not gap:
                        abort(404)
                    return render_template('diff_rows.html', context_rows=gitrepo.context_rows(repo, after, path, gap),
                                           review=record, low=low, high=high, tab=tab, path=path, full=True,
                                           inline=inline, owners=owners, replies=replies, archived=False,
                                           expanded_gap=True, all_files=all_files)
            marked = {row['path'] for row in rows(
                'SELECT path FROM file_marks WHERE review=? AND user=? AND old=? AND new=?',
                review_id, current, low, high)}
        elif tab == 'commits':
            history = selection.history(db(), repo, revisions, low, high)
        elif tab == 'activity':
            activity = rows('SELECT e.*,u.name FROM events e JOIN users u ON u.id=e.user WHERE review=? ORDER BY e.id DESC', review_id)
        subjects = (gitrepo.subjects(repo, [r['source'] for r in revisions])
                    if not fragment and tab in ('files', 'commits') else {})
    except ValueError as exc:
        if fragment:
            return str(exc), 422
        flash(str(exc))
        return redirect(url_for('review', review_id=review_id, tab='activity')) if tab != 'activity' else (str(exc), 400)
    return render_template('file_diff.html' if fragment else 'review.html',
                           review=record, revisions=revisions, low=low, high=high,
                           tab=tab, paths=paths, path=path, groups=groups, full=full, inline=inline,
                           non_diffable=non_diffable, asset=asset, pointers=pointers, conflicts=conflicts,
                           outline=outline if all_files else paths, all_files=all_files, file_sides=file_sides,
                           changed=changed if tab == 'files' else (), gaps=gaps,
                           marked=marked, history=history, activity=activity, members=members,
                           member=member, comments=all_comments, archived=archived, replies=replies,
                           owners=owners, may_publish=current in owners or member is not None, subjects=subjects)


def comment_fragment(record, revisions, comment_id, reply_id=None, asset_field=None):
    review_id = record['id']
    archived = request.form.get('archive') == '1'
    message = (review_replies(review_id, reply_id) if reply_id else
               review_comments(review_id, archived, comment_id))[0]
    html = render_template('comment_fragment.html', message=message, is_reply=bool(reply_id),
                           review=record, owners=review_owners(record), replies={}, archived=archived,
                           tab=request.form.get('tab', 'files'), path=request.form.get('path', ''),
                           low=request.form.get('old', 0, type=int),
                           high=request.form.get('new', len(revisions)-1, type=int),
                           full=request.form.get('full') == '1', all_files=request.form.get('all_files') == '1')
    return dict(html=html, asset_field=asset_field)


@app.post('/reviews/<int:review_id>')
def update_review(review_id):
    record, revisions = get_review(review_id)
    action, _, action_value = request.form.get('action', '').partition(':')
    user = g.user['id']
    repo = repo_path(record['repo'])
    anchor = None
    async_update = request.accept_mimetypes.best == 'application/json'
    update = None
    try:
        if action == 'revision':
            if not can_publish(record, review_owners(record)):
                abort(403)
            last = revisions[-1]
            revision = selection.build(repo, request.form.getlist('commits'), last)
            with db():
                db().execute('BEGIN IMMEDIATE')
                if not can_publish(record, review_owners(record)):
                    abort(403)
                latest = one('SELECT MAX(number) number FROM revisions WHERE review=?', review_id)
                if latest['number'] != last['number']:
                    raise ValueError('The review changed. Reload before adding a revision.')
                number = last['number'] + 1
                selection.save(db(), repo, review_id, number, revision)
                db().execute('INSERT OR IGNORE INTO review_owners(review,user) VALUES (?,?)', (review_id, user))
                event(review_id, f'published {revision_label(number)}')
            if async_update:
                return jsonify(url=url_for('review', review_id=review_id))
            return redirect(url_for('review', review_id=review_id))
        if action in ('join', 'leave', 'approve', 'deny', 'archive-review', 'reopen', 'vote'):
            with db():
                db().execute('BEGIN IMMEDIATE')
                member = one('SELECT vote FROM members WHERE review=? AND user=?', review_id, user)
                changed = True
                if action == 'join' and not member:
                    db().execute('INSERT INTO members(review,user) VALUES (?,?)', (review_id, user))
                    message = 'joined the review'
                elif action == 'leave' and member:
                    db().execute('DELETE FROM members WHERE review=? AND user=?', (review_id, user))
                    message = 'left the review'
                elif action == 'vote' and member:
                    vote = request.form.get('vote', type=int)
                    if vote not in (-1, 0, 1):
                        abort(400)
                    db().execute('UPDATE members SET vote=? WHERE review=? AND user=?', (vote, review_id, user))
                    message = {1:'gave a thumbs up', -1:'gave a thumbs down', 0:'cleared their vote'}[vote]
                elif action in ('approve', 'deny', 'archive-review', 'reopen'):
                    if not member and (action == 'approve' or user not in review_owners(record)):
                        abort(403)
                    state = {'approve':'approved', 'deny':'denied', 'archive-review':'archived', 'reopen':'open'}[action]
                    prior = one('SELECT state FROM reviews WHERE id=?', review_id)['state']
                    if action == 'approve' and prior in ('denied', 'archived'):
                        raise ValueError('Reopen the review before approving it.')
                    changed = prior != state
                    if changed:
                        db().execute('UPDATE reviews SET state=?,approved_by=? WHERE id=?',
                                     (state, user if state == 'approved' else None, review_id))
                    if action == 'approve' and changed:
                        db().execute('UPDATE members SET vote=1 WHERE review=? AND user=?', (review_id, user))
                    message = ('reopened' if state == 'open' else state) + ' the review'
                elif action == 'vote':
                    abort(403)
                else:
                    changed = False
                if changed:
                    event(review_id, message)
        elif action in ('comment', 'file-read'):
            low, high, before, after = selected(revisions, request.form)
            path = field('file' if action == 'file-read' and 'file' in request.form else 'path', 4000)
            available = gitrepo.files(repo, before, after)
            if (path not in available and not gitrepo.has_file(repo, before, path)
                and not gitrepo.has_file(repo, after, path)):
                abort(404)
            with db():
                if action == 'file-read':
                    key = (review_id, user, low, high, path)
                    value = request.form.get('value')
                    if value not in ('0', '1'):
                        abort(400)
                    if value == '1':
                        db().execute('INSERT OR IGNORE INTO file_marks VALUES (?,?,?,?,?)', key)
                    else:
                        db().execute('DELETE FROM file_marks WHERE review=? AND user=? AND old=? AND new=? AND path=?', key)
                    update = {'read': value == '1'}
                else:
                    side = request.form.get('side', type=int)
                    line = request.form.get('line', type=int)
                    asset_key = request.form.get('asset_key') or None
                    asset_label = None
                    if side not in (low, high) or (request.form.get('line') and not line):
                        abort(400)
                    if not gitrepo.has_file(repo, before if side == low else after, path):
                        abort(400, 'This file does not exist in the selected snapshot.')
                    if asset_key:
                        if line is not None or not path.lower().endswith('.uasset'):
                            abort(400)
                        try:
                            snapshot = ue_diff.read(repo, before if side == low else after, path)
                        except (ue_diff.Unsupported, gitrepo.GitError):
                            abort(400, 'The asset preview is unavailable.')
                        item = snapshot.fields.get(asset_key)
                        if not item:
                            abort(400, 'That field is outside the selected snapshot.')
                        asset_label = f'{item.group} / {item.label}'
                    elif line is not None:
                        column = int(side == high)
                        groups, _ = gitrepo.comparison(repo, before, after, path,
                                                       request.form.get('full') == '1' or path not in available)
                        if not any(pair[column] and pair[column][0] == line for _, lines in groups for pair in lines):
                            abort(400, 'That line is outside the selected snapshot.')
                    result = db().execute(
                        '''INSERT INTO comments(review,revision,path,line,asset_key,asset_label,author,body,is_task)
                           VALUES (?,?,?,?,?,?,?,?,?)''',
                        (review_id, side, path, line, asset_key, asset_label, user, field('comment', 12000),
                         int(request.form.get('kind', 'task') == 'task')))
                    anchor = f'comment-{result.lastrowid}'
                    event(review_id, f'commented on {path}')
                    if async_update:
                        update = comment_fragment(record, revisions, result.lastrowid,
                                                  asset_field=item.label if asset_key else None)
        elif action in ('state', 'read', 'archive', 'reply', 'edit'):
            comment = one('SELECT * FROM comments WHERE id=? AND review=?',
                          request.form.get('comment_id', type=int), review_id)
            if not comment:
                abort(404)
            reply_id = request.form.get('reply_id', type=int)
            if request.form.get('reply_id') and reply_id is None:
                abort(400)
            target = comment
            if reply_id is not None:
                target = one('SELECT * FROM comment_replies WHERE id=? AND comment=?', reply_id, comment['id'])
                if not target:
                    abort(404)
            value = action_value or request.form.get('value')
            with db():
                if action == 'state':
                    if target['author'] != user and user not in review_owners(record):
                        abort(403)
                    if value not in ('none', 'open', 'addressed', 'resolved'):
                        abort(400)
                    if reply_id is None:
                        db().execute('UPDATE comments SET state=?,is_task=? WHERE id=?',
                                     ('open' if value == 'none' else value, int(value != 'none'), comment['id']))
                    else:
                        db().execute('UPDATE comment_replies SET state=? WHERE id=?', (value, reply_id))
                    label = {'none': 'no task', 'open': 'not addressed', 'addressed': 'addressed', 'resolved': 'approved'}[value]
                    event(review_id, f'changed a comment status to {label}')
                    update = {'state': value}
                elif action == 'edit':
                    if target['author'] != user:
                        abort(403)
                    body = field('comment', 12000)
                    table = 'comment_replies' if reply_id else 'comments'
                    edited = target['edited']
                    conflict = 'This comment changed elsewhere. Copy your draft and reopen the review.'
                    if (request.form.get('version') or None) != edited:
                        raise ValueError(conflict)
                    if body != target['body']:
                        edited = datetime.now(timezone.utc).replace(tzinfo=None).isoformat(' ')
                        result = db().execute(f'UPDATE {table} SET body=?,edited=? WHERE id=? AND edited IS ?',
                                              (body, edited, target['id'], target['edited']))
                        if not result.rowcount:
                            raise ValueError(conflict)
                        event(review_id, f'edited a comment on {comment["path"]}')
                    anchor = f'reply-{reply_id}' if reply_id else f'comment-{comment["id"]}'
                    update = dict(html=markdown(body), source=body, version=edited, edited=display_time(edited))
                elif action == 'reply':
                    result = db().execute('INSERT INTO comment_replies(comment,parent,author,body,state) VALUES (?,?,?,?,?)',
                                          (comment['id'], reply_id, user, field('comment', 12000),
                                           'open' if request.form.get('kind') == 'task' else 'none'))
                    anchor = f'reply-{result.lastrowid}'
                    db().execute('UPDATE comment_marks SET read=0 WHERE comment=?', (comment['id'],))
                    if reply_id:
                        db().execute('''WITH RECURSIVE ancestors(id) AS (
                                            SELECT ? UNION ALL
                                            SELECT r.parent FROM comment_replies r JOIN ancestors a ON r.id=a.id
                                            WHERE r.parent IS NOT NULL)
                                        UPDATE reply_marks SET read=0 WHERE reply IN (SELECT id FROM ancestors)''',
                                     (reply_id,))
                    event(review_id, f'replied to a comment on {comment["path"]}')
                    if async_update:
                        update = comment_fragment(record, revisions, comment['id'], result.lastrowid)
                else:
                    if value not in ('0', '1'):
                        abort(400)
                    if reply_id is not None:
                        if action != 'read':
                            abort(400)
                        db().execute('''INSERT INTO reply_marks(reply,user,read) VALUES (?,?,?)
                                        ON CONFLICT(reply,user) DO UPDATE SET read=excluded.read''',
                                     (reply_id, user, int(value)))
                    else:
                        column = 'read' if action == 'read' else 'archived'
                        db().execute(f'''INSERT INTO comment_marks(comment,user,{column}) VALUES (?,?,?)
                                         ON CONFLICT(comment,user) DO UPDATE SET {column}=excluded.{column}''',
                                     (comment['id'], user, int(value)))
                    if action == 'read':
                        update = {'read': value == '1'}
        else:
            abort(400)
    except ValueError as exc:
        if async_update:
            return jsonify(error=str(exc)), 422
        flash(str(exc))
    if async_update and update is not None:
        if action in ('comment', 'reply', 'edit'):
            updated = one('SELECT created FROM events WHERE review=? ORDER BY id DESC LIMIT 1', review_id)['created']
            update.update(updated=updated, updated_label=display_time(updated))
        return jsonify(update)
    args = {key: request.form[key] for key in ('tab', 'old', 'new', 'path', 'archive', 'full', 'all_files')
            if request.form.get(key)}
    return redirect(url_for('review', review_id=review_id, _anchor=anchor, **args))
