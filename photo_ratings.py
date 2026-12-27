"""Read standard photo ratings without decoding image pixels.

read_rating(path) accepts a single regular file. read_photo_rating(fd) supports
open descriptors on systems with os.pread. Neither API modifies the input.

Supported fields are EXIF Rating and RatingPercent in classic TIFF IFD0 or
ExifIFD, and xmp:Rating in JPEG APP1 or TIFF tag 700. Some RAW formats use
the same TIFF directories. Camera-specific fields and sidecars are ignored.
RatingPercent ranges follow the Microsoft Windows property specification:
https://learn.microsoft.com/en-us/windows/win32/properties/props-system-rating
"""

import argparse
import json
import os
import stat
import struct
import sys
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Literal, TypedDict
from xml.etree import ElementTree

__version__ = '0.1.0'
__all__ = ['Rating', 'read_rating', 'read_photo_rating', 'main']

MAX_METADATA_BYTES = 2 * 1024 * 1024
MAX_XMP_BYTES = 1024 * 1024
MAX_IFD_ENTRIES = 4096
MAX_JPEG_SEGMENTS = 4096
_EXIF = b'Exif\0\0'
_XMP = b'http://ns.adobe.com/xap/1.0/\0'
_EXTENDED_XMP = b'http://ns.adobe.com/xmp/extension/\0'
_RATING_NAME = '{http://ns.adobe.com/xap/1.0/}Rating'
_EXTENDED_NAME = '{http://ns.adobe.com/xmp/note/}HasExtendedXMP'
_SOURCES = ('exif:Rating', 'exif:RatingPercent', 'xmp:Rating')
_EXTENSIONS = {'.jpg', '.jpeg', '.tif', '.tiff', '.nef', '.nrw', '.dng', '.arw', '.cr2'}


class Rating(TypedDict):
    """A rating of zero means no standard stars. None means no reliable value."""

    rating: int | None
    rating_source: str
    rating_state: Literal['rated', 'unrated', 'unsupported', 'error']
    rating_issue: str


class RatingReadError(ValueError):
    """Metadata is malformed, inconsistent or exceeds a limit."""


class UnsupportedRating(ValueError):
    """The file or rating uses an unsupported representation."""


def _result(value=None, source='', state='error', issue='') -> Rating:
    return Rating(rating=value, rating_source=source, rating_state=state, rating_issue=issue)


class _Reader:
    """Positional reads with a shared budget for file data and embedded EXIF."""

    def __init__(self, fd, *, own_file=False):
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise RatingReadError('Expected a regular file.')
        self.fd = fd
        self.size = info.st_size
        self.remaining = MAX_METADATA_BYTES
        self.own_file = own_file

    def spend(self, count):
        if count > self.remaining:
            raise RatingReadError('Metadata exceeds the read limit.')
        self.remaining -= count

    def read(self, offset, count):
        if offset < 0 or count < 0 or offset + count > self.size:
            raise RatingReadError('Truncated or out-of-bounds metadata.')
        self.spend(count)
        if hasattr(os, 'pread'):
            data = os.pread(self.fd, count, offset)
        elif self.own_file:
            # On Windows only seek within a file opened by read_rating().
            os.lseek(self.fd, offset, os.SEEK_SET)
            data = os.read(self.fd, count)
        else:
            raise UnsupportedRating('This platform requires read_rating(path).')
        if len(data) != count:
            raise RatingReadError('Incomplete metadata read.')
        return data


class _Candidates:
    def __init__(self):
        self.values = {}
        self.extended = False

    def add(self, source, value):
        self.values.setdefault(source, []).append(value)

    def result(self):
        # A malformed higher-priority field must surface as an issue.
        for source in _SOURCES:
            values = self.values.get(source, ())
            if not values:
                continue
            try:
                normalized = [_normalize(source, value) for value in values]
                if len(set(normalized)) != 1:
                    raise RatingReadError('Conflicting ratings in the same field.')
            except UnsupportedRating as exc:
                return _result(source=source, state='unsupported', issue=str(exc))
            except RatingReadError as exc:
                return _result(source=source, state='error', issue=str(exc))
            value = normalized[0]
            return _result(value, source, 'rated' if value else 'unrated')
        if self.extended:
            return _result(state='unsupported', issue='Extended XMP ratings are unsupported.')
        return _result(0, state='unrated')


