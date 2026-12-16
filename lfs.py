"""Resolve only the LFS pointer belonging to the requested Git snapshot."""
from dataclasses import dataclass
import hashlib
from pathlib import Path
import re
import subprocess

import gitrepo

VERSION = b'version https://git-lfs.github.com/spec/v1'
POINTER = re.compile(re.escape(VERSION) + rb'\noid sha256:([a-f0-9]{64})\nsize ([0-9]{1,18})\n?')


@dataclass(frozen=True)
class Pointer:
    oid: str
    size: int


def parse(blob):
    if len(blob) <= 1024 and (match := POINTER.fullmatch(blob.replace(b'\r\n', b'\n'))):
        return Pointer(match[1].decode('ascii'), int(match[2]))


def lookup(repo, commit, path):
    key = f'{commit}:{path}'
    try:
        size = gitrepo.git('--no-lazy-fetch', 'cat-file', '-s', key, repo=repo)
    except gitrepo.GitError:
        # Size-filtered clones already contain all the tiny pointer files.
        # Don't pull a deferred multi-GB binary just to check for a pointer.
        if gitrepo.git('config', '--get', 'remote.origin.partialclonefilter', repo=repo).strip() != b'blob:none':
            return None
        size = gitrepo.git('cat-file', '-s', key, repo=repo)
    if int(size) <= 1024:
        return parse(gitrepo.git('cat-file', 'blob', key, repo=repo))


def materialize(repo, pointer):
    """Use Git LFS's origin authentication and per-repository cache, without a checkout."""
    oid = pointer.oid
    storage = Path(repo).resolve() / 'lfs'
    target = storage / 'objects' / oid[:2] / oid[2:4] / oid
    if not target.is_file():
        source = VERSION + f'\noid sha256:{oid}\nsize {pointer.size}\n'.encode('ascii')
        try:
            subprocess.run(gitrepo.command('-c', f'lfs.storage={storage}', 'lfs', 'smudge'),
                           cwd=repo, input=source, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           env=gitrepo.environment(), check=True, timeout=90)
        except (OSError, subprocess.SubprocessError) as exc:
            raise gitrepo.GitError('Git LFS download failed. Check LFS access and object availability.') from exc
    if not target.is_file() or target.stat().st_size != pointer.size:
        raise gitrepo.GitError('Git LFS object is missing or has an unexpected size.')
    with target.open('rb') as stream:
        if hashlib.file_digest(stream, 'sha256').hexdigest() != oid:
            raise gitrepo.GitError('Git LFS object failed its SHA-256 integrity check.')
    return target
