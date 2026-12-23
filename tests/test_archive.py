"""tools/archive_versions.py: old version folders become checked zips; nothing in use is ever touched."""

from __future__ import annotations

import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import archive_versions as av  # noqa: E402


class ArchiveCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.home = Path(self._tmp.name) / "Smith"
        self.home.mkdir()
        for name in ("Smith_v1.0.0", "Smith_v1.10.0", "Smith_v1.9.0", "Smith_v2.0.0", "Smith_v3.0.0"):
            self.version(name)
        (self.home / "CURRENT").write_text("Smith_v3.0.0\n", encoding="utf-8")
        (self.home / "data").mkdir()
        (self.home / "data" / "state.json").write_text("{}", encoding="utf-8")
        (self.home / "Smith_v9.9.9.txt").write_text("a file, not a version folder", encoding="utf-8")
        self.said = []

    def tearDown(self):
        self._tmp.cleanup()

    def version(self, name):
        folder = self.home / name
        (folder / "smith" / "__pycache__").mkdir(parents=True)
        (folder / ".venv" / "Scripts").mkdir(parents=True)
        (folder / "smith" / "engine.py").write_text(f"# {name}\n" * 50, encoding="utf-8")
        (folder / "smith" / "__pycache__" / "engine.pyc").write_bytes(b"\x00" * 100)
        (folder / ".venv" / "Scripts" / "python.exe").write_bytes(b"\x01" * 5000)
        (folder / "run_smith.py").write_text("print(1)\n", encoding="utf-8")
        (folder / "empty.txt").write_text("", encoding="utf-8")

    def run_it(self, **kw):
        return av.run(self.home, say=self.said.append, **kw)

    def folders(self):
        return sorted(p.name for p in self.home.iterdir() if p.is_dir() and p.name.startswith("Smith_v"))

    def test_versions_sort_by_number_not_by_letters(self):
        self.assertEqual([f.name for _v, f in av.versions(self.home)],
                         ["Smith_v1.0.0", "Smith_v1.9.0", "Smith_v1.10.0", "Smith_v2.0.0", "Smith_v3.0.0"])

    def test_current_and_the_one_before_it_stay(self):
        self.assertEqual(self.run_it(), 0)
        self.assertEqual(self.folders(), ["Smith_v2.0.0", "Smith_v3.0.0"])
        zips = sorted(p.name for p in (self.home / "backups").iterdir())
        self.assertEqual(zips, ["Smith_v1.0.0_code.zip", "Smith_v1.10.0_code.zip", "Smith_v1.9.0_code.zip"])
        with zipfile.ZipFile(self.home / "backups" / "Smith_v1.9.0_code.zip") as zf:
            self.assertEqual(sorted(zf.namelist()), ["Smith_v1.9.0/empty.txt", "Smith_v1.9.0/run_smith.py",
                                                     "Smith_v1.9.0/smith/engine.py"])
            self.assertEqual(zf.read("Smith_v1.9.0/smith/engine.py"), (self.home / "Smith_v2.0.0" / "smith" / "engine.py")
                             .read_bytes().replace(b"v2.0.0", b"v1.9.0"))
        self.assertTrue((self.home / "data" / "state.json").exists(), "nothing but version folders is touched")
        self.assertIn("Freed", self.said[-1])

    def test_the_version_in_use_is_never_packed_even_when_it_is_not_the_newest(self):
        (self.home / "CURRENT").write_text("Smith_v1.9.0", encoding="utf-8")       # a rollback is in effect
        self.assertEqual(self.run_it(keep=0), 0)
        self.assertEqual(self.folders(), ["Smith_v1.9.0"])

    def test_without_current_nothing_happens(self):
        (self.home / "CURRENT").unlink()
        self.assertEqual(self.run_it(), 1)
        self.assertEqual(len(self.folders()), 5)
        (self.home / "CURRENT").write_text("Smith_v7.7.7", encoding="utf-8")       # names a folder that is not there
        self.assertEqual(self.run_it(), 0)
        self.assertEqual(len(self.folders()), 5)
        self.assertIn("Nothing to pack.", self.said)

    def test_a_dry_run_changes_nothing(self):
        self.assertEqual(self.run_it(dry_run=True), 0)
        self.assertEqual(len(self.folders()), 5)
        self.assertFalse((self.home / "backups").exists())

    def test_a_zip_that_does_not_match_keeps_the_folder(self):
        folder = self.home / "Smith_v1.0.0"
        good = self.home / "good.zip"
        with zipfile.ZipFile(good, "w") as zf:
            for path in av.code_files(folder):
                zf.write(path, folder.name + "/" + path.relative_to(folder).as_posix())
        self.assertTrue(av.matches(good, folder)[0])
        (folder / "run_smith.py").write_text("print(2)\n", encoding="utf-8")       # same size, other content
        ok, why = av.matches(good, folder)
        self.assertFalse(ok)
        self.assertIn("differs", why)
        (folder / "new.py").write_text("x", encoding="utf-8")
        self.assertIn("holds", av.matches(good, folder)[1])
        good.write_bytes(b"not a zip")
        self.assertIn("does not open", av.matches(good, folder)[1])

    def test_an_older_zip_of_the_same_name_is_not_overwritten(self):
        (self.home / "backups").mkdir()
        (self.home / "backups" / "Smith_v1.0.0_code.zip").write_bytes(b"someone else's file")
        self.assertEqual(self.run_it(), 0)
        self.assertEqual((self.home / "backups" / "Smith_v1.0.0_code.zip").read_bytes(), b"someone else's file")
        self.assertTrue((self.home / "backups" / "Smith_v1.0.0_code_2.zip").exists())
        self.assertNotIn("Smith_v1.0.0", self.folders())

    def test_running_twice_is_harmless(self):
        self.run_it()
        self.assertEqual(self.run_it(), 0)
        self.assertIn("Nothing to pack.", self.said)

    def test_the_command_line(self):
        import contextlib
        import io
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(av.main(["x"]), 2)
            self.assertEqual(av.main(["x", str(self.home), "--keep"]), 2)
            self.assertEqual(av.main(["x", str(self.home), "--keep", "3", "--dry-run"]), 0)
            self.assertEqual(len(self.folders()), 5)
            self.assertEqual(av.main(["x", "--keep", "2", str(self.home)]), 0)
        self.assertEqual(self.folders(), ["Smith_v1.10.0", "Smith_v2.0.0", "Smith_v3.0.0"])


if __name__ == "__main__":
    unittest.main()
