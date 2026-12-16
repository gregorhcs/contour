"""Keep original commits for display and cumulative review snapshots for comparisons."""
from dataclasses import dataclass
import os
from pathlib import Path
import re
import tempfile

import gitrepo


@dataclass(frozen=True)
class Revision:
    base: str
    snapshot: str
    commits: list[str]
    conflicts: set[str]


def _snapshot(repo, tree, parent=None):
    args = ['-p', parent] if parent else []
    return gitrepo.git('-c', 'user.name=Contour', '-c', 'user.email=snapshots@contour.invalid',
                       'commit-tree', tree, *args, '-m', 'Review snapshot' if parent else 'Empty repository',
                       repo=repo).decode().strip()


def _apply(repo, current, oid, parent, conflicts):
    # Git emits a tree, NUL-separated conflicted paths, then a blank and diagnostics.
    result = gitrepo.git('-c', 'merge.renames=false', 'merge-tree', '--write-tree',
                         '--name-only', '-z', '--merge-base=' + parent, current, oid,
                         repo=repo, allow_conflicts=True)
    tree, _, details = result.partition(b'\0')
    paths = details.partition(b'\0\0')[0]
    if paths:
        # Never publish conflict markers. Keep clean merges in other files and take
        # the selected commit's actual version (including deletions) for these paths.
        with tempfile.TemporaryDirectory() as directory:
            index = Path(directory) / 'index'
            gitrepo.git('read-tree', tree.decode('ascii'), repo=repo, index=index)
            gitrepo.git('--work-tree=' + directory, '--literal-pathspecs', 'restore', '--staged', '--source=' + oid,
                        '--pathspec-from-file=-', '--pathspec-file-nul', stdin=paths + b'\0',
                        repo=repo, index=index)
            tree = gitrepo.git('write-tree', repo=repo, index=index).strip()
        conflicts.update(os.fsdecode(path) for path in paths.split(b'\0'))
    return _snapshot(repo, tree.decode('ascii'), current)


def build(repo, chosen, previous=None):
    """Apply each selected commit's first-parent delta to the previous reviewed tree."""
    ids = set(chosen)
    if not ids:
        raise ValueError('Select at least one commit.')
    if len(ids) != len(chosen) or not all(re.fullmatch(r'[0-9a-f]{40}(?:[0-9a-f]{24})?', oid) for oid in ids):
        raise ValueError('Select distinct commits from the picker.')

    # Walk topology rather than relying on click order or author timestamps.
    # Bound the usual case to the recent window even on very large repositories.
    limit = 1 if len(ids) == 1 else 1024
    while True:
        ancestry = gitrepo.git('rev-list', '--topo-order', '--parents', f'--max-count={limit}',
                               *sorted(ids), '--', repo=repo).decode('ascii').splitlines()
        ordered = []
        for line in ancestry:
            oid, *parents = line.split()
            if oid in ids:
                ordered.append((oid, parents[0] if parents else None))
        if len(ordered) == len(ids):
            break
        if len(ancestry) < limit:
            raise ValueError('Some selected commits are unavailable. Refresh the commit list.')
        limit *= 4
    ordered.reverse()
    source = previous['source'] if previous else None
    for oid, parent in ordered:
        if source and source != parent:
            if source == oid:
                raise ValueError('Select commits after the previous revision.')
            try:
                gitrepo.git('merge-base', '--is-ancestor', source, oid, repo=repo)
            except gitrepo.GitError as exc:
                raise ValueError('Choose commits on a single line of history, ahead of the previous revision.') from exc
        source = oid

    base = previous['oid'] if previous else ordered[0][1]
    if base is None:
        empty = gitrepo.git('mktree', stdin=b'', repo=repo).decode().strip()
        base = _snapshot(repo, empty)
    current = base
    conflicts = set()
    for oid, parent in ordered:
        if parent is None or parent == current:
            current = oid
            continue
        current = _apply(repo, current, oid, parent, conflicts)
    return Revision(base, current, [oid for oid, _ in ordered], conflicts)


def save(db, repo, review_id, number, revision):
    # Pin original history as well as derived snapshots across pruning and force pushes.
    for oid in {revision.base, revision.snapshot, revision.commits[-1]}:
        gitrepo.git('update-ref', f'refs/contour/snapshots/{oid}', oid, repo=repo)
    if number == 1:
        db.execute('INSERT INTO revisions VALUES (?,?,?)', (review_id, 0, revision.base))
    db.execute('INSERT INTO revisions VALUES (?,?,?)', (review_id, number, revision.snapshot))
    db.executemany('INSERT INTO revision_conflicts VALUES (?,?,?)',
                   [(review_id, number, path) for path in revision.conflicts])
    db.executemany('INSERT INTO revision_commits VALUES (?,?,?,?)',
                   [(review_id, number, i, oid) for i, oid in enumerate(revision.commits)])


def history(db, repo, snapshots, low, high):
    """Pre-upgrade revisions keep their original inclusive range semantics."""
    result = []
    for number in range(low + 1, high + 1):
        row = snapshots[number]
        if not row['count']:
            result.extend(gitrepo.commits(repo, snapshots[number-1]['oid'], row['oid']))
            continue
        chosen = [r['oid'] for r in db.execute(
            'SELECT oid FROM revision_commits WHERE review=? AND number=? ORDER BY position',
            (row['review'], number))]
        raw = gitrepo.git('log', '--no-walk=unsorted', '-z', '--format=%H%x00%an%x00%s',
                          *chosen, '--', repo=repo).decode('utf-8', 'replace').split('\0')
        result.extend(zip(raw[::3], raw[1::3], raw[2::3]))
    return result
