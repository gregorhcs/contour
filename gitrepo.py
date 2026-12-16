import os
import re
import subprocess
from pathlib import Path
from urllib.parse import urlsplit


class GitError(ValueError):
    pass


def remote_url(value):
    """Allow network Git transports. Credentials come from the server."""
    try:
        url = urlsplit(value)
        valid = (url.scheme in ('https', 'http', 'ssh') and url.hostname
                 and url.path.startswith('/') and len(url.path) > 1
                 and not url.password and not url.query and not url.fragment
                 and (not url.username or url.scheme == 'ssh')
                 and not re.search(r'[\s\x00-\x1f]', value))
        _ = url.port
    except ValueError:
        valid = False
    if not valid:
        raise GitError('Enter an HTTPS, HTTP, or ssh:// Git repository URL without embedded credentials.')
    return value


def command(*args, repo=None):
    argv = ['git', '-c', 'protocol.allow=never', '-c', 'protocol.https.allow=always',
            '-c', 'protocol.http.allow=always', '-c', 'protocol.ssh.allow=always',
            '-c', 'http.followRedirects=false', '-c', 'core.hooksPath=/dev/null',
            '--no-replace-objects']
    if repo is not None:
        argv.append(f'--git-dir={repo}')
    return argv + list(args)


def environment():
    return {**os.environ, 'LC_ALL': 'C', 'GIT_TERMINAL_PROMPT': '0',
            'GIT_SSH_COMMAND': 'ssh -o BatchMode=yes -o StrictHostKeyChecking=yes -o UpdateHostKeys=no'}


