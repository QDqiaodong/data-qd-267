from pathlib import Path
from tempfile import TemporaryDirectory

from stripes import StripeStore, Unrecoverable

with TemporaryDirectory() as tmp:
    root = Path(tmp)
    volumes = tuple(root / f'volume-{i}' for i in range(3))
    for volume in volumes:
        volume.mkdir()
    store = StripeStore(root / 'manifest', volumes)
    store.put('build', b'build-007')
    (volumes[0] / 'build').write_bytes(b'XXXXX')
    print('Degraded read:', store.read('build'))
    print('Scrub repaired:', store.scrub('build'))
    for volume in volumes[:2]:
        (volume / 'build').unlink()
    try:
        store.read('build')
    except Unrecoverable:
        print('Two missing pieces: unavailable')
