"""Immutable objects stored as two data pieces and one XOR parity piece."""

import fcntl
import json
import os
import re
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile

_STATE_NAME = '.replacement.json'
_LOCK_NAME = '.lock'
_KEY_LOCKS = '.locks'


class Unrecoverable(RuntimeError):
    pass


class ReplacementIncomplete(RuntimeError):
    """A retirement check found published objects without three good pieces."""

    def __init__(self, key, indices):
        self.key = key
        self.indices = tuple(indices)
        super().__init__(f'{key}: pieces {self.indices} are not ready')


def _xor(left, right):
    return bytes(a ^ b for a, b in zip(left, right))


def _digest(payload):
    return sha256(payload).hexdigest()


def _replace(path, payload):
    staged = NamedTemporaryFile(dir=path.parent, delete=False)
    temp = Path(staged.name)
    try:
        with staged:
            staged.write(payload)
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


class StripeStore:
    def __init__(self, root, volumes):
        self._root = Path(root).resolve()
        self._volumes = tuple(Path(path).resolve() for path in volumes)
        if len(self._volumes) != 3 or len({self._root, *self._volumes}) != 4:
            raise ValueError('three distinct volumes and a separate manifest directory required')
        self._root.mkdir(parents=True, exist_ok=True)
        (self._root / _KEY_LOCKS).mkdir(exist_ok=True)

    # -- keys and manifests -------------------------------------------------

    def _manifest(self, key):
        if not isinstance(key, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', key):
            raise ValueError('invalid object key')
        return self._root / f'{key}.json'

    def _published_keys(self):
        keys = []
        for entry in self._root.iterdir():
            if entry.is_file() and entry.name.endswith('.json'):
                key = entry.name[:-5]
                if re.fullmatch(r'[A-Za-z0-9_-]{1,64}', key):
                    keys.append(key)
        return sorted(keys)

    def _read_manifest(self, key):
        raw = self._manifest(key).read_bytes()
        try:
            record = json.loads(raw)
            size, hashes = record['size'], record['hashes']
        except (ValueError, KeyError, TypeError) as error:
            raise Unrecoverable('invalid manifest') from error
        if (type(size) is not int or size < 0 or not isinstance(hashes, list) or len(hashes) != 3
                or any(not isinstance(value, str) or not re.fullmatch('[0-9a-f]{64}', value) for value in hashes)):
            raise Unrecoverable('invalid manifest')
        return size, hashes

    # -- replacement state --------------------------------------------------

    def _state_path(self):
        return self._root / _STATE_NAME

    def _state(self):
        try:
            raw = self._state_path().read_bytes()
        except FileNotFoundError:
            return None
        try:
            record = json.loads(raw)
            index, spare, finished = record['index'], record['spare'], record['finished']
        except (ValueError, KeyError, TypeError) as error:
            raise Unrecoverable('invalid replacement state') from error
        if type(index) is not int or index not in (0, 1, 2) or type(finished) is not bool:
            raise Unrecoverable('invalid replacement state')
        if not isinstance(spare, str):
            raise Unrecoverable('invalid replacement state')
        return {'index': index, 'spare': Path(spare), 'finished': finished}

    def _write_state(self, index, spare, finished):
        record = {'index': index, 'spare': str(spare), 'finished': finished}
        _replace(self._state_path(), json.dumps(record).encode())

    def _effective_volumes(self, state):
        volumes = list(self._volumes)
        if state is not None:
            volumes[state['index']] = state['spare']
        return tuple(volumes)

    # -- locking ------------------------------------------------------------

    @contextmanager
    def _global_lock(self, exclusive):
        path = self._root / _LOCK_NAME
        with open(path, 'a+b') as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)
            try:
                yield
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

    @contextmanager
    def _key_lock(self, key, exclusive):
        path = self._root / _KEY_LOCKS / f'{key}.lock'
        with open(path, 'a+b') as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)
            try:
                yield
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

    # -- reading ------------------------------------------------------------

    def _piece_ok(self, path, width, expected):
        try:
            payload = path.read_bytes()
        except FileNotFoundError:
            return None
        if len(payload) != width or _digest(payload) != expected:
            return None
        return payload

    def _load(self, key, state):
        size, hashes = self._read_manifest(key)
        width = (size + 1) // 2
        pieces, missing = [], []
        for index, (volume, expected) in enumerate(zip(self._effective_volumes(state), hashes)):
            payload = None
            if state is not None and index == state['index'] and not state['finished']:
                # The old volume and the spare are one logical stripe.  Either
                # may supply the piece while maintenance is still active.
                for candidate in (state['spare'], self._volumes[index]):
                    payload = self._piece_ok(candidate / key, width, expected)
                    if payload is not None:
                        break
            else:
                payload = self._piece_ok(volume / key, width, expected)
            if payload is None:
                missing.append(index)
            pieces.append(payload)
        if len(missing) > 1:
            raise Unrecoverable('more than one unavailable stripe piece')
        if missing:
            index = missing[0]
            recovered = _xor(*(piece for i, piece in enumerate(pieces) if i != index))
            if _digest(recovered) != hashes[index]:
                raise Unrecoverable('regenerated piece differs from manifest')
            pieces[index] = recovered
        return size, hashes, pieces, missing

    def read(self, key):
        with self._global_lock(False):
            state = self._state()
            size, _, pieces, _ = self._load(key, state)
        return (pieces[0] + pieces[1])[:size]

    # -- ordinary writes and repair ----------------------------------------

    def put(self, key, payload):
        manifest = self._manifest(key)
        if not isinstance(payload, bytes):
            raise TypeError('payload must be bytes')
        with self._global_lock(False), self._key_lock(key, True):
            state = self._state()
            if manifest.exists():
                raise FileExistsError(key)
            width = (len(payload) + 1) // 2
            left = payload[:width]
            right = payload[width:].ljust(width, b'\0')
            pieces = (left, right, _xor(left, right))
            for volume, piece in zip(self._effective_volumes(state), pieces):
                _replace(volume / key, piece)
            _replace(manifest, json.dumps({'size': len(payload), 'hashes': [_digest(piece) for piece in pieces]}).encode())

    def scrub(self, key):
        with self._global_lock(False), self._key_lock(key, True):
            state = self._state()
            size, hashes, pieces, missing = self._load(key, state)
            width = (size + 1) // 2
            if state is not None and not state['finished']:
                # Repair the post-retirement layout: a broken spare is
                # repaired even when the old volume still has a good copy.
                targets = self._effective_volumes(state)
                repair = [index for index, (volume, expected) in enumerate(zip(targets, hashes))
                          if self._piece_ok(volume / key, width, expected) is None]
            else:
                repair = missing
            for index in repair:
                _replace(self._effective_volumes(state)[index] / key, pieces[index])
        return tuple(repair)

    # -- online replacement -------------------------------------------------

    def begin_replace(self, index, spare):
        if type(index) is not int or index not in (0, 1, 2):
            raise ValueError('replacement index must be 0, 1 or 2')
        spare_path = Path(spare).resolve()
        with self._global_lock(True):
            state = self._state()
            if state is not None:
                if state['index'] == index and state['spare'] == spare_path:
                    return None
                raise ValueError('a different replacement is already recorded')
            if not spare_path.is_dir():
                raise ValueError('spare must be an existing directory')
            if spare_path in {self._root, *self._volumes}:
                raise ValueError('spare must differ from the manifest and stripe volumes')
            self._write_state(index, spare_path, False)
        return None

    def replace_piece(self, key, *, on_written=None):
        manifest = self._manifest(key)
        with self._global_lock(False), self._key_lock(key, True):
            state = self._state()
            if state is None or state['finished']:
                raise ValueError('no active replacement')
            if not manifest.exists():
                raise FileNotFoundError(key)
            size, hashes, pieces, _ = self._load(key, state)
            index = state['index']
            width = (size + 1) // 2
            spare_piece = state['spare'] / key
            if self._piece_ok(spare_piece, width, hashes[index]) is not None:
                return False
            _replace(spare_piece, pieces[index])
            if on_written is not None:
                on_written(key)
        return True

    def finish_replace(self):
        with self._global_lock(True):
            state = self._state()
            if state is None:
                raise ValueError('no replacement has been started')
            if state['finished']:
                return None
            targets = self._effective_volumes(state)
            for key in self._published_keys():
                try:
                    size, hashes = self._read_manifest(key)
                except Unrecoverable:
                    raise ReplacementIncomplete(key, (0, 1, 2))
                width = (size + 1) // 2
                bad = tuple(index for index, (volume, expected) in enumerate(zip(targets, hashes))
                            if self._piece_ok(volume / key, width, expected) is None)
                if bad:
                    raise ReplacementIncomplete(key, bad)
            self._write_state(state['index'], state['spare'], True)
        return None