def git(*args, repo=None, timeout=30, stdin=None, index=None, allow_conflicts=False):
    env = environment()
    if index:
        env['GIT_INDEX_FILE'] = str(index)
    try:
        result = subprocess.run(
            command(*args, repo=repo), input=stdin, capture_output=True, timeout=timeout, env=env,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise GitError('Git could not finish. Check repository access and try again.') from exc
    if result.returncode and not (allow_conflicts and result.returncode == 1):
        raise GitError('Git could not complete the request. Check the URL, access, or selected commits.')
    return result.stdout


def commit(repo, ref):
    if not ref or len(ref) > 240:
        raise GitError('Choose a commit or enter its hash.')
    return git('rev-parse', '--verify', '--end-of-options', f'{ref}^{{commit}}',
               repo=repo).decode().strip()


def files(repo, before, after):
    names = git('diff', '--name-only', '-z', '--no-renames', before, after, '--', repo=repo)
    return [os.fsdecode(name) for name in names.split(b'\0') if name]


def tree_files(repo, oid):
    entries = git('ls-tree', '-r', '-z', oid, repo=repo).split(b'\0')
    return {os.fsdecode(path) for entry in entries if entry
            for meta, _, path in [entry.partition(b'\t')]
            if meta.split()[1] == b'blob'}


def has_file(repo, oid, path):
    entry = git('--literal-pathspecs', 'ls-tree', oid, '--', path, repo=repo)
    return bool(entry and entry.split(maxsplit=2)[1] == b'blob')


def commits(repo, before, after):
    raw = git('log', '--reverse', '--topo-order', '-z', '--format=%H%x00%an%x00%s',
              f'{before}..{after}', '--', repo=repo).decode('utf-8', 'replace').split('\0')
    return list(zip(raw[::3], raw[1::3], raw[2::3]))


def subjects(repo, oids):
    raw = git('show', '--no-patch', '-z', '--format=%H%x00%s', *oids, '--',
              repo=repo).decode('utf-8', 'replace').split('\0')
    return dict(zip(raw[::2], raw[1::2]))


def commit_filters(repo):
    branches = git('for-each-ref', '--format=%(refname:strip=2)', 'refs/heads', repo=repo)
    authors = git('shortlog', '--summary', '--email', '--branches', '--', repo=repo)
    return dict(branches=branches.decode('utf-8', 'replace').splitlines(),
                authors=[line.split('\t', 1)[1] for line in authors.decode('utf-8', 'replace').splitlines() if '\t' in line])


def recent_commits(repo, query, offset, after=None, page_size=25, *, branch='', author=''):
    """Filter by branch reachability and Git author before applying the recent-history limit."""
    query = query.strip()
    refs = ['--branches']
    if branch:
        ref = 'refs/heads/' + branch
        git('check-ref-format', ref, repo=repo)
        refs = [ref]
    if after:
        refs.extend(['--ancestry-path', f'^{after}'])
    author_filter = ['--fixed-strings', '--author=' + author] if author else []
    fmt = '--format=%H%x00%an%x00%aI%x00%s'
    raw = git('log', '--date-order', '--max-count=1000', '-z', fmt, *author_filter, *refs, '--',
              repo=repo).decode('utf-8', 'replace').split('\0')
    entries = list(zip(raw[::4], raw[1::4], raw[2::4], raw[3::4]))
    exact = None
    if query and not any(character.isspace() for character in query):
        try:
            exact = commit(repo, query)
            if branch:
                git('merge-base', '--is-ancestor', exact, refs[0], repo=repo)
            if after and (exact == after or exact not in descendants(repo, after, [exact])):
                exact = None
        except GitError:
            exact = None
    if exact and not any(entry[0] == exact for entry in entries):
        selected = git('log', '--no-walk', '-z', fmt, *author_filter, exact, '--',
                       repo=repo).decode('utf-8', 'replace').split('\0')
        if len(selected) >= 4:
            entries.append(tuple(selected[:4]))
    if not entries:
        return [], None
    names = [branch] * len(entries) if branch else git(
        'name-rev', '--name-only', '--refs=refs/heads/*', *(item[0] for item in entries),
        repo=repo).decode('utf-8', 'replace').splitlines()
    terms = query.casefold().split()
    matches = []
    for (oid, name, date, subject), ref in zip(entries, names):
        label = re.split(r'[~^]', ref, maxsplit=1)[0].removeprefix('heads/')
        if label == 'undefined':
            label = ''
        searchable = ' '.join((name, subject, label)).casefold()
        item = dict(oid=oid, author=name, date=date, subject=subject, branch=label)
        if oid == exact:
            matches.insert(0, item)
        elif all(term in searchable or oid.startswith(term) or date.startswith(term) for term in terms):
            matches.append(item)
    end = offset + page_size
    return matches[offset:end], end if end < len(matches) else None


def descendants(repo, base, oids):
    if not oids:
        return set()
    return set(git('rev-list', '--ancestry-path', f'^{base}', *oids, '--', repo=repo)
               .decode('ascii').splitlines())


def binary_format(path):
    extension = Path(path).suffix.lower()
    if extension in ('.uasset', '.umap', '.uexp', '.ubulk'):
        return 'Unreal Engine binary asset'
    if extension in ('.jpg', '.jpeg', '.jpe', '.jfif'):
        return 'JPEG image'
    if extension == '.png':
        return 'PNG image'
    if extension in ('.gif', '.webp', '.avif', '.bmp', '.ico', '.tif', '.tiff', '.psd', '.exr'):
        return 'Binary image'
    return None


def comparison(repo, before, after, path, full=False):
    """Return aligned text groups and the file format when a line diff is unavailable."""
    format_name = binary_format(path)
    if format_name:
        return [], format_name
    diff = git('--literal-pathspecs', 'diff', '--no-renames', '--no-color', '--no-ext-diff',
               '--no-textconv', '-U2147483647' if full else '-U4', before, after, '--', path, repo=repo)
    if any(line.startswith(b'Binary files ') for line in diff.splitlines()):
        return [], 'Binary file'
    groups = []
    left, right = [], []
    old = new = 0

    def flush():
        if left or right:
            from itertools import zip_longest
            groups[-1][1].extend(zip_longest(left, right))
            left.clear()
            right.clear()

    for line in diff.decode('utf-8', 'replace').split('\n'):
        if line.startswith('@@ '):
            flush()
            match = re.match(r'@@ -(\d+)(?:,\d+)? \+(\d+)', line)
            if match:
                old, new = map(int, match.groups())
                groups.append((line, []))
        elif groups and line.startswith('-'):
            left.append((old, line[1:], 'delete'))
            old += 1
        elif groups and line.startswith('+'):
            right.append((new, line[1:], 'add'))
            new += 1
        elif groups and line.startswith(' '):
            flush()
            groups[-1][1].append(((old, line[1:], ''), (new, line[1:], '')))
            old += 1
            new += 1
    flush()
    if not groups and (full or diff):
        try:
            blob = git('show', f'{after}:{path}', repo=repo)
            if b'\0' in blob:
                return [], 'Binary file'
            if full and not diff:
                lines = blob.decode('utf-8', 'replace').split('\n')
                if lines[-1] == '':
                    lines.pop()
                groups = [('Unchanged file', [((n, text, ''), (n, text, ''))
                                             for n, text in enumerate(lines, 1)])]
        except GitError:
            pass
    return groups, None


def context_gaps(repo, after, path, groups):
    """Return the old/new starts and length of each omitted unchanged range."""
    blob = git('show', f'{after}:{path}', repo=repo)
    total = blob.count(b'\n') + int(bool(blob) and not blob.endswith(b'\n'))
    next_line = [1, 1]
    gaps = {}
    for index, (header, pairs) in enumerate(groups):
        line_numbers = [[pair[side][0] for pair in pairs if pair[side]] for side in (0, 1)]
        heading = re.match(r'@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))?', header)
        starts = [int(start) + int(count == '0') for start, count in
                  (heading.groups()[:2], heading.groups()[2:])]
        skipped = starts[1] - next_line[1]
        if skipped > 0 and starts[0] - next_line[0] == skipped:
            gaps[index] = (*next_line, skipped)
        next_line = [numbers[-1] + 1 if numbers else start
                     for numbers, start in zip(line_numbers, starts)]
    if next_line[1] <= total:
        gaps[len(groups)] = (*next_line, total - next_line[1] + 1)
    return gaps


def context_rows(repo, after, path, gap):
    old, new, count = gap
    lines = git('show', f'{after}:{path}', repo=repo).decode('utf-8', 'replace').split('\n')
    return [((old + offset, text, ''), (new + offset, text, ''))
            for offset, text in enumerate(lines[new - 1:new - 1 + count])]