def _normalize(source, value):
    if source == 'xmp:Rating':
        if not isinstance(value, str) or len(value) > 64:
            raise RatingReadError('Invalid XMP rating length.')
        try:
            if '_' in value:
                raise ValueError
            number = Decimal(value.strip())
        except (InvalidOperation, ValueError):
            raise RatingReadError('Invalid XMP rating.') from None
        if not number.is_finite() or number < -1 or number > 5:
            raise RatingReadError('XMP rating outside the valid range.')
        if number == -1:
            raise UnsupportedRating('XMP marks the image as rejected (-1).')
        if number != number.to_integral_value():
            raise UnsupportedRating('Fractional XMP ratings are unsupported.')
        return int(number)
    if type(value) is not int:
        raise RatingReadError('Invalid EXIF rating type.')
    if source == 'exif:Rating':
        if not 0 <= value <= 5:
            raise RatingReadError('EXIF Rating outside 0 to 5.')
        return value
    if not 0 <= value <= 99:
        raise RatingReadError('EXIF RatingPercent outside 0 to 99.')
    if value == 0:
        return 0
    return next(stars for upper, stars in ((12, 1), (37, 2), (62, 3), (87, 4), (99, 5))
                if value <= upper)


def _read_xmp(data, candidates):
    if len(data) > MAX_XMP_BYTES:
        raise RatingReadError('XMP exceeds the read limit.')
    try:
        text = data.decode('utf-8-sig').strip('\0 \t\r\n')
    except UnicodeDecodeError:
        raise UnsupportedRating('Only UTF-8 XMP is supported.') from None
    # Reject DTDs/entities before parsing, including UTF-16/32 disguised as UTF-8.
    if '\0' in text or '<!DOCTYPE' in text.upper() or '<!ENTITY' in text.upper():
        raise RatingReadError('Unsupported XML declaration in XMP.')
    try:
        root = ElementTree.fromstring(text)
    except (ElementTree.ParseError, LookupError, ValueError):
        raise RatingReadError('Malformed XMP XML.') from None
    for index, element in enumerate(root.iter()):
        if index >= 8192:
            raise RatingReadError('Too many XMP nodes.')
        if element.tag == _RATING_NAME:
            if len(element):
                raise RatingReadError('Expected a single XMP rating value.')
            candidates.add('xmp:Rating', element.text or '')
        if _RATING_NAME in element.attrib:
            candidates.add('xmp:Rating', element.attrib[_RATING_NAME])
        if element.tag == _EXTENDED_NAME or _EXTENDED_NAME in element.attrib:
            candidates.extended = True


def _read_tiff(read, size, candidates):
    """Read only IFD tables and selected fields, never strips/tiles/MakerNotes."""
    header = read(0, 8)
    if header[:4] in (b'II+\0', b'MM\0+'):
        raise UnsupportedRating('BigTIFF ratings are unsupported.')
    if header[:4] not in (b'II*\0', b'MM\0*'):
        raise RatingReadError('Invalid TIFF header in EXIF.')
    endian = '<' if header[:2] == b'II' else '>'
    first = struct.unpack(endian + 'I', header[4:8])[0]
    if first < 8:
        raise RatingReadError('Invalid first TIFF directory offset.')
    visited = set()

    def directory(offset, nested=False):
        if offset in visited or offset < 8 or offset + 2 > size:
            raise RatingReadError('Invalid or circular TIFF directory reference.')
        visited.add(offset)
        count = struct.unpack(endian + 'H', read(offset, 2))[0]
        if count > MAX_IFD_ENTRIES:
            raise RatingReadError('Too many TIFF directory entries.')
        table = read(offset + 2, count * 12 + 4)
        pointer = None
        for index in range(count):
            entry = table[index * 12:index * 12 + 12]
            tag, kind, length = struct.unpack(endian + 'HHI', entry[:8])
            if tag not in (0x4746, 0x4749, 700, 34665):
                continue
            if tag == 34665:
                if nested:
                    continue
                if kind != 4 or length != 1 or pointer is not None:
                    raise RatingReadError('Invalid EXIF directory pointer.')
                pointer = struct.unpack(endian + 'I', entry[8:12])[0]
            elif tag in (0x4746, 0x4749):
                if kind not in (1, 3, 4) or length != 1:
                    raise RatingReadError('Invalid EXIF rating field type or length.')
                widths = {1: (1, 'B'), 3: (2, 'H'), 4: (4, 'I')}
                width, fmt = widths[kind]
                value = struct.unpack(endian + fmt, entry[8:8 + width])[0]
                candidates.add('exif:Rating' if tag == 0x4746 else 'exif:RatingPercent', value)
            else:
                if kind not in (1, 2, 7) or not 0 < length <= MAX_XMP_BYTES:
                    raise RatingReadError('Invalid TIFF XMP type or length.')
                if length <= 4:
                    data = entry[8:8 + length]
                else:
                    start = struct.unpack(endian + 'I', entry[8:12])[0]
                    data = read(start, length)
                _read_xmp(data, candidates)
        if pointer is not None:
            directory(pointer, nested=True)

    directory(first)


