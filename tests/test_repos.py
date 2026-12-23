"""3.29.0: a key file that git tracks is on its way to GitHub. Smith reads the index itself and runs nothing."""

import shutil
import struct
import subprocess
import unittest

from smith.checks import repos
from tests.helpers import FleetCase


def index_v2(names, version=2, extended=()):
    """The bytes of a git index holding these names (version 2 or 3; `extended` names get the long flag form)."""
    out = [b"DIRC", struct.pack(">II", version, len(names))]
    for name in names:
        raw = name.encode("utf-8")
        long = name in extended
        flags = min(len(raw), 0x0FFF) | (0x4000 if long else 0)
        entry = b"\0" * 60 + struct.pack(">H", flags) + (b"\0\0" if long else b"") + raw
        entry += b"\0" * (8 - len(entry) % 8)
        out.append(entry)
    return b"".join(out) + b"\0" * 20


def index_v4(names):
    out, previous = [b"DIRC", struct.pack(">II", 4, len(names))], b""
    for name in names:
        raw = name.encode("utf-8")
        same = 0
        while same < min(len(raw), len(previous)) and raw[same] == previous[same]:
            same += 1
        drop = len(previous) - same
        assert drop < 128, "the test writer only writes one-byte numbers"
        out.append(b"\0" * 60 + struct.pack(">H", min(len(raw), 0x0FFF)) + bytes([drop]) + raw[same:] + b"\0")
        previous = raw
    return b"".join(out) + b"\0" * 20


class RepoCase(FleetCase):
    def repo(self, rel, names, url="https://github.com/someone/thing.git", index=index_v2):
        self.put(f"{rel}/.git/index", index(names))
        self.put(f"{rel}/.git/config", '[core]\n\tbare = false\n' + (f'[remote "origin"]\n\turl = {url}\n' if url else ""))
        return self.root / rel

    def run_r(self, now=None):
        return self.look(repos.run, now=now)


class TestReading(RepoCase):
    NAMES = ["README.md", "home/.env.example", "smith/__init__.py", "smith/checks/repos.py", "tests/data/.env"]

    def test_every_index_version_gives_the_same_names(self):
        self.assertEqual(repos.tracked(self.repo("A", self.NAMES)), self.NAMES)
        self.assertEqual(repos.tracked(self.repo("B", self.NAMES, index=lambda n: index_v2(n, 3, {"smith/__init__.py"}))), self.NAMES)
        self.assertEqual(repos.tracked(self.repo("C", self.NAMES, index=index_v4)), self.NAMES)
        long = "deep/" * 900 + "file.txt"                       # longer than the 12 bits the flags can hold
        self.assertEqual(repos.tracked(self.repo("D", ["a.txt", long])), ["a.txt", long])

    def test_a_damaged_or_foreign_index_is_unreadable_not_a_crash(self):
        good = index_v2(self.NAMES)
        for raw in (b"", b"DIRC", b"NOPE" + good[4:], good[:40], good[:12] + b"\xff" * 30,
                    b"DIRC" + struct.pack(">II", 9, 1) + good[12:], b"DIRC" + struct.pack(">II", 2, 5_000_000)):
            self.put("X/.git/index", raw)
            self.assertIsNone(repos.tracked(self.root / "X"), raw[:16])
        self.assertIsNone(repos.tracked(self.root / "Nowhere"))

    @unittest.skipUnless(shutil.which("git"), "git is not installed here")
    def test_it_agrees_with_git_itself(self):
        repo = self.root / "Real"
        repo.mkdir()
        for name in ("a.txt", "sub/b.txt", "sub/deeper/c with space.txt", ".env", "sub/.env.example"):
            self.put(f"Real/{name}", "x")
        git = lambda *args: subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, timeout=60)  # noqa: E731
        if git("init", "-q").returncode != 0:
            self.skipTest("git init did not work here")
        git("add", "-A")
        listed = sorted(git("ls-files").stdout.split("\n")[:-1])
        self.assertEqual(len(listed), 5)
        self.assertEqual(sorted(repos.tracked(repo)), listed)
        git("update-index", "--index-version", "4")
        self.assertEqual(sorted(repos.tracked(repo)), listed, "version 4 packs the names; the answer is the same")
        self.assertEqual(repos.key_files(repos.tracked(repo)), [".env"])

    def test_key_files_are_the_real_ones_only(self):
        names = [".env", "home/.env", "home/.env.example", "tests/data/.env", "examples/mcp_auth.json", "x/mcp_auth.json",
                 "x/.env.local", "notes/env.txt", "x/.environment"]
        self.assertEqual(repos.key_files(names), [".env", "home/.env", "x/mcp_auth.json", "x/.env.local"])

    def test_a_file_name_cannot_smuggle_formatting_or_extra_lines_into_a_message(self):
        ugly = "x/`**@everyone**`\nCRITICAL: all is lost/.env"
        self.repo("Hestia", ["a.py", ugly, "y/" + "k" * 400 + "/.env"])
        f = self.run_r().findings[0]
        self.assertEqual(f.count, 2)
        listed = [line for line in f.detail.splitlines() if line.startswith("\u2022")]
        self.assertEqual(len(listed), 2, "one line per file, whatever the name holds")
        self.assertEqual(f.detail.count("`"), 4, "each name sits in its own code span and cannot end it early")
        self.assertEqual(repos.safe_name("My *bold* @repo", loose=True), "My ?bold? ?repo")
        self.assertTrue(all(len(line) < 200 for line in listed))
        self.assertEqual(repos.safe_name("home/.env"), "home/.env")

    def test_the_push_address_never_shows_a_name_or_password(self):
        repo = self.repo("A", ["a"], url="https://someone:ghp_abcdefghijklmnopqrstuvwxyz0123456789@github.com/someone/thing.git")
        self.assertEqual(repos.remote(repo), "https://github.com/someone/thing.git")
        self.assertEqual(repos.remote(self.repo("B", ["a"], url="")), "")
        self.assertEqual(repos.remote(self.root / "Nowhere"), "")

    def test_repos_are_found_where_the_fleet_keeps_them_and_not_inside_what_is_skipped(self):
        for rel in ("Meowth/_github_repo", "_iterations/repos/nines", "Hestia", "Zapp/Zapp_v6/.venv/Lib/pkg",
                    "_to_delete/Old/repo", "A/B/C/D/too_deep", "Hestia/inner"):
            self.repo(rel, ["a"])
        found = sorted(str(p.relative_to(self.root)).replace("\\", "/") for p in repos.find_repos(self.root))
        self.assertEqual(found, ["Hestia", "Meowth/_github_repo", "_iterations/repos/nines"])


