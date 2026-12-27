"""Synthetic filename tests. No camera images or external tools required."""

import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from raw_pair import RAW_EXTS, check_pairs


SCRIPT = Path(__file__).with_name("raw_pair.py").absolute()


class PairTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()  # macOS temp roots can start with /var.

    def files(self, *names):
        paths = [self.root / name for name in names]
        for path in paths:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
        return paths

    def run_cli(self, *args):
        return subprocess.run(
            [sys.executable, "-B", str(SCRIPT), *args],
            cwd=self.root, capture_output=True, text=True, timeout=10,
        )

    def test_extensions_and_mixed_case(self):
        for number, suffix in enumerate(sorted(RAW_EXTS)):
            self.files(f"shot.{number}{suffix.upper()}", f"SHOT.{number}.JpEg")
        report = check_pairs(self.root)
        self.assertEqual(len(RAW_EXTS), 17)
        self.assertEqual(len(report["groups"]), 17)
        self.assertEqual(report["summary"]["paired"], 17)

    def test_nested_folders_never_cross_match(self):
        self.files("camera-a/001.cr3", "camera-b/001.jpg", "001.JPG")
        self.assertEqual(check_pairs(self.root)["summary"]["missing_raw"], 1)
        summary = check_pairs(self.root, recursive=True)["summary"]
        self.assertEqual(summary["missing_raw"], 2)
        self.assertEqual(summary["missing_jpeg"], 1)
        self.assertEqual(summary["paired"], 0)

    def test_explicit_subset_only_and_overlapping_inputs(self):
        raw, jpg = self.files("trip/A.NEF", "trip/a.jpg")
        self.assertEqual(check_pairs([raw])["groups"][0]["status"], "missing_jpeg")
        roots = [raw, jpg, self.root, raw.parent, raw]
        report = check_pairs(roots, recursive=True)
        self.assertEqual(report, check_pairs(reversed(roots), recursive=True))
        self.assertEqual(report["groups"], [{
            "status": "paired", "raw": [str(raw)], "jpeg": [str(jpg)], "conflicts": [],
        }])

    def test_duplicate_candidates_are_all_retained(self):
        paths = self.files("a.raf", "a.arw", "a.jpg", "b.cr3", "b.jpg", "b.jpeg")
        groups = check_pairs(paths)["groups"]
        self.assertEqual([group["status"] for group in groups], ["ambiguous"] * 2)
        self.assertCountEqual(
            [path for group in groups for path in group["raw"] + group["jpeg"]],
            list(map(str, paths)),
        )

    def test_two_raw_files_with_no_jpeg_are_ambiguous(self):
        self.files("a.raf", "a.dng")
        self.assertEqual(check_pairs(self.root)["summary"]["ambiguous"], 1)

    def test_only_known_differences_make_a_conflict(self):
        raw, jpg = self.files("a.arw", "a.jpg")
        fields = {raw: {"date": "day 1", "device_raw": "A"}}
        self.assertEqual(check_pairs(self.root, metadata=fields)["summary"]["paired"], 1)
        fields[str(jpg)] = {"date": "day 2", "device_raw": "B"}
        report = check_pairs(self.root, metadata=fields)
        self.assertEqual(report["summary"]["conflict"], 1)
        self.assertEqual(report["groups"][0]["conflicts"], ["date", "device_raw"])

    def test_metadata_padding_unicode_and_missing_date(self):
        raw, jpg = self.files("x.dng", "x.jpeg")
        tags = {
            raw: {"date": "未知时间", "device_raw": "Café  A\0 ".encode()},
            jpg: {"date": "2026:01:02 12:00:00", "device_raw": "Cafe\u0301 A"},
        }
        self.assertEqual(check_pairs(self.root, metadata=tags)["summary"]["paired"], 1)
        tags[jpg]["device_raw"] = "Café B"
        group = check_pairs(self.root, metadata=tags)["groups"][0]
        self.assertEqual(group["conflicts"], ["device_raw"])

    def test_nonphotos_and_appledouble_skipped_in_directories(self):
        self.files("._shot.NEF", "._shot.jpg", "notes.txt", "Movie.MOV", "frame.xmp")
        report = check_pairs(self.root)
        self.assertEqual(report["groups"], [])
        self.assertEqual(report["errors"], [])
        self.assertEqual(check_pairs(self.root / "notes.txt")["summary"]["errors"], 1)

    def test_links_and_link_ancestors(self):
        raw, jpg = self.files("card/a.nef", "external/a.jpg")
        folder_link = raw.parent / "linked"
        try:
            folder_link.symlink_to(jpg.parent, target_is_directory=True)
            (raw.parent / "a.jpg").symlink_to(jpg)
        except (OSError, NotImplementedError) as exc:
            self.skipTest(f"Symlinks unavailable: {exc}")
        report = check_pairs(raw.parent, recursive=True)
        self.assertEqual(len(report["groups"]), 1)
        self.assertEqual(report["summary"]["missing_jpeg"], 1)
        for path in (folder_link, folder_link / "a.jpg", raw.parent / "a.jpg"):
            self.assertEqual(check_pairs(path)["summary"]["errors"], 1)

    def test_scan_error_is_reported(self):
        with patch("os.scandir", side_effect=PermissionError(13, "Permission denied")):
            report = check_pairs(self.root)
        self.assertEqual(report["summary"]["errors"], 1)
        self.assertEqual(report["errors"][0]["path"], str(self.root))

    def test_no_photo_read_or_modification(self):
        paths = self.files("abc.NEF", "abc.JPG")
        for path in paths:
            path.write_bytes(b"synthetic")
        before = [(p.stat().st_size, p.stat().st_mtime_ns) for p in paths]
        with patch("builtins.open", side_effect=AssertionError("unexpected open")), \
             patch("io.open", side_effect=AssertionError("unexpected open")):
            self.assertEqual(check_pairs(self.root)["summary"]["paired"], 1)
        self.assertEqual(before, [(p.stat().st_size, p.stat().st_mtime_ns) for p in paths])
        self.assertEqual([p.read_bytes() for p in paths], [b"synthetic"] * 2)
        self.assertCountEqual(self.root.iterdir(), paths)

    def test_cli_report_and_issue_filter(self):
        self.files("card/A.NEF", "card/A.JPG", "card/B.CR3")
        complete = self.run_cli("card")
        self.assertEqual(complete.returncode, 1)
        self.assertIn("PAIRED", complete.stdout)
        self.assertIn("MISSING JPEG", complete.stdout)
        issues = self.run_cli(".", "--json", "-r", "--issues-only")
        self.assertEqual(issues.returncode, 1)
        report = json.loads(issues.stdout)
        self.assertEqual(report["summary"]["paired"], 1)
        self.assertEqual(len(report["groups"]), 1)
        self.assertEqual(report["groups"][0]["raw"], [os.path.join("card", "B.CR3")])

    def test_cli_exit_codes_and_partial_report(self):
        self.files("A.NEF", "A.JPG", "B.CR3")
        good = self.run_cli("A.NEF", "A.JPG", "--issues-only", "--json")
        self.assertEqual(good.returncode, 0)
        self.assertEqual(json.loads(good.stdout)["groups"], [])
        bad = self.run_cli("missing-directory", "B.CR3", "--json")
        self.assertEqual(bad.returncode, 2)
        report = json.loads(bad.stdout)
        self.assertEqual(report["summary"]["errors"], 1)
        self.assertEqual(report["summary"]["missing_jpeg"], 1)
        self.assertEqual(bad.stderr, "")

    def test_empty_input(self):
        with self.assertRaises(ValueError):
            check_pairs([])
        self.assertEqual(check_pairs("")["summary"]["errors"], 1)
        self.assertEqual(self.run_cli().returncode, 2)


if __name__ == "__main__":
    unittest.main()
