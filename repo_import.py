"""Persistent, single-consumer repository import queue for the shared data volume."""
import contextlib
import logging
import os
from pathlib import Path
import queue
import re
import shutil
import signal
import sqlite3
import subprocess
import threading
import time

import gitrepo

NO_FILTER = 'This Git server does not advertise filtering. Enable filtering on the server or choose Full clone.'
ACCESS = 'Cannot read this repository. Check the URL, credentials and SSH host key.'
PROGRESS = re.compile(r'^(?:remote: )?(Counting objects|Compressing objects|Receiving objects|Resolving deltas|Checking objects):\s+(\d{1,3})%')
FILTER = re.compile(r'packet:\s+\S+< (?:fetch=|.*\\0).*?\bfilter(?:\s|$)')
_guard = threading.Lock()
_worker = None


def filter_spec(mode, limit):
    if mode == 'full':
        return ''
    if mode == 'blobless':
        return 'blob:none'
    if mode != 'limit' or limit is None or not 1 <= limit <= 1024:
        raise ValueError('Choose a file size between 1 and 1024 MiB.')
    return f'blob:limit={limit}m'


def mode_label(spec):
    if not spec:
        return 'Full clone'
    if spec == 'blob:none':
        return 'Blobless'
    return f'Partial · {spec.split("=")[1][:-1]} MiB'


def disk_usage(path):
    """Allocated disk space, including cached objects. Never follow symlinks."""
    total = 0
    for root, dirs, files in os.walk(path):
        for name in files + dirs:
            try:
                info = (Path(root) / name).lstat()
            except FileNotFoundError:
                continue  # Concurrent fetch or repack.
            total += info.st_blocks * 512 if hasattr(info, 'st_blocks') else info.st_size
    return total


def _stop(process):
    if process.poll() is not None:
        return
    with contextlib.suppress(ProcessLookupError):
        if os.name == 'posix':
            os.killpg(process.pid, signal.SIGKILL)
        else:
            process.kill()
    process.wait()


def _run(args, report, *, probe=False):
    """Drain Git progress continuously, including CR-delimited and quiet transfers."""
    env = gitrepo.environment()
    if probe:
        env['GIT_TRACE_PACKET'] = '1'
    lines = queue.Queue(maxsize=256)
    stopped = threading.Event()

    def drain():
        try:
            with process.stderr:
                for line in process.stderr:
                    if stopped.is_set():
                        break
                    lines.put(line)
        finally:
            lines.put(None)

    with subprocess.Popen(gitrepo.command(*args), env=env, stdin=subprocess.DEVNULL,
                          stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True,
                          errors='replace', start_new_session=os.name == 'posix') as process:
        reader = threading.Thread(target=drain, daemon=True)
        reader.start()
        supported = False
        stage, percent = ('Checking server', None) if probe else ('Starting clone', None)
        last = 0
        try:
            while True:
                if time.monotonic() - last >= .5:
                    report(stage, percent)
                    last = time.monotonic()
                try:
                    line = lines.get(timeout=.5)
                except queue.Empty:
                    continue
                if line is None:
                    break
                if probe:
                    supported |= bool(FILTER.search(line))
                elif 'filtering not recognized by server' in line:
                    raise gitrepo.GitError(NO_FILTER)
                elif match := PROGRESS.match(line):
                    stage, percent = match[1], min(100, int(match[2]))
                elif 'No space left on device' in line:
                    raise gitrepo.GitError('The repository volume is out of space.')
            if process.wait():
                raise gitrepo.GitError(ACCESS if probe else 'Clone failed. Check access, disk space and Git server logs.')
            if probe and not supported:
                raise gitrepo.GitError(NO_FILTER)
        finally:
            stopped.set()
            _stop(process)
            while reader.is_alive():
                with contextlib.suppress(queue.Empty):
                    lines.get(timeout=.1)


def clone(url, target, spec, report):
    args = ['clone', '--bare', '--progress']
    if spec:
        # Git normally falls back to a full clone when filtering is unavailable.
        _run(['-c', 'protocol.version=2', 'ls-remote', '--', url, 'HEAD'], report, probe=True)
        args.append('--filter=' + spec)
    _run([*args, '--', url, str(target)], report)
    report('Finishing', None)


def process_next(database, directory):
    job = database.execute("""SELECT * FROM repo_imports WHERE state IN ('queued','running')
                              ORDER BY created,rowid LIMIT 1""").fetchone()
    if not job:
        return False
    key = job['id']
    if not re.fullmatch('[a-f0-9]{32}', key) or database.execute('SELECT 1 FROM repos WHERE id=?', (key,)).fetchone():
        with database:
            database.execute("UPDATE repo_imports SET state='failed',stage='Invalid import ID' WHERE id=?", (key,))
        return True
    with database:
        if not database.execute("UPDATE repo_imports SET state='running' WHERE id=?", (key,)).rowcount:
            return True
    target = directory / (key + '.git')
    previous = None

    def report(stage, percent):
        nonlocal previous
        if database.execute('SELECT cancel FROM repo_imports WHERE id=?', (key,)).fetchone()[0]:
            raise gitrepo.GitError('Clone cancelled.')
        if previous != (stage, percent):
            with database:
                database.execute("UPDATE repo_imports SET state='running',stage=?,percent=? WHERE id=?",
                                 (stage, percent, key))
            previous = (stage, percent)

    try:
        # Interrupted imports are never visible in repos. Start them from scratch.
        if target.exists():
            shutil.rmtree(target)
        report('Preparing', None)
        clone(job['url'], target, job['filter_spec'], report)
        with database:
            database.execute('BEGIN IMMEDIATE')
            if database.execute('SELECT cancel FROM repo_imports WHERE id=?', (key,)).fetchone()[0]:
                raise gitrepo.GitError('Clone cancelled.')
            database.execute('INSERT INTO repos(id,url,owner) VALUES (?,?,?)', (key, job['url'], job['owner']))
            database.execute("UPDATE repo_imports SET state='ready',stage='Ready',percent=100 WHERE id=?", (key,))
    except Exception as exc:
        if not isinstance(exc, gitrepo.GitError):
            logging.exception('Repository import %s failed', key)
        shutil.rmtree(target, ignore_errors=True)
        error = str(exc) if isinstance(exc, gitrepo.GitError) else 'Clone failed. Check the server logs.'
        with database:
            database.execute("UPDATE repo_imports SET state='failed',stage=?,percent=NULL WHERE id=?", (error, key))
    return True


def work(data):
    # Only one Gunicorn worker can import at a time, even across a rolling restart.
    with (data / 'import.lock').open('a+b') as lock:
        if os.name == 'posix':
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX)
        else:
            import msvcrt
            while True:
                try:
                    msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    time.sleep(1)
        with contextlib.closing(sqlite3.connect(data / 'review.db', timeout=20)) as connection:
            connection.row_factory = sqlite3.Row
            connection.execute('PRAGMA foreign_keys=ON')
            while True:
                try:
                    if process_next(connection, data / 'repos'):
                        continue
                except Exception:
                    logging.exception('Could not process repository queue')
                time.sleep(1)


def start(data):
    global _worker
    with _guard:
        if _worker is None or not _worker.is_alive():
            _worker = threading.Thread(target=work, args=(data,), daemon=True, name='repository-imports')
            _worker.start()
