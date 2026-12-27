"""Audit RAW and JPEG companions by filename, without opening any photos."""

from __future__ import annotations

import argparse
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
import json
import os
from pathlib import Path
import stat
import sys
from typing import TypedDict
import unicodedata

__version__ = "0.1.0"

RAW_EXTS = frozenset({
    ".3fr", ".arw", ".cr2", ".cr3", ".dng", ".fff", ".iiq", ".mos", ".nef",
    ".nrw", ".orf", ".pef", ".raf", ".raw", ".rw2", ".srw", ".x3f",
})
JPEG_EXTS = frozenset({".jpg", ".jpeg"})
_PHOTO_EXTS = RAW_EXTS | JPEG_EXTS
_STATUSES = ("paired", "missing_raw", "missing_jpeg", "ambiguous", "conflict")
PathInput = str | os.PathLike[str]


class Group(TypedDict):
    status: str
    raw: list[str]
    jpeg: list[str]
    conflicts: list[str]


class ScanError(TypedDict):
    path: str
    message: str


class Report(TypedDict):
    summary: dict[str, int]
    groups: list[Group]
    errors: list[ScanError]


def _identity(path: PathInput) -> str:
    # Collapse repeated inputs without following links or changing folder case.
    return os.path.abspath(path)


def _is_link(info: os.stat_result) -> bool:
    # Windows junctions can point outside a root even on Python 3.10.
    return stat.S_ISLNK(info.st_mode) or (
        os.name == "nt"
        and bool(info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)
    )


def _supported(path: Path) -> bool:
    # A macOS AppleDouble sidecar often has the exact suffix of its photo.
    return not path.name.startswith("._") and path.suffix.lower() in _PHOTO_EXTS


def _inspect_input(path: Path) -> os.stat_result:
    # Inspect every component before normalizing '..' or enumerating a folder.
    for part in (*reversed(path.parents), path):
        info = part.lstat()
        if _is_link(info):
            raise ValueError("Explicit input contains a symbolic link or junction")
    return info


def _collect(
    inputs: Iterable[PathInput], recursive: bool
) -> tuple[dict[str, str], list[ScanError]]:
    photos: dict[str, str] = {}
    errors: list[ScanError] = []
    visited: set[str] = set()

    def problem(path: PathInput, exc: OSError | ValueError) -> None:
        message = exc.strerror if isinstance(exc, OSError) else str(exc)
        errors.append({"path": os.fspath(path), "message": message or "Scan failed"})

    def remember(path: Path) -> None:
        photos.setdefault(_identity(path), os.path.normpath(path))

    roots = sorted(set(map(os.fspath, inputs)))
    if not roots:
        raise ValueError("Provide at least one file or directory")

    for root in roots:
        path = Path(root)
        try:
            if not root:
                raise ValueError("Empty input path")
            info = _inspect_input(path)
            if stat.S_ISREG(info.st_mode) and _supported(path):
                remember(path)
                continue
            if not stat.S_ISDIR(info.st_mode):
                raise ValueError("Expected a RAW file, JPEG file or directory")
        except (OSError, ValueError) as exc:
            problem(root, exc)
            continue

        pending = [path]
        while pending:
            folder = pending.pop()
            key = _identity(folder)
            if key in visited:
                continue
            visited.add(key)
            try:
                with os.scandir(folder) as entries:
                    for entry in entries:
                        try:
                            if entry.is_symlink() or (
                                os.name == "nt" and _is_link(entry.stat(follow_symlinks=False))
                            ):
                                continue
                            if entry.is_dir(follow_symlinks=False):
                                if recursive:
                                    pending.append(Path(entry.path))
                            elif entry.is_file(follow_symlinks=False):
                                photo = Path(entry.path)
                                if _supported(photo):
                                    remember(photo)
                        except OSError as exc:
                            problem(entry.path, exc)
            except OSError as exc:
                problem(folder, exc)

    errors.sort(key=lambda error: error["path"])
    return photos, errors


def _metadata_text(value: object) -> str:
    """Remove padding and normalize representation, keeping case significant."""
    if value is None:
        return ""
    if isinstance(value, bytes):
        value = value.decode("utf-8", errors="replace")
    text = unicodedata.normalize("NFC", str(value))
    while True:
        cleaned = text.strip().strip("\0")
        if cleaned == text:
            return " ".join(text.split())
        text = cleaned


