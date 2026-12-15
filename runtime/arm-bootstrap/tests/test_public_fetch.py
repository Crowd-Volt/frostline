#!/usr/bin/env python3
"""What a fresh public host fetches: the cache's submodules and the pinned host packages.

source: the lock names the submodules the core build needs, every fetched one is checked out at its gitlink, and a
checkout at a path no gitlink names (an extra or a moved submodule) is refused. deps: a package apt no longer serves comes
from Launchpad by its exact file name and is refused unless its sha256 is the pin. configure: missing host tools are named
before cmake runs. Every repository and package here is a local fixture; nothing is fetched from the network.
"""
import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import core_build as cb  # noqa: E402

GIT_ENV = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", "GIT_AUTHOR_NAME": "t",
           "GIT_AUTHOR_EMAIL": "t@example.invalid", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid",
           "GIT_AUTHOR_DATE": "2026-01-01T00:00:00Z", "GIT_COMMITTER_DATE": "2026-01-01T00:00:00Z"}


def run(*cmd, cwd=None):
    return subprocess.run(cmd, cwd=cwd, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          text=True).stdout.strip()


def repo(path, files):
    os.makedirs(path, exist_ok=True)
    run("git", "init", "-q", "-b", "main", path)
    for name, text in files.items():
        os.makedirs(os.path.dirname(os.path.join(path, name)) or path, exist_ok=True)
        with open(os.path.join(path, name), "w") as f:
            f.write(text)
    run("git", "add", "-A", cwd=path)
    run("git", "commit", "-q", "-m", "c", cwd=path)
    return run("git", "rev-parse", "HEAD", cwd=path)


class Env(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="core-build-public-")
        self.addCleanup(shutil.rmtree, self.tmp)  # also when a setUp below fails
        self.saved = (cb.PRIVATE, cb.LIMIT, cb.LOCK, cb.LAUNCHPAD, cb.build_env, dict(os.environ))
        self.addCleanup(self.restore)
        for k in [k for k in os.environ if k.startswith("GIT_")]:
            del os.environ[k]
        os.environ.update(GIT_ENV)
        cb.PRIVATE, cb.LIMIT = os.path.join(self.tmp, "private"), []
        cb.LOCK = json.loads(json.dumps(cb.LOCK))

    def restore(self):
        cb.PRIVATE, cb.LIMIT, cb.LOCK, cb.LAUNCHPAD, cb.build_env = self.saved[:5]
        os.environ.clear()
        os.environ.update(self.saved[5])


