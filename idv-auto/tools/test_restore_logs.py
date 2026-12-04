# -*- coding: utf-8 -*-
"""日志选择性恢复工具的纯离线契约。"""
import os
import sys
import tempfile
import unittest
from unittest import mock
import subprocess
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tools import restore_logs


class ArchiveManifestTests(unittest.TestCase):
    def test_parse_and_select_only_regression_directories(self):
        records = restore_logs.parse_slt("""
Path = logs/wasd_map_gt/a.png
Size = 123
Folder = -

Path = logs/wasd_map_gt/sub/b.png
Size = 456
Folder = -

Path = logs/not_needed/huge.png
Size = 999999
Folder = -
""")
        selected = restore_logs.select_entries(records, ("wasd_map_gt",))
        self.assertEqual([x["Path"] for x in selected],
                         ["logs/wasd_map_gt/a.png", "logs/wasd_map_gt/sub/b.png"])
        self.assertEqual(sum(int(x["Size"]) for x in selected), 579)

    def test_missing_requested_directory_fails_before_extraction(self):
        records = restore_logs.parse_slt("Path = logs/live/a.png\nSize = 1\n")
        with self.assertRaisesRegex(restore_logs.RecoveryError, "nav_probe"):
            restore_logs.select_entries(records, ("live", "nav_probe"))

    def test_include_patterns_use_logs_subtrees_only(self):
        self.assertEqual(restore_logs.include_patterns(("live", "_q5")),
                         ["logs/live/*", "logs/_q5/*"])

    def test_directory_records_are_not_verified_as_files(self):
        records = restore_logs.parse_slt("""
Path = logs/live/subdir
Size = 0
Attributes = D

Path = logs/live/subdir/frame.png
Size = 123
Attributes = A
""")
        selected = restore_logs.select_entries(records, ("live",))
        self.assertEqual([x["Path"] for x in selected], ["logs/live/subdir/frame.png"])

    def test_default_manifest_uses_actual_q5_frames_directory(self):
        self.assertIn("_q5_frames", restore_logs.LOG_DIRS)
        self.assertNotIn("_q5", restore_logs.LOG_DIRS)


class VolumeGateTests(unittest.TestCase):
    def test_incomplete_or_still_downloading_is_not_ready(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for index in range(1, 8):
                (root / restore_logs.volume_name(index)).write_bytes(b"x")
            self.assertFalse(restore_logs.volumes_ready(root))
            (root / restore_logs.volume_name(8)).write_bytes(b"x")
            (root / (restore_logs.volume_name(8) + ".baiduyun.p.downloading")).write_bytes(b"x")
            self.assertFalse(restore_logs.volumes_ready(root))

    def test_all_nonempty_final_volumes_are_ready(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for index in range(1, 9):
                (root / restore_logs.volume_name(index)).write_bytes(b"x")
            self.assertTrue(restore_logs.volumes_ready(root))

    def test_unrelated_download_does_not_block_but_matching_temp_does(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for index in range(1, 9):
                (root / restore_logs.volume_name(index)).write_bytes(b"x")
            (root / "other-file.baiduyun.p.downloading").write_bytes(b"x")
            self.assertTrue(restore_logs.volumes_ready(root))
            (root / (restore_logs.volume_name(8) + ".gopeed.tmp")).write_bytes(b"x")
            self.assertFalse(restore_logs.volumes_ready(root))


class IntegrityGateTests(unittest.TestCase):
    def test_archive_integrity_requires_7z_test_success(self):
        completed = mock.Mock(returncode=1, stdout="unexpected end")
        with mock.patch.object(restore_logs.subprocess, "run", return_value=completed):
            ok, _ = restore_logs.archive_integrity(Path("7z"), Path("downloads"))
            self.assertFalse(ok)

    def test_watch_retries_integrity_instead_of_starting_recovery_early(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for index in range(1, 9):
                (root / restore_logs.volume_name(index)).write_bytes(b"x")
            with mock.patch.object(restore_logs, "archive_integrity",
                                   side_effect=[(False, "incomplete"), (True, "ok")]) as integrity, \
                    mock.patch.object(restore_logs.time, "sleep"):
                restore_logs.wait_for_volumes(root, poll=0, seven_zip=Path("7z"),
                                              log=lambda _message: None)
            self.assertEqual(integrity.call_count, 2)


class SevenZipIntegrationTests(unittest.TestCase):
    @unittest.skipUnless(restore_logs.DEFAULT_7Z.is_file(), "需要本机 7-Zip")
    def test_real_7z_selective_include_excludes_other_logs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "source"
            for name in restore_logs.LOG_DIRS:
                folder = source / "logs" / name
                folder.mkdir(parents=True)
                (folder / "sample.txt").write_text(name, encoding="utf-8")
            other = source / "logs" / "not_needed"
            other.mkdir(parents=True)
            (other / "huge.txt").write_text("do not restore", encoding="utf-8")
            archive = root / restore_logs.volume_name(1)
            created = subprocess.run(
                [str(restore_logs.DEFAULT_7Z), "a", "-t7z", str(archive), "logs"],
                cwd=source, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, encoding="utf-8", errors="replace", check=False,
            )
            self.assertEqual(created.returncode, 0, created.stdout)
            manifest = subprocess.run(
                [str(restore_logs.DEFAULT_7Z), "l", "-slt", "-sccUTF-8", str(archive)],
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, encoding="utf-8", errors="replace", check=False,
            )
            self.assertEqual(manifest.returncode, 0, manifest.stdout)
            selected = restore_logs.select_entries(restore_logs.parse_slt(manifest.stdout))
            includes = root / "includes.txt"
            includes.write_text("\n".join(restore_logs.include_patterns()) + "\n",
                                encoding="utf-8")
            output = root / "output"
            extracted = subprocess.run(
                [str(restore_logs.DEFAULT_7Z), "x", str(archive), f"-o{output}",
                 "-y", f"@{includes}", "-sccUTF-8"],
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, encoding="utf-8", errors="replace", check=False,
            )
            self.assertEqual(extracted.returncode, 0, extracted.stdout)
            self.assertEqual(len(selected), len(restore_logs.LOG_DIRS))
            self.assertFalse((output / "logs" / "not_needed" / "huge.txt").exists())
            for name in restore_logs.LOG_DIRS:
                self.assertEqual((output / "logs" / name / "sample.txt").read_text(
                    encoding="utf-8"), name)


class CleanupGateTests(unittest.TestCase):
    def test_success_allows_cleanup(self):
        self.assertTrue(restore_logs.cleanup_allowed(0, "合计 1100 项，通过 1100，失败 0"))

    def test_only_known_prep_contract_failures_can_allow_cleanup(self):
        output = """失败项：
    - 窄带判据全对 3/3
    - PrepCountdownReader 的读数里**带了** cur/tot 两个字段（结构契约） -- None
"""
        self.assertTrue(restore_logs.cleanup_allowed(1, output))

    def test_missing_frames_or_unrelated_failure_blocks_cleanup(self):
        self.assertFalse(restore_logs.cleanup_allowed(
            1, "失败项：\n    - 窄带判据全对 3/3\nFileNotFoundError logs/live/a.png"))
        self.assertFalse(restore_logs.cleanup_allowed(
            1, "失败项：\n    - PC 新回归失败"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
