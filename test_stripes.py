import os
import shutil
import subprocess
import sys
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from stripes import ReplacementIncomplete, StripeStore, Unrecoverable


class StripeTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.volumes = [self.root / f'vol-{i}' for i in range(3)]
        for volume in self.volumes:
            volume.mkdir()
        self.store = StripeStore(self.root / 'manifest', self.volumes)

    def test_each_missing_piece_can_be_reconstructed_and_repaired(self):
        self.store.put('item', b'odd-length!')
        for i, volume in enumerate(self.volumes):
            piece = volume / 'item'
            original = piece.read_bytes()
            piece.unlink()
            reopened = StripeStore(self.root / 'manifest', self.volumes)
            self.assertEqual(reopened.read('item'), b'odd-length!')
            self.assertFalse(piece.exists())
            self.assertEqual(reopened.scrub('item'), (i,))
            self.assertEqual(piece.read_bytes(), original)
        self.assertEqual(self.store.scrub('item'), ())

    def test_two_bad_pieces_leave_files_untouched(self):
        self.store.put('item', b'data')
        left = self.volumes[0] / 'item'
        right = self.volumes[1] / 'item'
        left.write_bytes(b'??')
        right.unlink()
        with self.assertRaises(Unrecoverable):
            self.store.scrub('item')
        self.assertEqual(left.read_bytes(), b'??')
        self.assertFalse(right.exists())

    def test_an_interrupted_put_cannot_publish_a_partial_object(self):
        self.volumes[2].rmdir()
        with self.assertRaises(FileNotFoundError):
            self.store.put('item', b'incomplete')
        with self.assertRaises(FileNotFoundError):
            self.store.read('item')
        self.volumes[2].mkdir()
        self.store.put('item', b'complete')
        self.assertEqual(self.store.read('item'), b'complete')
        with self.assertRaises(FileExistsError):
            self.store.put('item', b'other')


class ReplacementTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.root = self.base / 'manifest'
        self.old, self.one, self.two = (self.base / f'vol-{i}' for i in range(3))
        for volume in (self.old, self.one, self.two):
            volume.mkdir()
        self.spare = self.base / 'spare'
        self.spare.mkdir()
        self.store = StripeStore(self.root, (self.old, self.one, self.two))
        self.original = {'alpha': b'alpha-bytes-123', 'beta': b'beta-payload!', 'live': b'live-data!!'}

    def volumes(self):
        return (self.old, self.one, self.two)

    def test_interrupted_maintenance_and_offline_old_volume(self):
        self.store.put('alpha', self.original['alpha'])
        self.store.put('beta', self.original['beta'])
        self.assertIsNone(self.store.begin_replace(0, self.spare))
        # A separate process rebuilds only alpha and exits from the callback.
        script = (
            'import os, sys, time\n'
            'sys.path.insert(0, sys.argv[1])\n'
            'from stripes import StripeStore\n'
            'store = StripeStore(sys.argv[2], sys.argv[3].split(","))\n'
            'def hook(key):\n'
            '    open(sys.argv[4], "w").write(key)\n'
            '    while not os.path.exists(sys.argv[5]):\n'
            '        time.sleep(0.01)\n'
            '    os._exit(0)\n'
            'store.replace_piece(sys.argv[6], on_written=hook)\n'
        )
        ready = self.base / 'ready'
        release = self.base / 'release'
        child = subprocess.Popen(
            [sys.executable, '-c', script, str(Path(__file__).parent), str(self.root),
             ','.join(map(str, self.volumes())), str(ready), str(release), 'alpha'],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            for _ in range(500):
                if ready.exists():
                    break
                time.sleep(0.01)
            self.assertEqual(ready.read_text(), 'alpha')
            # Another process may publish while the callback is paused.
            other = (
                'import sys\n'
                'sys.path.insert(0, sys.argv[1])\n'
                'from stripes import StripeStore\n'
                'StripeStore(sys.argv[2], sys.argv[3].split(",")).put("live", b"live-data!!")\n'
            )
            done = subprocess.run(
                [sys.executable, '-c', other, str(Path(__file__).parent), str(self.root),
                 ','.join(map(str, self.volumes()))], capture_output=True, text=True)
            self.assertEqual(done.returncode, 0, done.stderr)
            release.write_text('go')
        finally:
            release.write_text('go')
            child.communicate(timeout=10)
        shutil.rmtree(self.old)
        for key in ('alpha', 'beta', 'live'):
            (self.one / key).unlink()
        reopened = StripeStore(self.root, self.volumes())
        self.assertEqual(reopened.read('alpha'), self.original['alpha'])
        self.assertEqual(reopened.read('live'), self.original['live'])
        for operation in (reopened.read, reopened.scrub):
            with self.assertRaises(Unrecoverable):
                operation('beta')
        self.assertFalse((self.one / 'beta').exists())
        reopened.put('gamma', b'gamma-data')
        self.assertEqual(reopened.read('gamma'), b'gamma-data')
        self.spare.chmod(0o500)
        try:
            with self.assertRaises(OSError):
                reopened.put('delta', b'delta-data')
            self.assertFalse((self.root / 'delta.json').exists())
        finally:
            self.spare.chmod(0o700)
        reopened.put('delta', b'delta-data')
        self.assertEqual(reopened.read('delta'), b'delta-data')

    def test_retirement_gate_and_final_layout(self):
        for key, payload in self.original.items():
            self.store.put(key, payload)
        self.store.begin_replace(0, self.spare)
        self.assertTrue(self.store.replace_piece('alpha'))
        self.assertTrue(self.store.replace_piece('live'))
        saved_old = self.base / 'old-copy'
        saved_one = self.base / 'one-copy'
        shutil.copytree(self.old, saved_old)
        shutil.copytree(self.one, saved_one)
        shutil.rmtree(self.old)
        for key in self.original:
            (self.one / key).unlink()
        for key in self.original:
            shutil.copyfile(saved_one / key, self.one / key)
        store = StripeStore(self.root, self.volumes())
        self.assertEqual(store.read('beta'), self.original['beta'])
        with self.assertRaises(ReplacementIncomplete) as caught:
            store.finish_replace()
        self.assertEqual((caught.exception.key, caught.exception.indices), ('beta', (0,)))
        self.assertTrue(store.replace_piece('beta'))
        width = len((self.spare / 'beta').read_bytes())
        (self.spare / 'beta').write_bytes(b'?' * width)
        with self.assertRaises(ReplacementIncomplete) as caught:
            store.finish_replace()
        self.assertEqual((caught.exception.key, caught.exception.indices), ('beta', (0,)))
        self.assertEqual(store.scrub('beta'), (0,))
        held = (self.one / 'alpha').read_bytes()
        (self.one / 'alpha').unlink()
        self.assertEqual(store.read('alpha'), self.original['alpha'])
        with self.assertRaises(ReplacementIncomplete) as caught:
            StripeStore(self.root, self.volumes()).finish_replace()
        self.assertEqual((caught.exception.key, caught.exception.indices), ('alpha', (1,)))
        (self.one / 'alpha').write_bytes(held)
        self.assertIsNone(store.finish_replace())
        reopened = StripeStore(self.root, self.volumes())
        for key, payload in self.original.items():
            self.assertEqual(reopened.read(key), payload)
        # Old volume returns; the spare is still authoritative.
        shutil.copytree(saved_old, self.old)
        (self.spare / 'alpha').unlink()
        self.assertEqual(reopened.read('alpha'), self.original['alpha'])
        self.assertEqual(reopened.scrub('alpha'), (0,))
        self.assertTrue((self.spare / 'alpha').exists())
        (self.spare / 'alpha').unlink()
        (self.one / 'alpha').unlink()
        for operation in (reopened.read, reopened.scrub):
            with self.assertRaises(Unrecoverable):
                operation('alpha')

    def test_one_scrub_fills_both_indices_needed_for_retirement(self):
        for key, payload in self.original.items():
            self.store.put(key, payload)
        (self.one / 'alpha').unlink()
        self.assertIsNone(self.store.begin_replace(0, self.spare))
        self.assertEqual(self.store.read('alpha'), self.original['alpha'])
        self.assertEqual(self.store.scrub('alpha'), (0, 1))
        self.assertTrue((self.spare / 'alpha').exists())
        self.assertTrue((self.one / 'alpha').exists())
        for key in ('beta', 'live'):
            self.assertEqual(self.store.scrub(key), (0,))
        self.assertIsNone(self.store.finish_replace())
        for key, payload in self.original.items():
            self.assertEqual(StripeStore(self.root, self.volumes()).read(key), payload)

    def test_controls_and_idempotence(self):
        self.store.put('item', b'payload')
        with self.assertRaises(ValueError):
            self.store.finish_replace()
        with self.assertRaises(ValueError):
            self.store.replace_piece('item')
        for index, spare in ((-1, self.spare), (3, self.spare), ('0', self.spare), (0, self.base / 'absent')):
            with self.assertRaises(ValueError):
                self.store.begin_replace(index, spare)
        self.assertIsNone(self.store.begin_replace(1, self.spare))
        with self.assertRaises(ValueError):
            self.store.begin_replace(2, self.spare)
        with self.assertRaises(FileNotFoundError):
            self.store.replace_piece('unknown')
        with self.assertRaises(FileExistsError):
            self.store.put('item', b'other')
        calls = []
        self.assertTrue(self.store.replace_piece('item', on_written=calls.append))
        self.assertEqual(calls, ['item'])
        self.assertFalse(self.store.replace_piece('item', on_written=calls.append))
        self.assertEqual(calls, ['item'])
        self.assertIsNone(self.store.finish_replace())
        self.assertIsNone(self.store.finish_replace())
        self.assertIsNone(self.store.begin_replace(1, self.spare))
        with self.assertRaises(ValueError):
            self.store.replace_piece('item')

    def test_put_survives_interrupted_maintenance_and_old_volume_loss(self):
        self.store.put('alpha', self.original['alpha'])
        self.store.begin_replace(0, self.spare)
        self.store.replace_piece('alpha')
        shutil.rmtree(self.old)
        self.store.put('fresh', b'fresh-payload')
        (self.two / 'fresh').unlink()
        reopened = StripeStore(self.root, self.volumes())
        self.assertEqual(reopened.read('fresh'), b'fresh-payload')
        self.assertEqual(reopened.scrub('fresh'), (2,))
        self.assertTrue((self.two / 'fresh').exists())
