# XOR stripe storage

`StripeStore(root, volumes)` opens a manifest directory and three ordered, dedicated piece directories. `put(key, bytes)` stores two data halves and XOR parity, then publishes a manifest containing size and piece digests. Successful keys are immutable. `read` returns the original bytes if one piece is missing or fails its digest. `scrub` rewrites the single bad piece and returns its volume index. Two unusable pieces raise `Unrecoverable` without modifying good or bad files.

Sequential callers must use the same volume order on reopen and create volume directories before writing or scrubbing. Payloads fit in memory. Each file is atomically replaced. A failed put can leave unpublished pieces that another put of the same key can replace. This baseline does not promise power-loss durability. The demo writes synthetic bytes to temporary volumes and simulates real piece loss and damage.

Python 3.9+ using the standard library. Run locally with:

```sh
python3 -m venv .venv
.venv/bin/python -m pip check
.venv/bin/python -m unittest -v
.venv/bin/python demo.py
```

```text
Degraded read: b'build-007'
Scrub repaired: (0,)
Two missing pieces: unavailable
```