class Source(Env):
    """The fork clone: a superproject with gitlinks ext/a and ext/b, each a checkout of its own beside it, at the work
    folder's fork/ (where base_replay.py fetch puts it)."""

    def setUp(self):
        super().setUp()
        self.cache = os.path.join(cb.PRIVATE, cb.FORK)
        repo(self.cache, {"README": "super"})
        self.subs = {p: repo(os.path.join(self.cache, p), {"f": p}) for p in ("ext/a", "ext/b")}
        for p, sha in self.subs.items():
            run("git", "update-index", "--add", "--cacheinfo", "160000,%s,%s" % (sha, p), cwd=self.cache)
        run("git", "commit", "-q", "-m", "links", cwd=self.cache)
        cb.LOCK["darling"].update(commit=run("git", "rev-parse", "HEAD", cwd=self.cache),
                                  tree=run("git", "rev-parse", "HEAD^{tree}", cwd=self.cache),
                                  submodules_required=["ext/a"])
        cb.LOCK["nested_submodules"] = []

    def source(self, label, fork=None):
        cb.step_source(argparse.Namespace(label=label, patched=False, fork=fork))
        with open(os.path.join(cb.rundir(label), "source.json")) as f:
            return json.load(f)

    def test_the_lock_pins_what_the_fork_is_never_where_a_clone_lives(self):
        self.assertNotIn("cache", self.saved[2]["darling"])
        self.assertEqual(set(self.saved[2]["darling"]) & {"url", "commit", "tree"}, {"url", "commit", "tree"})

    def test_no_work_folder_is_refused_and_says_what_it_is_for(self):
        cb.PRIVATE = None
        with self.assertRaisesRegex(SystemExit, r"set ARM_BOOTSTRAP_PRIVATE to the core build's work folder.*fetched by the pins"):
            self.source("nowork")

    def test_an_explicit_fork_is_cloned_from_where_it_is_named(self):
        elsewhere = os.path.join(self.tmp, "elsewhere")
        os.rename(self.cache, elsewhere)
        rec = self.source("named", fork=elsewhere)
        self.assertEqual(rec["cache"], elsewhere)
        with self.assertRaises(subprocess.CalledProcessError):   # the default fork/ is gone: nothing is guessed
            self.source("default")

    def test_every_fetched_submodule_at_its_gitlink_is_accepted(self):
        # a submodule whose own HEAD moved on is still checked out at the gitlink; a checkout nested in one is its own
        with open(os.path.join(self.cache, "ext/b/f"), "w") as f:
            f.write("later")
        run("git", "commit", "-q", "-am", "later", cwd=os.path.join(self.cache, "ext/b"))
        repo(os.path.join(self.cache, "ext/a/inner"), {"g": "nested"})
        rec = self.source("ok")
        self.assertEqual({s["path"]: s["sha"] for s in rec["submodules"]}, self.subs)
        self.assertEqual(run("git", "rev-parse", "HEAD", cwd=os.path.join(rec["source_tree"], "ext/b")), self.subs["ext/b"])

    def test_an_absent_optional_submodule_is_recorded_not_refused(self):
        shutil.rmtree(os.path.join(self.cache, "ext/b"))
        rec = self.source("partial")
        self.assertEqual(rec["absent_submodules"], ["ext/b"])

    def test_a_missing_required_submodule_is_refused(self):
        shutil.rmtree(os.path.join(self.cache, "ext/a"))
        with self.assertRaisesRegex(SystemExit, "required submodules not fetched in the cache: ext/a"):
            self.source("missing")

    def test_an_extra_checkout_is_refused(self):
        repo(os.path.join(self.cache, "ext/c"), {"f": "c"})
        with self.assertRaisesRegex(SystemExit, r"extra or moved submodules\): ext/c$"):
            self.source("extra")

    def test_a_moved_submodule_is_refused(self):
        os.makedirs(os.path.join(self.cache, "other"))
        os.rename(os.path.join(self.cache, "ext/b"), os.path.join(self.cache, "other/b"))
        with self.assertRaisesRegex(SystemExit, r"extra or moved submodules\): other/b$"):
            self.source("moved")

    def test_a_gitlink_the_cache_cannot_check_out_is_refused(self):
        sub = os.path.join(self.cache, "ext/b")
        shutil.rmtree(sub)
        repo(sub, {"f": "another history"})  # same path, the pinned commit is not in it
        with self.assertRaises(subprocess.CalledProcessError):
            self.source("offpin")


BASE_FIVE = ["src/external/darlingserver", "src/external/libkqueue", "src/external/libplatform", "src/external/libpthread",
             "src/external/xnu"]


