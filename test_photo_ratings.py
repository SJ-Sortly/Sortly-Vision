"""Generate small metadata fixtures locally with the Python standard library."""

import io
import json
import os
import struct
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import photo_ratings as ratings

EXIF = b'Exif\0\0'
XMP = b'http://ns.adobe.com/xap/1.0/\0'
EXTENDED_XMP = b'http://ns.adobe.com/xmp/extension/\0'


def jpeg(*segments):
    """Only the APP1 segments and JPEG delimiters needed by the reader."""
    return b'\xff\xd8' + b''.join(
        b'\xff\xe1' + struct.pack('>H', 2 + len(payload)) + payload
        for payload in segments
    ) + b'\xff\xd9'


def xmp(value, *, as_attribute=True):
    ns = 'xmlns:xmp="http://ns.adobe.com/xap/1.0/"'
    if as_attribute:
        return f'<photo {ns} xmp:Rating="{value}"/>'.encode()
    return f'<photo {ns}><xmp:Rating>{value}</xmp:Rating></photo>'.encode()


def tiff(value, *, tag=0x4746, order='<'):
    signature = b'II' if order == '<' else b'MM'
    header = signature + struct.pack(order + 'HIH', 42, 8, 1)
    if tag == 700:
        # Header, count, directory entry and next-directory pointer use 26 bytes.
        return header + struct.pack(order + 'HHIII', tag, 1, len(value), 26, 0) + value
    return header + struct.pack(order + 'HHIH2xI', tag, 3, 1, value, 0)


class PhotoRatingsTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.file = self.root / 'frame.jpg'

    def check_rating(self, data, stars, state, source=''):
        self.file.write_bytes(data)
        record = ratings.read_rating(self.file)
        self.assertEqual(record['rating_state'], state, record)
        self.assertEqual(record['rating'], stars)
        self.assertEqual(record['rating_source'], source)
        self.assertEqual(bool(record['rating_issue']), stars is None)
        self.assertEqual(self.file.read_bytes(), data)

    def cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = ratings.main([str(a) for a in args])
        return code, out.getvalue(), err.getvalue()

    def test_exif_in_jpeg_and_both_tiff_byte_orders(self):
        for order in ('<', '>'):
            with self.subTest(order=order):
                self.check_rating(tiff(4, order=order), 4, 'rated', 'exif:Rating')
                self.check_rating(jpeg(EXIF + tiff(3, order=order)), 3, 'rated', 'exif:Rating')

    def test_nested_exif_directory(self):
        # IFD0 points to an ExifIFD with the rating.
        pointer = struct.pack('<HHHI4sI', 1, 34665, 4, 1, struct.pack('<I', 26), 0)
        data = tiff(2)
        self.check_rating(data[:8] + pointer + data[8:], 2, 'rated', 'exif:Rating')

    def test_rating_percent_thresholds(self):
        for stars, percent_range in enumerate(((0,), (1, 12), (13, 37), (38, 62),
                                               (63, 87), (88, 99))):
            for v in percent_range:
                with self.subTest(percent=v):
                    self.check_rating(tiff(v, tag=0x4749), stars,
                                      'rated' if stars else 'unrated', 'exif:RatingPercent')

    def test_xmp_attribute_and_element(self):
        for attribute in (True, False):
            packet = xmp('4.0', as_attribute=attribute)
            self.check_rating(jpeg(XMP + packet), 4, 'rated', 'xmp:Rating')
            self.check_rating(tiff(packet, tag=700), 4, 'rated', 'xmp:Rating')

    def test_explicit_priority(self):
        self.check_rating(jpeg(XMP + xmp(5), EXIF + tiff(2)), 2, 'rated', 'exif:Rating')
        self.check_rating(jpeg(XMP + xmp(3), EXIF + tiff(7)), None, 'error', 'exif:Rating')

    def test_duplicate_metadata(self):
        self.check_rating(jpeg(XMP + xmp(3), XMP + xmp('3.0')), 3, 'rated', 'xmp:Rating')
        self.check_rating(jpeg(XMP + xmp(3), XMP + xmp(4)), None, 'error', 'xmp:Rating')

    def test_unrated_and_explicit_zero(self):
        self.check_rating(jpeg(), 0, 'unrated')
        self.check_rating(jpeg(XMP + xmp(0)), 0, 'unrated', 'xmp:Rating')
        self.check_rating(tiff(0), 0, 'unrated', 'exif:Rating')

    def test_unknown_containers_and_extended_xmp(self):
        for data in (b'other', b'II+\0' + bytes(12), jpeg(EXTENDED_XMP), xmp(4)):
            self.check_rating(data, None, 'unsupported')

    def test_unknown_or_invalid_xmp_values(self):
        for value in (-1, 2.5):
            self.check_rating(jpeg(XMP + xmp(value)), None, 'unsupported', 'xmp:Rating')
        for value in ('NaN', '4.7.1', '1_0', 'Inf', -2, 6):
            self.check_rating(jpeg(XMP + xmp(value)), None, 'error', 'xmp:Rating')

    def test_broken_metadata(self):
        for data in (b'', b'II*\0', b'\xff\xd8\xff\xe1', jpeg(EXIF + b'header'),
                     jpeg(XMP + b'<bad>'), jpeg(XMP + b'<!DOCTYPE photo><photo/>'),
                     tiff(xmp(4), tag=700)[:-1]):
            with self.subTest(header=data[:8]):
                self.check_rating(data, None, 'error')

    def test_metadata_budget(self):
        with patch.object(ratings, 'MAX_METADATA_BYTES', 16):
            self.check_rating(jpeg(XMP + xmp(2)), None, 'error')

    @unittest.skipUnless(hasattr(os, 'pread'), 'Descriptor API requires os.pread')
    def test_caller_retains_descriptor_and_position(self):
        self.file.write_bytes(jpeg(EXIF + tiff(5)))
        with self.file.open('rb', buffering=0) as handle:
            handle.seek(2)
            self.assertEqual(ratings.read_photo_rating(handle.fileno())['rating'], 5)
            self.assertEqual(handle.tell(), 2)
            self.assertEqual(handle.read(2), b'\xff\xe1')

    def test_cli_recursive_filter_and_json(self):
        self.file.write_bytes(jpeg(EXIF + tiff(2)))
        folder = self.root / 'sub'
        folder.mkdir()
        raw = folder / 'Mountain view.NEF'
        raw.write_bytes(tiff(4))
        (folder / 'skip.txt').write_bytes(b'ignored')
        code, out, err = self.cli('--json', self.root)
        self.assertEqual((code, err), (0, ''))
        self.assertEqual([row['path'] for row in json.loads(out)], [str(self.file)])
        code, out, err = self.cli('-r', '--min-stars', 4, '--json', self.root)
        self.assertEqual((code, err), (0, ''))
        self.assertEqual(json.loads(out), [{'path': str(raw), 'rating': 4,
                                           'rating_source': 'exif:Rating',
                                           'rating_state': 'rated', 'rating_issue': ''}])

    def test_cli_reports_failures_with_or_without_filter(self):
        self.file.write_bytes(b'unknown container')
        missing = self.root / 'missing.jpg'
        code, out, err = self.cli('--json', self.file, missing)
        self.assertEqual(code, 1)
        self.assertIn('missing.jpg', err)
        self.assertEqual([row['rating_state'] for row in json.loads(out)], ['unsupported', 'error'])
        code, out, err = self.cli('--json', '--min-stars', 1, self.file, missing)
        self.assertEqual((code, json.loads(out)), (1, []))
        self.assertIn('unsupported', err)
        self.assertIn('missing.jpg', err)

    def test_cli_text_and_invalid_filter(self):
        self.file.write_bytes(jpeg(XMP + xmp(5)))
        self.assertEqual(self.cli(self.file), (0, f'5/5\t{self.file}\n', ''))
        with self.assertRaises(SystemExit) as problem:
            self.cli('--min-stars', 6, self.file)
        self.assertEqual(problem.exception.code, 2)

    def test_empty_path_cannot_accidentally_scan_current_folder(self):
        with self.assertRaises(SystemExit) as exc:
            self.cli('')
        self.assertEqual(exc.exception.code, 2)

    def test_directory_skips_appledouble(self):
        self.file.write_bytes(jpeg(XMP + xmp(4)))
        (self.root / ('._' + self.file.name)).write_bytes(b'resource fork')
        code, out, err = self.cli('--json', self.root)
        self.assertEqual((code, err), (0, ''))
        self.assertEqual([item['path'] for item in json.loads(out)], [str(self.file)])

    def test_reparse_points_are_not_normal_directories(self):
        from types import SimpleNamespace
        import stat
        junction = SimpleNamespace(st_mode=stat.S_IFDIR,
                                   st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
        self.assertTrue(ratings._link_or_reparse(junction))
        self.assertFalse(ratings._link_or_reparse(SimpleNamespace(st_mode=stat.S_IFDIR)))

    def test_symlinks_are_skipped(self):
        self.file.write_bytes(jpeg())
        alias = self.root / 'alias.jpg'
        try:
            alias.symlink_to(self.file)
            (self.root / 'loop').symlink_to(self.root, target_is_directory=True)
        except (NotImplementedError, OSError):
            self.skipTest('Symlinks unavailable')
        code, out, err = self.cli('--recursive', '--json', self.root)
        self.assertEqual((code, err), (0, ''))
        self.assertEqual([row['path'] for row in json.loads(out)], [str(self.file)])
        self.assertEqual(ratings.read_rating(alias)['rating_state'], 'error')

    def test_cli_entry_point(self):
        proc = subprocess.run([sys.executable, '-B', '-m', 'photo_ratings', '--version'],
                              check=True, capture_output=True, text=True,
                              cwd=Path(__file__).resolve().parent)
        self.assertEqual(proc.stdout.strip(), f'photo-ratings {ratings.__version__}')


if __name__ == '__main__':
    unittest.main()
