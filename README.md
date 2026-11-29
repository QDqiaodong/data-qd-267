# XOR stripe storage

`StripeStore(root, volumes)` opens a manifest directory and three ordered, dedicated piece directories. `put(key, bytes)` stores two data halves and XOR parity, then publishes a manifest containing size and piece digests. Successful keys are immutable. `read` returns the original bytes if one piece is missing or fails its digest. `scrub` rewrites the single bad piece and returns its volume index. Two unusable pieces raise `Unrecoverable` without modifying good or bad files.

Sequential callers must use the same volume order on reopen and create volume directories before writing or scrubbing. Payloads fit in memory. Each file is atomically replaced. A failed put can leave unpublished pieces that another put of the same key can replace. This baseline does not promise power-loss durability. The demo writes synthetic bytes to temporary volumes and simulates real piece loss and damage.

## Replacing a volume online

A volume can be replaced while readers, writers and scrubbers keep running.

- `begin_replace(index, spare)` records maintenance for logical index 0, 1 or 2 and a dedicated spare directory. It returns `None`; repeating the same request (also after reopen or retirement) returns `None`, while a different request or an invalid index/directory raises `ValueError`. One replacement per manifest directory.
- `replace_piece(key, on_written=None)` rebuilds that object's piece on the spare and returns `True` when it wrote a valid piece, or `False` when the spare copy was already valid. Unknown keys raise `FileNotFoundError`, calls without active maintenance raise `ValueError`, and objects that cannot be verified from the remaining pieces raise `Unrecoverable` without touching files. `on_written(key)` runs synchronously after the spare piece is fully in place; it may pause the maintenance process or end it.
- `finish_replace()` succeeds with `None` only when every published object has three good pieces in the post-retirement layout. Otherwise it raises `ReplacementIncomplete` with the smallest unready `key` and its `indices`; maintenance stays active and no piece is changed. Calling it without a replacement raises `ValueError`, and repeating it after success returns `None`.

During maintenance the old volume and the spare form one logical stripe: `read` uses a valid piece from either, and a new `put` writes the spare plus the two remaining volumes before publishing. `scrub` repairs the post-retirement layout and may return both index 0 and index 1 at once, but never writes to the old volume. Progress is persisted in the manifest directory, so it survives a maintenance process exiting; reopen with the original `StripeStore(root, volumes)` arguments. Once retirement succeeds, those same arguments address the spare. Only then may the old volume be removed. Objects and keys are limited to 4,096 published objects of at most 32 MiB each.

## Demo

```sh
python3 -m venv .venv
.venv/bin/python -m pip check
.venv/bin/python -m unittest -v
.venv/bin/python demo.py
.venv/bin/python replacement_demo.py
```

`demo.py` output:

```text
Degraded read: b'build-007'
Scrub repaired: (0,)
Two missing pieces: unavailable
```

`replacement_demo.py` replaces volume 0, loses the old volume, resumes after an interrupted rebuild, is refused retirement while `beta` is incomplete, repairs it, and retires:

```text
Rebuilt on spare: True
Read after old volume left: b'alpha-data'
Retirement refused: beta (0,)
Repaired beta: (0,)
Retired: None
Read after retirement: b'alpha-data'
```

Python 3.9+ using the standard library.