def _conflicts(left: Mapping[str, object], right: Mapping[str, object]) -> list[str]:
    fields = []
    for field in ("date", "device_raw"):
        a, b = _metadata_text(left.get(field)), _metadata_text(right.get(field))
        # Some source catalogs mark missing dates with this placeholder.
        if a and b and "未知时间" not in (a, b) and a != b:
            fields.append(field)
    return fields


def check_pairs(
    paths: PathInput | Iterable[PathInput],
    *,
    recursive: bool = False,
    metadata: Mapping[PathInput, Mapping[str, object]] | None = None,
) -> Report:
    """Group supported filenames in the supplied files and directories.

    Groups require the same parent directory and a case-insensitive stem.
    Optional metadata maps paths to date and/or device_raw values. Relative
    paths use the process working directory. Only conflicting known values
    prevent pairing. No embedded metadata is read. Check errors before relying
    on any missing-file result from a partial scan.
    """
    if isinstance(paths, (str, os.PathLike)):
        paths = [paths]
    photos, errors = _collect(paths, recursive)
    tags = {_identity(p): fields for p, fields in (metadata or {}).items()}
    buckets: dict[tuple[str, str], list[str]] = defaultdict(list)
    for key in photos:
        path = Path(key)
        buckets[(str(path.parent), path.stem.casefold())].append(key)

    groups: list[Group] = []
    summary = dict.fromkeys(_STATUSES, 0)
    summary["errors"] = len(errors)
    for _, keys in sorted(buckets.items()):
        raw, jpeg = [], []
        for key in sorted(keys):
            target = raw if Path(key).suffix.lower() in RAW_EXTS else jpeg
            target.append(key)
        conflicts = []
        if len(raw) > 1 or len(jpeg) > 1:
            status = "ambiguous"
        elif not raw:
            status = "missing_raw"
        elif not jpeg:
            status = "missing_jpeg"
        else:
            conflicts = _conflicts(tags.get(raw[0], {}), tags.get(jpeg[0], {}))
            status = "conflict" if conflicts else "paired"

        summary[status] += 1
        groups.append({
            "status": status,
            "raw": [photos[k] for k in raw],
            "jpeg": [photos[k] for k in jpeg],
            "conflicts": conflicts,
        })

    return {"summary": summary, "groups": groups, "errors": errors}


def _display(path: str) -> str:
    # Prevent unusual filenames from adding lines or control codes to a report.
    return path if path.isprintable() else repr(path)


def _print_text(report: Report) -> None:
    for group in report["groups"]:
        label = group["status"].upper().replace("_", " ")
        names = " + ".join(map(_display, group["raw"] + group["jpeg"]))
        print(f"{label:<14}{names}")
    for error in report["errors"]:
        print(f"ERROR         {_display(error['path'])}: {error['message']}", file=sys.stderr)
    print(
        "{paired} paired | {missing_raw} missing RAW | {missing_jpeg} missing JPEG | "
        "{ambiguous} ambiguous | {conflict} conflicts | {errors} errors".format(**report["summary"])
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="raw-pair",
        description="Check same-folder RAW and JPEG companions by name. Never opens photos.",
        epilog="Exit codes: 0 clean, 1 pairing issues, 2 invalid input or incomplete scan.",
    )
    parser.add_argument("paths", metavar="PATH", nargs="+", help="File or directory to inspect")
    parser.add_argument("-r", "--recursive", action="store_true", help="Include subdirectories")
    parser.add_argument("--issues-only", action="store_true", help="Hide pairs and keep all counts")
    parser.add_argument("--json", action="store_true", help="Write a single JSON report to stdout")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    args = parser.parse_args(argv)
    report = check_pairs(args.paths, recursive=args.recursive)
    if args.issues_only:
        report["groups"] = [g for g in report["groups"] if g["status"] != "paired"]
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        _print_text(report)

    if report["errors"]:
        return 2
    return int(any(g["status"] != "paired" for g in report["groups"]))


if __name__ == "__main__":
    raise SystemExit(main())