def _read_jpeg(reader, candidates):
    offset = 2
    for _ in range(MAX_JPEG_SEGMENTS):
        if reader.read(offset, 1) != b'\xff':
            raise RatingReadError('Invalid JPEG marker.')
        offset += 1
        # Fill bytes are legal, but must share the finite read budget.
        marker = reader.read(offset, 1)[0]
        padding = 0
        while marker == 0xff:
            padding += 1
            if padding > 4096:
                raise RatingReadError('Too much JPEG marker padding.')
            offset += 1
            marker = reader.read(offset, 1)[0]
        offset += 1
        if marker == 0xd9:
            return
        if marker in (0x00, 0xd8) or 0xd0 <= marker <= 0xd7:
            raise RatingReadError('Invalid JPEG marker order.')
        if marker == 0x01:  # TEM has no length field.
            continue
        length = struct.unpack('>H', reader.read(offset, 2))[0]
        if length < 2 or offset + length > reader.size:
            raise RatingReadError('Invalid or truncated JPEG segment.')
        if marker == 0xda:  # Stop before compressed pixel data.
            return
        if marker == 0xe1:
            payload = reader.read(offset + 2, length - 2)
            if payload.startswith(_EXIF):
                tiff = payload[len(_EXIF):]

                def read(start, count):
                    reader.spend(count)
                    if start < 0 or count < 0 or start + count > len(tiff):
                        raise RatingReadError('Truncated or out-of-bounds JPEG EXIF data.')
                    return tiff[start:start + count]

                _read_tiff(read, len(tiff), candidates)
            elif payload.startswith(_XMP):
                _read_xmp(payload[len(_XMP):], candidates)
            elif payload.startswith(_EXTENDED_XMP):
                candidates.extended = True
        offset += length
    raise RatingReadError('Too many JPEG segments.')


def _inspect(fd, *, own_file=False) -> Rating:
    try:
        reader = _Reader(fd, own_file=own_file)
        header = reader.read(0, min(8, reader.size))
        candidates = _Candidates()
        if header[:2] == b'\xff\xd8':
            _read_jpeg(reader, candidates)
        elif header[:4] in (b'II*\0', b'MM\0*', b'II+\0', b'MM\0+'):
            _read_tiff(reader.read, reader.size, candidates)
        elif not header:
            raise RatingReadError('Empty file.')
        else:
            raise UnsupportedRating('Unsupported image container.')
        return candidates.result()
    except UnsupportedRating as exc:
        return _result(state='unsupported', issue=str(exc))
    except (RatingReadError, OSError) as exc:
        return _result(issue=str(exc))


def read_photo_rating(fd: int) -> Rating:
    """Read an open file descriptor without changing its position or ownership.

    Requires os.pread. Use read_rating(path) on platforms without that function.
    """
    return _inspect(fd)


