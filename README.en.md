![Sortly Vision · Photo Ratings and RAW Pair](cover.svg)

# Sortly Vision

[简体中文](README.md) · English · [Mac app](https://sortlyvision.com/) · [Releases](https://github.com/SJ-Sortly/Sortly-Vision/releases) · [Tests](https://github.com/SJ-Sortly/Sortly-Vision/actions)

**Find your in-camera picks and check that every shot has its companion.** Two independent, read-only Python tools run locally. Neither uploads photos or changes the originals.

| Task | Tool | Reads |
| --- | --- | --- |
| List the photos you gave four or five stars | [Photo Ratings](photo_ratings.py) | Embedded standard ratings |
| Find a missing RAW or JPEG | [RAW Pair](raw_pair.py) | Names and directory structure |

## Try a camera card

Use Python 3.10 or newer. Download and extract the [source archive](https://github.com/SJ-Sortly/Sortly-Vision/archive/refs/heads/main.zip), then open a terminal in the extracted folder. Replace `DCIM` with your photo folder. On Windows, use `py` in place of `python3`.

```sh
python3 photo_ratings.py -r --min-stars 4 "DCIM"
python3 raw_pair.py -r --issues-only "DCIM"
```

If the folder contains `001.NEF`, `001.JPG` and `002.NEF`, the second command lists the missing companion and counts the complete pair.

```text
MISSING JPEG  DCIM/002.NEF
1 paired | 0 missing RAW | 1 missing JPEG | 0 ambiguous | 0 conflicts | 0 errors
```

Both scripts use the standard library. They accept multiple paths, `-r` or `--recursive` for subdirectories and `--json` for machine-readable output. To install both commands in an active virtual environment, run the following from the repository root.

```sh
python3 -m pip install .
photo-ratings --help
raw-pair --help
```

## Photo Ratings

Read EXIF Rating, EXIF RatingPercent or XMP Rating in that order of priority without decoding image pixels. Directory scans pick up JPEG, classic TIFF and compatible TIFF-based NEF, NRW, DNG, ARW and CR2 files. Explicit file arguments are detected by their headers.

```python
from photo_ratings import read_rating

result = read_rating("DCIM/001.JPG")
if result["rating_state"] == "rated":
    print(result["rating"], result["rating_source"])
```

- `rated` is 1–5 stars. `unrated` means no supported standard value was found or the value is zero.
- `unsupported` covers unsupported formats or rating conventions. `error` covers unreadable or inconsistent data. Both return `None` for `rating`.
- Separate XMP sidecars, extended XMP, BigTIFF and proprietary camera tags are outside the reader's scope. A camera may still show a private rating for an unrated file.

`--min-stars` filters the output, but unreadable and unsupported files still generate diagnostics on stderr. `--json` emits an array with the path, rating, source, state and diagnostic for each result.

## RAW Pair

One RAW and one JPEG with the same case-insensitive filename stem in the same directory form a pair. Files in separate folders stay separate. Multiple candidates are reported as `ambiguous`. Scans skip symlinks and macOS `._` sidecars. Provide physical input paths without symlink components.

The CLI matches filenames without opening photos. The Python API also accepts optional catalog metadata. If two known dates or camera identifiers disagree, the group is marked `conflict`.

```python
from raw_pair import check_pairs

report = check_pairs("DCIM", recursive=True, metadata={
    "DCIM/001.NEF": {"device_raw": "Camera A"},
    "DCIM/001.JPG": {"device_raw": "Camera B"},
})
print(report["summary"])
```

Metadata keys are file paths relative to the working directory or absolute paths. Each value can contain `date` and `device_raw`. `--json` returns `summary`, `groups` and `errors`. `--issues-only` hides clean groups while preserving totals. A filename match does not verify image contents or backup integrity.

| Exit code | Photo Ratings | RAW Pair |
| --- | --- | --- |
| `0` | Scan completed | No issues, possibly no supported files |
| `1` | Unsupported or unreadable input | Missing companion, ambiguous group or metadata conflict |
| `2` | Invalid arguments | Invalid arguments or incomplete scan |

## Contributing

Run `python3 -B -m unittest discover -v`. Tests generate temporary filenames and metadata. Please use synthetic examples in [issues](https://github.com/SJ-Sortly/Sortly-Vision/issues) and pull requests. Omit real photos, private paths and GPS data.

This repository contains the tools, tests and documentation under the [MIT License](LICENSE). The Sortly Vision desktop application, color engine and experimental models are separate projects.
