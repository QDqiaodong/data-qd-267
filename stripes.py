"""Immutable objects stored as two data pieces and one XOR parity piece."""

import json
import os
import re
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile


class Unrecoverable(RuntimeError):
    pass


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

    def _manifest(self, key):
        if not isinstance(key, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', key):
            raise ValueError('invalid object key')
        return self._root / f'{key}.json'

    def put(self, key, payload):
        manifest = self._manifest(key)
        if not isinstance(payload, bytes):
            raise TypeError('payload must be bytes')
        if manifest.exists():
            raise FileExistsError(key)
        width = (len(payload) + 1) // 2
        left = payload[:width]
        right = payload[width:].ljust(width, b'\0')
        pieces = (left, right, _xor(left, right))
        for volume, piece in zip(self._volumes, pieces):
            _replace(volume / key, piece)
        _replace(manifest, json.dumps({'size': len(payload), 'hashes': [_digest(piece) for piece in pieces]}).encode())

    def _load(self, key):
        raw = self._manifest(key).read_bytes()
        try:
            record = json.loads(raw)
            size, hashes = record['size'], record['hashes']
        except (ValueError, KeyError, TypeError) as error:
            raise Unrecoverable('invalid manifest') from error
        if (type(size) is not int or size < 0 or not isinstance(hashes, list) or len(hashes) != 3
                or any(not isinstance(value, str) or not re.fullmatch('[0-9a-f]{64}', value) for value in hashes)):
            raise Unrecoverable('invalid manifest')
        width = (size + 1) // 2
        pieces, missing = [], []
        for index, (volume, expected) in enumerate(zip(self._volumes, hashes)):
            try:
                payload = (volume / key).read_bytes()
            except FileNotFoundError:
                payload = None
            if payload is None or len(payload) != width or _digest(payload) != expected:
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
        return size, pieces, missing

    def read(self, key):
        size, pieces, _ = self._load(key)
        return (pieces[0] + pieces[1])[:size]

    def scrub(self, key):
        _, pieces, missing = self._load(key)
        for index in missing:
            _replace(self._volumes[index] / key, pieces[index])
        return tuple(missing)
