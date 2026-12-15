#!/usr/bin/env python3
"""native_root: the lock names no host folder; the box's admin file names the compiler lane."""

import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import native_root as nr  # noqa: E402


def reader(text):
    return lambda path: None if text is None else text.encode()


class NativeRoot(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(lambda: os.rmdir(self.tmp))

    def test_the_lock_must_carry_the_placeholder(self):
        with self.assertRaises(Exception):
            nr.native_root("/home/someone/native-build", given=self.tmp)

    def test_the_shipped_lock_names_no_host_folder(self):
        with open(os.path.join(os.path.dirname(nr.__file__), "hello.lock.json")) as f:
            lock = json.load(f)
        self.assertEqual(lock["compiler"]["root"], nr.NATIVE_BUILD)
        self.assertNotIn("/home/", json.dumps(lock))

    def test_given_folder_wins(self):
        self.assertEqual(nr.native_root(nr.NATIVE_BUILD, given=self.tmp), self.tmp)

    def test_admin_file_names_the_folder(self):
        self.assertEqual(
            nr.native_root(nr.NATIVE_BUILD, read=reader(self.tmp + "\n")), self.tmp
        )

    def test_no_admin_file_keeps_the_placeholder_unless_needed(self):
        self.assertEqual(
            nr.native_root(nr.NATIVE_BUILD, read=reader(None)), nr.NATIVE_BUILD
        )
        with self.assertRaises(Exception) as e:
            nr.native_root(nr.NATIVE_BUILD, read=reader(None), need=True)
        self.assertIn(nr.CONFIG, str(e.exception))

    def test_relative_root_and_slash_refused(self):
        for bad in ("native-build", "/", self.tmp + "/missing"):
            with self.assertRaises(Exception):
                nr.native_root(nr.NATIVE_BUILD, given=bad)

    def test_link_in_the_path_refused(self):
        link = self.tmp + "-link"
        os.symlink(self.tmp, link)
        self.addCleanup(os.unlink, link)
        with self.assertRaises(Exception):
            nr.native_root(nr.NATIVE_BUILD, given=link)

    def test_admin_file_must_be_root_owned(self):
        f = os.path.join(self.tmp, "cfg")
        with open(f, "w") as out:
            out.write(self.tmp)
        self.addCleanup(os.unlink, f)
        if os.getuid() != 0:
            with self.assertRaises(Exception):
                nr.admin_bytes(f)
        self.assertIsNone(nr.admin_bytes(os.path.join(self.tmp, "absent")))


if __name__ == "__main__":
    unittest.main()