def _link_or_reparse(info: os.stat_result) -> bool:
    """Treat Windows junctions and other reparse points as links during scans."""
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def read_rating(path: str | os.PathLike[str]) -> Rating:
    """Read standard stars from one photo, detecting its format from the header.

    A rated photo returns 1 to 5. An absent standard rating or explicit zero
    returns 0. Other states return None and a diagnostic in rating_issue.
    """
    try:
        info = os.lstat(path)
        if _link_or_reparse(info) or not stat.S_ISREG(info.st_mode):
            return _result(issue='Expected a regular file. Symlinks are skipped.')
        flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0)
        flags |= getattr(os, 'O_NONBLOCK', 0) | getattr(os, 'O_BINARY', 0)
        fd = os.open(path, flags)
        try:
            return _inspect(fd, own_file=True)
        finally:
            os.close(fd)
    except OSError as exc:
        return _result(issue=exc.strerror or str(exc))


def _scan(paths, recursive):
    """Visit directories in predictable order. Do not follow symlinks."""
    for path in paths:
        try:
            info = path.lstat()
            if _link_or_reparse(info):
                yield path, _result(issue='Expected a regular file or directory, not a link.')
                continue
            is_dir = stat.S_ISDIR(info.st_mode)
        except OSError as exc:
            yield path, _result(issue=exc.strerror or str(exc))
            continue
        if not is_dir:
            yield path, read_rating(path)
            continue
        pending = [path]
        while pending:
            folder = pending.pop()
            children = []
            try:
                with os.scandir(folder) as scan:
                    entries = sorted(scan, key=lambda item: item.name)
            except OSError as exc:
                yield folder, _result(issue=exc.strerror or str(exc))
                continue
            for entry in entries:
                # Resource forks on macOS volumes can look like real photos.
                if entry.name.startswith('._'):
                    continue
                item = Path(entry.path)
                try:
                    if os.name == 'nt' and _link_or_reparse(entry.stat(follow_symlinks=False)):
                        continue
                    if entry.is_dir(follow_symlinks=False):
                        if recursive:
                            children.append(item)
                    elif item.suffix.lower() in _EXTENSIONS and entry.is_file(follow_symlinks=False):
                        yield item, read_rating(item)
                except OSError as exc:
                    yield item, _result(issue=exc.strerror or str(exc))
            pending.extend(reversed(children))


def _display(value):
    """Keep file names with newlines and other control characters on one line."""
    return ''.join(c if c.isprintable() else ascii(c)[1:-1] for c in str(value))


def main(argv=None) -> int:
    """Run the command-line interface. Return 1 for incomplete scans."""
    parser = argparse.ArgumentParser(
        prog='photo-ratings',
        description='Read embedded star ratings from photos without changing them.',
        epilog='Directory scans select ' + ', '.join(sorted(_EXTENSIONS)) + '.',
    )
    parser.add_argument('paths', nargs='+', metavar='PATH',
                        help='photo file or directory')
    parser.add_argument('-r', '--recursive', action='store_true',
                        help='also scan subdirectories')
    parser.add_argument('--min-stars', type=int, choices=range(1, 6),
                        help='only list photos with at least this many stars')
    parser.add_argument('--json', action='store_true', help='print a JSON array')
    parser.add_argument('--version', action='version', version='%(prog)s ' + __version__)
    args = parser.parse_args(argv)

    if not all(args.paths):
        parser.error('Empty path. Use . to scan the working directory.')
    failed = False
    first = True
    if args.json:
        sys.stdout.write('[')
    for path, result in _scan(map(Path, args.paths), args.recursive):
        stars = result['rating']
        if stars is None:
            failed = True
            print(f"{_display(path)}: {result['rating_state']}: {_display(result['rating_issue'])}",
                  file=sys.stderr)
        if args.min_stars and (stars is None or stars < args.min_stars):
            continue
        if args.json:
            if not first:
                sys.stdout.write(',\n')
            json.dump({'path': str(path), **result}, sys.stdout)
            first = False
        else:
            label = f'{stars}/5' if stars else result['rating_state']
            print(f'{label}\t{_display(path)}')
    if args.json:
        print(']')
    return int(failed)


if __name__ == '__main__':
    raise SystemExit(main())
