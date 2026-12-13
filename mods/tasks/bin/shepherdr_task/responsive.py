"""Exact launcher and session bindings for manually selected responsive workers."""
from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
import subprocess
import uuid

from .base import Fail, HOME
from . import kinds as K


@lru_cache(maxsize=8)
def _check_cli(key, path, digest):
    if key not in ('rusty-responsive', 'tp-responsive'):
        return
    try:
        result = subprocess.run([path, '--help'], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, timeout=5, check=True)
    except (OSError, subprocess.SubprocessError) as error:
        raise Fail(f'Cannot check {key}. Verify the managed launcher with --help.') from error
    if b'--initial-prompt' not in result.stdout or (key == 'tp-responsive' and b'--reasoning' not in result.stdout):
        raise Fail(f'{key} needs the managed release with native readiness and --initial-prompt.')


def launcher(key, previous=None):
    """Interactive shells change PATH. Keep the exact program, including its identity across upgrades."""
    folder = Path(os.environ.get('HARNESS_RESPONSIVE_BIN') or Path(HOME, '.local', 'bin'))
    if not folder.is_absolute():
        raise Fail('HARNESS_RESPONSIVE_BIN must be an absolute directory.')
    try:
        path = (folder / key).resolve(strict=True)
        if path.name != key or not path.is_file() or not os.access(path, os.X_OK):
            raise Fail(f'Expected an executable named {key} in {folder}.')
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
    except (OSError, RuntimeError) as error:
        raise Fail(f'Cannot find {key} in {folder}. Install the managed launcher there first.') from error
    if previous is not None and (previous['argv'][0] != str(path) or previous.get('launcher_sha256') != digest):
        raise Fail(f'The saved {key} executable changed. Restore the original launcher to resume.')
    _check_cli(key, str(path), digest)
    return str(path), digest


def _root(key, sid):
    if key == 'tp-responsive':
        return Path(HOME, '.tropism-responsive', 'managed', sid)
    if key == 'rusty-responsive':
        return Path(os.environ.get('RUSTY_RESPONSIVE_DIR') or Path(HOME, '.rusty', 'fg'))
    return Path(os.environ.get('PI_RESPONSIVE_AGENT_DIR') or Path(HOME, '.pi', 'responsive-managed'), 'sessions', sid)


def _uuid(value):
    try:
        return isinstance(value, str) and str(uuid.UUID(value)) == value
    except ValueError:
        return False


def _header(path):
    if path.is_symlink() or not path.is_file() or path.resolve() != path:
        return {}
    with path.open('rb') as stream:
        header = json.loads(stream.readline(1024 * 1024))
    return header if isinstance(header, dict) else {}


def check_codex(previous, cwd):
    sid, log = previous.get('session'), previous.get('log')
    if _uuid(sid) and isinstance(log, str) and log.endswith('-' + sid + '.jsonl'):
        try:
            header = _header(Path(log))
            data = header.get('payload')
            if header.get('type') == 'session_meta' and isinstance(data, dict) and data.get('id') == sid \
                    and data.get('cwd') == os.path.realpath(cwd) and data.get('source') in ('cli', 'vscode'):
                return
        except (OSError, ValueError):
            pass
    raise Fail('Cannot verify the original Codex session ID and folder. Check the original terminal and rollout.')


def _record(key, root, sid, cwd, session):
    if key == 'rusty-responsive':
        folder = root / sid
        stamp = folder / 'cwd'
        if stamp.is_symlink() or not stamp.is_file() or stamp.read_bytes() != os.fsencode(cwd) + b'\n':
            raise Fail('Rusty saved a different working directory. Check the original worktree.')
        if session == sid and _header(folder / 'session.jsonl').get('kind') == 'session.created':
            return ['--resume', sid]
    else:
        files = list(root.glob('*_' + sid + '.jsonl' if key == 'pi-responsive' else 'sessions/*.jsonl'))
        if len(files) == 1:
            header = _header(files[0])
            if key == 'pi-responsive':
                if session == sid and header.get('type') == 'session' and header.get('id') == sid and header.get('cwd') == cwd:
                    return ['--session', str(files[0])]
            elif header.get('type') == 'session.started':
                native = files[0].stem
                data = header.get('data')
                if isinstance(data, dict) and data.get('cwd') == cwd and data.get('threadId') and \
                        _uuid(native) and native != sid and session in (None, native) and data.get('sessionId') == native:
                    return ['--session', native]
    raise Fail(f'Cannot resume {key}: the exact session record in {root} is missing or ambiguous. Check the original worktree.')


def binding(key, cwd, previous=None):
    """Tropism has a private home per launch. Its native session ID is assigned by the CLI."""
    cwd = os.path.realpath(cwd)
    prior = (previous or {}).get('managed')
    sid = str(uuid.uuid4()) if previous is None else prior.get('id') if isinstance(prior, dict) else None
    if not _uuid(sid):
        raise Fail(f'Cannot resume {key} without the original session identity.')
    root = _root(key, sid)
    if not root.is_absolute():
        raise Fail(f'{key} needs an absolute session directory.')
    root = root.resolve()
    managed = {'id': sid, 'root': str(root), 'cwd': cwd}
    if previous is not None:
        if prior != managed or K.key_of(previous.get('argv')) != key:
            raise Fail(f'Cannot resume {key} with a different launcher, worktree or session directory.')
        try:
            args = _record(key, root, sid, cwd, previous.get('session'))
        except (OSError, ValueError, RuntimeError) as error:
            raise Fail(f'Cannot read the original {key} session. Check its saved record in {root}.') from error
    else:
        target = root / sid if key == 'rusty-responsive' else root
        if os.path.lexists(target):
            raise Fail(f'Refusing to reuse an existing {key} session on a fresh start.')
        args = [] if key == 'tp-responsive' else ['--session-id' if key == 'pi-responsive' else '--session', sid]
    if key != 'tp-responsive':
        args = ['--session-dir', str(root), *args]
    return managed, args
