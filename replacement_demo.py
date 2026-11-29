from pathlib import Path
from tempfile import TemporaryDirectory

from stripes import ReplacementIncomplete, StripeStore, Unrecoverable

with TemporaryDirectory() as tmp:
    root = Path(tmp)
    old, one, two = (root / f'volume-{i}' for i in range(3))
    for volume in (old, one, two):
        volume.mkdir()
    spare = root / 'spare'
    spare.mkdir()
    volumes = (old, one, two)
    store = StripeStore(root / 'manifest', volumes)
    store.put('alpha', b'alpha-data')
    store.put('beta', b'beta-data')

    store.begin_replace(0, spare)
    print('Rebuilt on spare:', store.replace_piece('alpha'))
    # The old volume goes offline; only beta's spare piece is still missing.
    offline = root / 'volume-offline'
    old.rename(offline)
    del store
    store = StripeStore(root / 'manifest', volumes)
    print('Read after old volume left:', store.read('alpha'))

    try:
        store.finish_replace()
    except ReplacementIncomplete as error:
        print('Retirement refused:', error.key, error.indices)
    print('Repaired beta:', store.scrub('beta'))
    print('Retired:', store.finish_replace())
    print('Read after retirement:', StripeStore(root / 'manifest', volumes).read('alpha'))

    (one / 'alpha').unlink()
    (spare / 'alpha').unlink()
    try:
        store.read('alpha')
    except Unrecoverable:
        print('Old volume cannot fill in after retirement')
    offline.rename(old)