class BaseOnlyClone(Env):
    """A clone made by base_replay.py fetch without --all holds the base's 5 submodules: enough to replay the base, not to
    build the core. The real lock's required set refuses it."""

    def test_the_lock_requires_more_than_the_base(self):
        required = self.saved[2]["darling"]["submodules_required"]
        self.assertTrue(set(BASE_FIVE) < set(required))
        self.assertIn("src/external/dyld", required)  # dyld is one of the lock's core_artifacts

    def test_a_base_only_clone_is_refused(self):
        required = self.saved[2]["darling"]["submodules_required"]
        cache = os.path.join(self.tmp, "cache")
        repo(cache, {"README": "super"})
        one = os.path.join(self.tmp, "one")
        sha = repo(one, {"f": "sub"})
        for p in required:
            run("git", "update-index", "--add", "--cacheinfo", "160000,%s,%s" % (sha, p), cwd=cache)
        run("git", "commit", "-q", "-m", "links", cwd=cache)
        for p in BASE_FIVE:
            shutil.copytree(one, os.path.join(cache, p))
        cb.LOCK["darling"].update(commit=run("git", "rev-parse", "HEAD", cwd=cache),
                                  tree=run("git", "rev-parse", "HEAD^{tree}", cwd=cache))
        cb.LOCK["nested_submodules"] = []
        with self.assertRaisesRegex(SystemExit, r"required submodules not fetched in the cache: .*src/external/dyld.*"
                                                r"base_replay.py fetch --all"):
            cb.step_source(argparse.Namespace(label="base-only", patched=False, fork=cache))


DEB = b"!<arch>\nfixture package bytes\n"


class Deps(Env):
    """apt fails for every package (a fake apt-get); Launchpad is a file:// folder of fixture debs."""

    def setUp(self):
        super().setUp()
        self.lp = os.path.join(self.tmp, "launchpad")
        os.makedirs(self.lp)
        with open(os.path.join(self.lp, "libfixture1_2.0-1ubuntu1_arm64.deb"), "wb") as f:
            f.write(DEB)
        cb.LAUNCHPAD = "file://" + self.lp + "/"
        self.fake = fake = os.path.join(self.tmp, "bin")
        os.makedirs(fake)
        self.extracted = os.path.join(self.tmp, "extracted")
        self.apt_calls = os.path.join(self.tmp, "apt-calls")
        for name, body in (("apt-get", 'echo "$*" >> "%s"\necho \'E: Version not found\' >&2\nexit 100\n' % self.apt_calls),
                           ("dpkg-deb", 'echo "$*" >> "%s"\nexit 0\n' % self.extracted)):
            with open(os.path.join(fake, name), "w") as f:
                f.write("#!/bin/sh\n" + body)
            os.chmod(os.path.join(fake, name), 0o755)
        os.environ["PATH"] = fake + ":/usr/bin:/bin"

    def deps(self, sha):
        cb.LOCK["deps"] = {"name": "fixture", "packages": [
            {"name": "libfixture1", "version": "1:2.0-1ubuntu1", "sha256": sha}]}
        cb.step_deps(argparse.Namespace())
        return os.path.join(cb.PRIVATE, "deps", "debs", "libfixture1_1%3a2.0-1ubuntu1_arm64.deb")

    def leftovers(self):
        return sorted(os.listdir(os.path.join(cb.PRIVATE, "deps")))

    def test_a_package_apt_no_longer_has_comes_from_launchpad_at_its_pin(self):
        deb = self.deps(hashlib.sha256(DEB).hexdigest())
        with open(self.apt_calls) as f:  # apt first, once per package, for the exact pinned version
            self.assertEqual(f.read().splitlines(), ["download -q libfixture1=1:2.0-1ubuntu1"])
        with open(deb, "rb") as f:
            self.assertEqual(f.read(), DEB)
        with open(self.extracted) as f:
            self.assertEqual(f.read().split()[1], deb)
        self.assertTrue(os.path.exists(os.path.join(cb.deps_root(), ".lab-receipt.json")))

    def test_a_launchpad_file_off_its_pin_is_refused_and_removed(self):
        with self.assertRaisesRegex(SystemExit, "package hash mismatch from Launchpad: "
                                                "libfixture1_2.0-1ubuntu1_arm64.deb"):
            self.deps("0" * 64)
        debs = os.path.join(cb.PRIVATE, "deps", "debs")
        self.assertEqual(os.listdir(debs), [])
        self.assertFalse(os.path.exists(self.extracted))
        self.assertEqual(self.leftovers(), ["debs"])  # no staging folder left behind

    def test_a_name_launchpad_does_not_have_is_refused(self):
        os.unlink(os.path.join(self.lp, "libfixture1_2.0-1ubuntu1_arm64.deb"))
        with self.assertRaisesRegex(SystemExit, "package libfixture1_2.0-1ubuntu1_arm64.deb: apt does not serve it and "
                                                "Launchpad gave no file"):
            self.deps(hashlib.sha256(DEB).hexdigest())
        self.assertEqual(os.listdir(os.path.join(cb.PRIVATE, "deps", "debs")), [])
        self.assertEqual(self.leftovers(), ["debs"])

    def test_a_host_without_apt_get_goes_to_launchpad(self):
        os.unlink(os.path.join(self.fake, "apt-get"))
        os.environ["PATH"] = self.fake  # dpkg-deb only
        self.deps(hashlib.sha256(DEB).hexdigest())
        self.assertFalse(os.path.exists(self.apt_calls))
        self.assertTrue(os.path.exists(os.path.join(cb.deps_root(), ".lab-receipt.json")))


