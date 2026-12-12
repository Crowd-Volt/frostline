#!/usr/bin/env python3
"""configure/build logs belong to one invocation. Fake cmake and ninja; nothing is compiled.

An existing log or record for a label's step is refused before any command runs, so an old
run's output can neither be appended to nor read as a fresh run's result.
"""
import argparse
import hashlib
import json
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import core_build as cb  # noqa: E402

FAKE = """#!/bin/sh
echo "$0 $*" >> "$FAKE_CALLS"
name=$(basename "$0")
prev=""
target=""
for a in "$@"; do
  if [ "$name" = cmake ] && [ "$prev" = -B ]; then : > "$a/build.ninja"; fi
  prev="$a"; target="$a"
done
echo "$name run $FAKE_RUN target $target"
if [ -n "$FAKE_SIGNAL" ] && [ "$target" = "$FAKE_SIGNAL" ]; then
  kill -9 $$
fi
if [ -n "$FAKE_FAIL" ] && [ "$target" = "$FAKE_FAIL" ]; then
  echo "FAILED: $target"
  echo "src/x.c:1:1: error: fake failure in run $FAKE_RUN"
  exit "${FAKE_CODE:-1}"
fi
exit 0
"""


def digest(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def snapshot(d):
    return {n: digest(os.path.join(d, n)) for n in sorted(os.listdir(d))} if os.path.isdir(d) else None


class Logs(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="core-build-logs-")
        self.saved = (cb.PRIVATE, cb.LIMIT, dict(os.environ))
        cb.PRIVATE, cb.LIMIT = self.tmp, []
        bindir = os.path.join(cb.toolchain_dir(), "usr", "bin")
        os.makedirs(bindir)
        for tool in ("cmake", "ninja", "bison", "flex"):  # configure refuses before cmake without bison and flex
            with open(os.path.join(bindir, tool), "w") as f:
                f.write(FAKE)
            os.chmod(os.path.join(bindir, tool), 0o755)
        self.calls = os.path.join(self.tmp, "calls")
        os.environ.update(FAKE_CALLS=self.calls, FAKE_RUN="r1")
        for k in ("FAKE_FAIL", "FAKE_CODE", "FAKE_SIGNAL"):
            os.environ.pop(k, None)

    def tearDown(self):
        cb.PRIVATE, cb.LIMIT = self.saved[0], self.saved[1]
        os.environ.clear()
        os.environ.update(self.saved[2])
        shutil.rmtree(self.tmp)

    def ncalls(self):
        if not os.path.exists(self.calls):
            return 0
        with open(self.calls) as f:
            return len(f.readlines())

    def runs(self, label):
        return os.path.join(self.tmp, "runs", label)

    def configure(self, label):
        return cb.step_configure(argparse.Namespace(label=label, source_label=None, with_deps=False))

    def build(self, label):
        return cb.step_build(argparse.Namespace(label=label, target=None, keep_going=True, ninja_keep_going=False))

    def configured_tree(self, label):
        os.makedirs(os.path.join(self.tmp, "build", label))
        open(os.path.join(self.tmp, "build", label, "build.ninja"), "w").close()

    def test_old_logs_and_records_are_refused_unchanged(self):
        old_log = b"\n$ ninja system_kernel\nFAILED: x.o\nx.c:59:7: error: call to undeclared function 'strncmp'\n"
        cases = {"log-and-record": {"build.log": old_log, "build-2026-10-29T094254Z.json": b"{}\n"},
                 "log-only": {"build.log": old_log},
                 "record-only": {"build-2026-10-29T090642Z.json": b"{}\n"},
                 "new-style-record": {"build.json": b"{}\n"}}
        for label, files in cases.items():
            with self.subTest(label=label):
                os.makedirs(self.runs(label))
                for name, data in files.items():
                    with open(os.path.join(self.runs(label), name), "wb") as f:
                        f.write(data)
                self.configured_tree(label)
                before = snapshot(self.runs(label))
                with self.assertRaises(SystemExit):
                    self.build(label)
                self.assertEqual(self.ncalls(), 0)
                self.assertEqual(snapshot(self.runs(label)), before)

    def test_fresh_build_reports_only_its_own_run(self):
        self.assertEqual(self.configure("fresh"), 0)
        os.environ["FAKE_RUN"] = "r2"
        self.assertEqual(self.build("fresh"), 0)
        with open(os.path.join(self.runs("fresh"), "build.json")) as f:
            rec = json.load(f)
        self.assertEqual([t["exit"] for t in rec["targets"]], [0] * len(cb.LOCK["core_targets"]))
        self.assertEqual(rec["first_errors"], [])
        with open(os.path.join(self.runs("fresh"), "build.log")) as f:
            text = f.read()
        self.assertEqual(text.count("ninja run r2 target"), len(cb.LOCK["core_targets"]))
        self.assertNotIn("run r1", text)
        self.assertEqual(rec["log_sha256"], digest(os.path.join(self.runs("fresh"), "build.log")))

    def test_rerun_is_refused_before_any_command(self):
        self.configure("again")
        self.build("again")
        calls, before = self.ncalls(), snapshot(self.runs("again"))
        with self.assertRaises(SystemExit):
            self.build("again")
        self.assertEqual(self.ncalls(), calls)
        self.assertEqual(snapshot(self.runs("again")), before)

    def test_failure_cannot_be_turned_into_a_pass_on_the_same_label(self):
        self.configure("fail")
        os.environ.update(FAKE_FAIL="platform", FAKE_RUN="r3")
        self.assertEqual(self.build("fail"), 1)
        with open(os.path.join(self.runs("fail"), "build.json")) as f:
            rec = json.load(f)
        self.assertEqual({t["target"]: t["exit"] for t in rec["targets"]}["platform"], 1)
        self.assertTrue(rec["first_errors"])
        self.assertTrue(all("r3" in e or e.startswith("FAILED:") for e in rec["first_errors"]))
        os.environ.pop("FAKE_FAIL")
        calls, before = self.ncalls(), snapshot(self.runs("fail"))
        with self.assertRaises(SystemExit):
            self.build("fail")
        self.assertEqual((self.ncalls(), snapshot(self.runs("fail"))), (calls, before))

    def test_configure_refused_before_cmake(self):
        os.makedirs(self.runs("cfg"))
        with open(os.path.join(self.runs("cfg"), "configure.log"), "wb") as f:
            f.write(b"old configure output\n")
        before = snapshot(self.runs("cfg"))
        with self.assertRaises(SystemExit):
            self.configure("cfg")
        self.assertEqual(self.ncalls(), 0)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "build", "cfg")))
        self.assertEqual(snapshot(self.runs("cfg")), before)
        self.assertEqual(self.configure("cfg2"), 0)
        calls = self.ncalls()
        with self.assertRaises(SystemExit):
            self.configure("cfg2")
        self.assertEqual(self.ncalls(), calls)

    def cli(self, *argv):
        old = sys.argv
        sys.argv = ["core_build.py"] + list(argv)
        try:
            return cb.main()
        finally:
            sys.argv = old

    def targets(self, label):
        with open(os.path.join(self.runs(label), "build.json")) as f:
            return {t["target"]: t["exit"] for t in json.load(f)["targets"]}

    def test_status_positive(self):
        self.configure("ok")
        self.assertEqual(self.cli("build", "--label", "ok", "--keep-going"), 0)
        self.assertEqual(set(self.targets("ok").values()), {0})

    def test_status_positive_error(self):
        self.configure("err")
        os.environ.update(FAKE_FAIL="system_kernel", FAKE_CODE="3")
        self.assertEqual(self.cli("build", "--label", "err", "--keep-going"), 1)
        t = self.targets("err")
        self.assertEqual(t["system_kernel"], 3)
        self.assertEqual({k: v for k, v in t.items() if k != "system_kernel"}, {k: 0 for k in t if k != "system_kernel"})

    def test_status_negative_signal(self):
        self.configure("sig")
        os.environ["FAKE_SIGNAL"] = "system_pthread"  # the last core target: every other target exits 0
        self.assertEqual(max([0, -9]), 0)  # why folding with max() was wrong
        self.assertEqual(self.cli("build", "--label", "sig", "--keep-going"), 1)
        t = self.targets("sig")
        self.assertEqual(t["system_pthread"], -9)
        self.assertEqual(sorted(set(t.values())), [-9, 0])
        self.assertEqual((cb.status(0, -9), cb.status(0, 0), cb.status(2), cb.status(0, 0, -15)), (1, 0, 1, 1))

    def test_configure_status_follows_cmake(self):
        os.environ.update(FAKE_FAIL=cb.LOCK["cmake_profile"][-1], FAKE_CODE="2")  # cmake's last argument
        self.assertEqual(self.configure("cfgfail"), 1)
        with open(os.path.join(self.runs("cfgfail"), "configure.json")) as f:
            self.assertEqual(json.load(f)["result"]["exit"], 2)

    def test_build_needs_a_configured_tree(self):
        with self.assertRaises(SystemExit):
            self.build("none")
        self.assertEqual(self.ncalls(), 0)
        self.assertEqual(snapshot(self.runs("none")), None)


if __name__ == "__main__":
    unittest.main()