class TestFlag(RepoCase):
    def test_a_clean_fleet_is_silent(self):
        self.repo("Meowth/_github_repo", ["README.md", "home/.env.example", "tests/data/.env"])
        self.repo("Hestia", ["a.py"], url="")
        self.assertEqual(self.keys(self.run_r()), set())

    def test_a_tracked_key_file_is_critical_when_the_repo_is_pushed_and_a_warning_when_it_is_not(self):
        self.repo("Meowth/_github_repo", ["README.md", "home/.env"])
        self.repo("Hestia", ["a.py", ".env", "x/mcp_auth.json"], url="")
        ctx = self.run_r()
        flags = sorted(ctx.findings, key=lambda f: f.level)
        self.assertEqual([f.level for f in flags], ["critical", "warning"])
        pushed, local = flags
        self.assertTrue(pushed.key.startswith("security.repo_keys."))
        self.assertEqual(pushed.title, "A key file is set to be pushed to GitHub from _github_repo")
        self.assertIn("https://github.com/someone/thing.git", pushed.detail)
        self.assertIn("home/.env", pushed.detail)
        self.assertIn("did not open the files", pushed.detail)
        self.assertIn("Meowth\\_github_repo", pushed.where)
        self.assertEqual(local.title, "Git is tracking 2 key files in Hestia")
        self.assertEqual(local.count, 2)
        from smith import advice
        self.assertIn("git rm --cached", advice.for_key(pushed.key)["do"])

    def test_the_answer_stands_between_walks_and_follows_the_repo_after_the_next_one(self):
        self.repo("Hestia", ["a.py", ".env"])
        self.assertEqual(len(self.run_r().findings), 1)
        self.repo("Hestia", ["a.py"])                                   # taken out of git
        self.assertEqual(len(self.run_r(now=self.now + 120).findings), 1, "not walked again yet")
        self.assertEqual(len(self.run_r(now=self.now + 700).findings), 0)
        self.repo("Hestia", ["a.py", ".env"])
        self.assertEqual(len(self.run_r(now=self.now + 1400).findings), 1)
        self.state["mem"]["repos"]["found"] = "nonsense"                # a damaged memory is simply rebuilt
        self.assertEqual(len(self.run_r(now=self.now + 1500).findings), 1)

    def test_a_long_list_is_cut_for_discord_and_whole_for_the_app(self):
        self.repo("Hestia", [f"k{i:02d}/.env" for i in range(12)])
        f = self.run_r().findings[0]
        self.assertIn("and 4 more", f.detail)
        self.assertEqual(len(f.items), 12)


if __name__ == "__main__":
    unittest.main()