class HostTools(Env):
    def test_configure_names_the_missing_tools_before_cmake(self):
        bindir = os.path.join(cb.toolchain_dir(), "usr", "bin")
        os.makedirs(bindir)
        calls = os.path.join(self.tmp, "calls")
        for tool in ("cmake", "ninja"):
            with open(os.path.join(bindir, tool), "w") as f:
                f.write('#!/bin/sh\necho "$0" >> "%s"\n' % calls)
            os.chmod(os.path.join(bindir, tool), 0o755)
        cb.build_env = lambda: dict(os.environ, PATH=bindir)
        with self.assertRaisesRegex(SystemExit, r"host tools missing: bison flex \(Ubuntu: apt install bison flex\)"):
            cb.step_configure(argparse.Namespace(label="cfg", source_label=None, with_deps=False))
        self.assertFalse(os.path.exists(calls))
        self.assertFalse(os.path.exists(os.path.join(cb.PRIVATE, "build", "cfg")))



class HostGitConfigTest(unittest.TestCase):
    def test_a_hosts_global_lfs_filter_never_reaches_the_checkout(self):
        """12-15 lab 3: a global git-lfs filter (filter.lfs.required) smudged swift's *.dylib pointers on checkout, and
        core_public.py's clean check (run without that config) then saw changes. Every host checks out the blobs."""
        with tempfile.TemporaryDirectory() as tmp:
            src, dst = os.path.join(tmp, "src"), os.path.join(tmp, "dst")
            env = dict(os.environ, **GIT_ENV)
            subprocess.run(["git", "init", "-q", "-b", "main", src], check=True, env=env)
            with open(os.path.join(src, ".gitattributes"), "w") as f:
                f.write("*.dylib filter=lfs diff=lfs merge=lfs -text\n")
            with open(os.path.join(src, "a.dylib"), "w") as f:
                f.write("version https://git-lfs.github.com/spec/v1 pointer\n")
            subprocess.run(["git", "add", "-A"], cwd=src, check=True, env=env)
            subprocess.run(["git", "commit", "-q", "-m", "c"], cwd=src, check=True, env=env)
            sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=src, check=True, env=env, stdout=subprocess.PIPE,
                                 text=True).stdout.strip()
            host = os.path.join(tmp, "host.gitconfig")
            with open(host, "w") as f:
                f.write('[filter "lfs"]\n\tsmudge = sed s/pointer/SMUDGED/\n\trequired = true\n')
            with unittest.mock.patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": host}):
                cb.git("clone", "-q", "--no-local", "--no-checkout", src, dst)
                cb.git("-c", "advice.detachedHead=false", "checkout", "-q", "--detach", sha, cwd=dst)
                self.assertNotIn("GIT_CONFIG_GLOBAL", {k for k, v in cb.git_env().items() if v == host})
            with open(os.path.join(dst, "a.dylib")) as f:
                self.assertEqual(f.read(), "version https://git-lfs.github.com/spec/v1 pointer\n")

if __name__ == "__main__":
    unittest.main()
