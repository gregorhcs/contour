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


def git(*args, repo=None, timeout=30):
    command = ['git', '-c', 'protocol.allow=never', '-c', 'protocol.https.allow=always',
               '-c', 'protocol.http.allow=always', '-c', 'protocol.ssh.allow=always',
               '-c', 'http.followRedirects=false', '-c', 'core.hooksPath=/dev/null',
               '--no-replace-objects']
    if repo is not None:
        command.append(f'--git-dir={repo}')
    try:
        result = subprocess.run(
            command + list(args), capture_output=True, timeout=timeout,
            env={**os.environ, 'GIT_TERMINAL_PROMPT': '0',
                 'GIT_SSH_COMMAND': 'ssh -o BatchMode=yes -o StrictHostKeyChecking=yes'},
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise GitError('Git could not finish. Check repository access and try again.') from exc
    if result.returncode:
        raise GitError('Git could not complete the request. Check the URL, access, or commit references.')
    return result.stdout


def commit(repo, ref):
    if not ref or len(ref) > 240:
        raise GitError('Enter a commit hash or ref.')
    return git('rev-parse', '--verify', '--end-of-options', f'{ref}^{{commit}}',
               repo=repo).decode().strip()


def require_ahead(repo, before, after):
    if before == after or not git('merge-base', before, after, repo=repo).decode().strip() == before:
        raise GitError('The head must contain at least one new commit and descend from the previous snapshot.')


def files(repo, before, after):
    names = git('diff', '--name-only', '-z', '--no-renames', before, after, '--', repo=repo)
    return [os.fsdecode(name) for name in names.split(b'\0') if name]


def commits(repo, before, after):
    raw = git('log', '--reverse', '--topo-order', '-z', '--format=%H%x00%an%x00%s',
              f'{before}..{after}', '--', repo=repo).decode('utf-8', 'replace').split('\0')
    return list(zip(raw[::3], raw[1::3], raw[2::3]))


def comparison(repo, before, after, path, full=False):
    """Align deletion and insertion runs while preserving both line numbers."""
    diff = git('--literal-pathspecs', 'diff', '--no-renames', '--no-color', '--no-ext-diff',
               '--no-textconv', '-U200000' if full else '-U4', before, after, '--', path, repo=repo)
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
    if not groups and full and not diff:
        try:
            blob = git('show', f'{after}:{path}', repo=repo)
            if b'\0' not in blob:
                lines = blob.decode('utf-8', 'replace').split('\n')
                if lines[-1] == '':
                    lines.pop()
                groups = [('Unchanged file', [((n, text, ''), (n, text, ''))
                                             for n, text in enumerate(lines, 1)])]
        except GitError:
            pass
    return groups
