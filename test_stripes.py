import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from stripes import StripeStore, Unrecoverable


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
