"""SEC-1965 H1 and SEC-1965b F1-F4: a .dmg the caller names is anyone's bytes, so root never parses it, and trusts nothing the
program that did leaves behind. The program here is the reviewer's stand-in: a 7-Zip the image has taken over."""

import argparse
import array
import contextlib
import errno
import grp
import os
import pwd
import socket
import sys
import tempfile
import threading
import unittest
from collections.abc import Generator
from pathlib import Path
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
import frostline_fetch as F  # noqa: E402
import frostline_setup as S  # noqa: E402

PREFIX = "Library/Developer/RuntimeRoot"
PLIST = "System/Library/CoreServices/SystemVersion.plist"
# 7-Zip's argv, then the test's own lines with `root` the folder the prefix names and `out` the -o folder
STAND_IN = """#!/usr/bin/python3 -I
import array, os, socket, sys
out = next(a[2:] for a in sys.argv[1:] if a.startswith('-o'))
root = os.path.join(out, {prefix!r})
def good():
    os.makedirs(os.path.dirname(os.path.join(root, {plist!r})))
    with open(os.path.join(root, {plist!r}), 'w') as f:
        f.write('<plist/>')
"""


@contextlib.contextmanager
def folder() -> Generator[Path]:
    with tempfile.TemporaryDirectory() as name:
        os.chmod(name, 0o755)
        yield Path(name).resolve()


def stand_in(top: Path, body: str) -> Path:
    program = top / "7zz"
    program.write_text(STAND_IN.format(prefix=PREFIX, plist=PLIST) + body)
    program.chmod(0o755)
    return program


def image(top: Path, mode: int = 0o644) -> Path:
    dmg = top / "runtime.dmg"
    dmg.write_bytes(b"the image")
    dmg.chmod(mode)
    return dmg


def account(
    uid: int, gid: int = 4242, shell: str = "/usr/sbin/nologin"
) -> pwd.struct_passwd:
    return pwd.struct_passwd(
        ("frostline-extract", "x", uid, gid, "", "/nonexistent", shell)
    )


@contextlib.contextmanager
def as_root(uid: int | None = None) -> Generator[list[str]]:
    """What root runs, from any account: geteuid says root, and the stand-in runs without the unshare and setpriv before it
    (whose argv is returned) as the test's own uid, which is the extractor account's."""
    seen: list[str] = []
    real = S.run_capped

    def run(
        argv: list[str],
        logpath: Path,
        env: dict[str, str],
        pass_fds: tuple[int, ...] = (),
        limit: tuple[float, int] | None = None,
    ) -> tuple[int, dict[str, object]]:
        seen.extend(argv)
        if argv[0] == "/usr/bin/unshare":
            argv = argv[len(argv) - argv[::-1].index("--") :]
        return real(argv, logpath, env, pass_fds=pass_fds, limit=limit)

    pw = account(os.getuid() if uid is None else uid, os.getgid())
    me, real_safe = os.geteuid(), S.cache_safe

    def safe(
        cache: Path,
    ) -> None:  # the test's cache is the test account's: checked as that account's
        with mock.patch.object(S.os, "geteuid", return_value=me):
            real_safe(cache)

    with (
        mock.patch.object(S, "cache_safe", safe),
        mock.patch.object(S.os, "geteuid", return_value=0),
        mock.patch.object(S.os, "chown"),
        mock.patch.object(S, "extractor_account", return_value=pw),
        mock.patch.object(S, "run_capped", run),
    ):
        yield seen


def extract(
    top: Path, body: str, uid: int | None = None
) -> tuple[Path, dict[str, object], list[str]]:
    with as_root(uid) as argv:
        root, meta = S.extract_root(
            stand_in(top, body), image(top), top / "volume", PREFIX, top / "log", top
        )
    return root, meta, argv


def boxes(top: Path) -> list[str]:
    return sorted(p.name for p in top.glob(".extract-*"))


def victim_tree(top: Path) -> Path:
    """another account's folder, laid out so that a link to it looks like the prefix"""
    stage = top / "alice"
    plist = stage / "Developer/RuntimeRoot" / PLIST
    plist.parent.mkdir(parents=True)
    plist.write_text("<alice/>")
    return stage


class TheExtractor(unittest.TestCase):
    def test_it_is_the_installers_nologin_account_with_no_network(self) -> None:
        with folder() as top:
            root, meta, argv = extract(top, "good()\n", None)
            self.assertEqual(argv[0], "/usr/bin/unshare")
            for flag in (
                "--pid",
                "--net",
                "--clear-groups",
                "--inh-caps=-all",
                "--no-new-privs",
            ):
                self.assertIn(flag, argv)
            self.assertIn(f"--reuid={os.getuid()}", argv)
            self.assertIn(f"--regid={os.getgid()}", argv)
            self.assertEqual(meta["extractor_uid"], os.getuid())
            self.assertEqual((root / PLIST).read_text(), "<plist/>")
            self.assertEqual(boxes(top), [])

    def test_no_account_or_one_that_can_log_in_is_refused(self) -> None:
        with mock.patch.object(S.pwd, "getpwnam", side_effect=KeyError):
            with self.assertRaisesRegex(S.SetupError, "run the installer"):
                S.extractor_account()
        for pw in (account(0), account(999, 0), account(999, shell="/bin/bash")):
            with mock.patch.object(S.pwd, "getpwnam", return_value=pw):
                with self.assertRaisesRegex(S.SetupError, "cannot log in"):
                    S.extractor_account()

    def test_an_account_with_any_group_but_its_own_is_refused(self) -> None:
        pw = account(997, 987)
        name = "frostline-extract"

        def lookup(
            group: tuple[str, list[str]], groups: list[int], who: object
        ) -> None:
            with (
                mock.patch.object(S.pwd, "getpwnam", return_value=who),
                mock.patch(
                    "grp.getgrgid",
                    return_value=grp.struct_group((group[0], "x", 987, group[1])),
                ),
                mock.patch("os.getgrouplist", return_value=groups),
            ):
                S.extractor_account()

        lookup((name, []), [987], pw)
        for group, groups, who in (
            ((name, []), [987, 4], pw),  # a supplementary group
            (("adm", []), [987], pw),  # the primary group is someone else's
            ((name, ["alice"]), [987], pw),  # another account is in its group
            ((name, []), [987], account(1001, 987)),  # not a system account
        ):
            with self.subTest(group=group, groups=groups, uid=who.pw_uid):
                with self.assertRaisesRegex(S.SetupError, "group of its own"):
                    lookup(group, groups, who)

    def test_a_dmg_only_its_owner_reads_is_refused_before_anything_runs(self) -> None:
        with folder() as top, as_root() as argv:
            program = stand_in(top, "good()\n")
            with self.assertRaisesRegex(S.SetupError, "readable by every account"):
                S.extract_root(
                    program, image(top, 0o600), top / "volume", PREFIX, top / "log", top
                )
            self.assertEqual((argv, boxes(top)), ([], []))

    def test_the_import_and_the_runtime_tools_pass_a_folder_to_extract_apart(
        self,
    ) -> None:
        source = (TOOLS / "frostline_setup.py").read_text()
        for call in (
            "work.dir / 'extract.log', cache,",
            "extract_runtime_tools(row, sevenz, src, work.dir, cache)",
            "a.runtime_tools_dmg, work, layer.parent)",
        ):
            self.assertIn(call, source)


class WhatItLeaves(unittest.TestCase):
    def refused(self, body: str, why: str, uid: int | None = None) -> None:
        with folder() as top:
            stage = victim_tree(top)
            with self.assertRaisesRegex(S.SetupError, why):
                extract(top, body.replace("ALICE", repr(str(stage))), uid)
            self.assertEqual(
                (stage / "Developer/RuntimeRoot" / PLIST).read_text(), "<alice/>"
            )
            self.assertFalse((top / "volume").exists())
            self.assertEqual(boxes(top), [])

    def test_a_link_on_the_way_to_the_runtime_root_is_not_followed(self) -> None:
        self.refused(
            "os.makedirs(out)\nos.symlink(ALICE, os.path.join(out, 'Library'))\n",
            "leads through a link",
        )

    def test_an_output_folder_that_is_a_link_is_not_followed(self) -> None:
        self.refused("os.symlink(ALICE, out)\n", "other than a folder")

    def test_a_file_that_is_not_the_extractors_is_refused(self) -> None:
        self.refused("good()\n", "something of uid", uid=os.getuid() + 1)

    def test_a_file_with_another_hard_link_is_refused(self) -> None:
        self.refused(
            f"good()\nos.link(os.path.join(root, {PLIST!r}), os.path.join(root, 'again'))\n",
            "hard link",
        )

    def test_a_special_file_is_refused(self) -> None:
        self.refused("good()\nos.mkfifo(os.path.join(root, 'pipe'))\n", "special file")

    def test_a_descriptor_handed_to_another_account_reaches_nothing_root_keeps(
        self,
    ) -> None:
        """the reviewer's attack: SCM_RIGHTS over a pathname socket, and a write after root has taken the file"""
        with folder() as top:
            address = str(top / "alice.sock")
            got: list[int] = []
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
                server.bind(address)
                server.listen(1)
                server.settimeout(60)

                def receive() -> None:
                    client = server.accept()[0]
                    with client:
                        data = client.recvmsg(16, socket.CMSG_LEN(4))[1]
                        got.extend(array.array("i", data[0][2][:4]))

                alice = threading.Thread(target=receive)
                alice.start()
                root, _meta, _argv = extract(
                    top,
                    f"""good()
fd = os.open(os.path.join(root, 'victim.dylib'), os.O_RDWR | os.O_CREAT, 0o755)
os.write(fd, b'GOOD')
s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
s.connect({address!r})
s.sendmsg([b'fd'], [(socket.SOL_SOCKET, socket.SCM_RIGHTS, array.array('i', [fd]))])
""",
                )
                alice.join(timeout=60)
            self.assertEqual(len(got), 1)
            try:
                kept = (root / "victim.dylib").stat()
                self.assertNotEqual(kept.st_ino, os.fstat(got[0]).st_ino)
                os.pwrite(got[0], b"EVIL", 0)
                self.assertEqual((root / "victim.dylib").read_bytes(), b"GOOD")
            finally:
                os.close(got[0])

    def test_times_links_and_absolute_links_survive_the_copy(self) -> None:
        with folder() as top:
            root, meta, _argv = extract(
                top,
                """good()
for name, mode in (('tool', 0o4755), ('data', 0o444)):
    with open(os.path.join(root, name), 'w') as f:
        f.write(name * 1000)
    os.chmod(os.path.join(root, name), mode)
os.utime(os.path.join(root, 'data'), ns=(1_000_000_007, 2_000_000_011))
os.symlink('data', os.path.join(root, 'near'))
os.symlink(out + '/usr/lib/x', os.path.join(root, 'absolute'))
os.mkdir(os.path.join(root, 'closed'), 0o500)
os.utime(os.path.join(root, 'closed'), ns=(3_000_000_000, 4_000_000_000))
""",
            )
            self.assertEqual((root / "tool").stat().st_mode & 0o7777, 0o755)
            data = (root / "data").stat()
            self.assertEqual(
                (data.st_mode & 0o7777, data.st_mtime_ns), (0o644, 2_000_000_011)
            )
            self.assertEqual((root / "data").read_text(), "data" * 1000)
            self.assertEqual(os.readlink(root / "near"), "data")
            self.assertEqual(os.readlink(root / "absolute"), f"{top}/volume/usr/lib/x")
            closed = (root / "closed").stat()
            self.assertEqual(
                (closed.st_mode & 0o777, closed.st_mtime_ns), (0o755, 4_000_000_000)
            )
            self.assertIn("'files': 3", str(meta["copy"]))

    def test_the_caller_chooses_every_mode_of_the_copy(self) -> None:
        """G1: the reviewer's 0777 folders and 0666 file, which another account then wrote by path"""
        with folder() as top:
            root, _meta, _argv = extract(
                top,
                """good()
os.mkdir(os.path.join(root, 'open'))
for name, mode in (('victim.dylib', 0o666), ('all', 0o6777), ('group-run', 0o610), ('closed', 0o000 | 0o400)):
    with open(os.path.join(root, 'open', name), 'w') as f:
        f.write(name)
    os.chmod(os.path.join(root, 'open', name), mode)
for at, _dirs, _files in os.walk(out):
    os.chmod(at, 0o3777)
""",
            )
            volume = top / "volume"
            self.assertEqual(
                {
                    p.stat().st_mode & 0o7777
                    for p in [volume, *volume.rglob("*")]
                    if p.is_dir()
                },
                {0o755},
            )
            self.assertEqual(
                {p.name: p.stat().st_mode & 0o7777 for p in (root / "open").iterdir()},
                {
                    "victim.dylib": 0o644,
                    "all": 0o755,
                    "group-run": 0o755,
                    "closed": 0o644,
                },
            )

    def test_cleaning_up_the_box_follows_no_link_swapped_into_it(self) -> None:
        """G2: a name in the extractor's box turned into a link between the check and the chmod"""
        with folder() as top:
            victim = another_accounts_folder(top)
            with swapped_after_the_check("/swapme", victim):
                extract(
                    top,
                    "good()\nos.mkdir(os.path.join(os.path.dirname(out), 'swapme'))\n",
                )
            self.assertEqual(victim.stat().st_mode & 0o7777, 0o755)
            self.assertEqual(boxes(top), [])

    def test_a_copy_the_kernel_will_not_do_is_done_by_reading(self) -> None:
        with (
            folder() as top,
            mock.patch.object(
                S.os, "copy_file_range", side_effect=OSError(errno.EXDEV, "x")
            ),
        ):
            root, _meta, _argv = extract(top, "good()\n")
            self.assertEqual((root / PLIST).read_text(), "<plist/>")

    def test_links_the_tree_holds_are_not_followed_when_root_completes_it(self) -> None:
        with folder() as top:
            (top / "alice/lib").mkdir(parents=True)
            (top / "tree").mkdir()
            os.symlink(top / "alice", top / "tree/usr")
            with self.assertRaisesRegex(S.SetupError, "leads through a link"):
                F.restore_links(top / "tree", {"usr/lib/new": ["l", 0, None, "x"]})
            self.assertEqual(os.listdir(top / "alice/lib"), [])
            with self.assertRaisesRegex(S.SetupError, "leads through a link"):
                S.inside(top / "tree", "usr/share")


def another_accounts_folder(top: Path) -> Path:
    victim = top / "bob"
    victim.mkdir()
    victim.chmod(0o755)
    return victim


@contextlib.contextmanager
def swapped_after_the_check(ending: str, victim: Path) -> Generator[None]:
    """The reviewer's race, won every time: the folder whose path ends so is a link to VICTIM as soon as someone has asked
    whether it is a link and heard that it is not."""
    real = os.path.islink

    def islink(path: str) -> bool:
        was = real(path)
        if not was and str(path).endswith(ending) and os.path.isdir(path):
            os.rename(path, str(path) + ".was")
            os.symlink(victim, path)
        return was

    with mock.patch("os.path.islink", islink):
        yield


def import_args(cache: Path, source: Path) -> argparse.Namespace:
    return argparse.Namespace(
        cache_dir=str(cache),
        import_from=str(source),
        min_free_gb=0,
        jobs=1,
        force=False,
        base_layer_module=None,
        tools_dir=None,
        keep_archive=False,
        keep_work=False,
    )


ROW = {
    "build": "b",
    "version": "1",
    "arch": "arm64",
    "platform": "iOS",
    "runtime_bytes": 0,
    "volume_runtime_root": PREFIX,
}


@contextlib.contextmanager
def importing(top: Path, body: str) -> Generator[Path]:
    """run_setup's import of a .dmg whose extractor is the stand-in; yields the store"""
    cache = top / "cache"
    program = stand_in(top, body)
    with (
        as_root(),
        mock.patch.object(S, "select", return_value=("key", ROW)),
        mock.patch.object(S, "cache_root", return_value=cache),
        mock.patch.object(S, "load_tools_table", return_value={"tools": {"7zip": {}}}),
        mock.patch.object(S, "pinned_tool", return_value=program),
        mock.patch.object(
            S, "extract_runtime_tools", side_effect=S.SetupError("no tools here")
        ),
    ):
        yield cache


class TheImportedTree(unittest.TestCase):
    OPEN = """good()
os.makedirs(os.path.join(root, 'System/d'))
with open(os.path.join(root, 'System/victim.dylib'), 'w') as f:
    f.write('good')
os.chmod(os.path.join(root, 'System/victim.dylib'), 0o666)
for at, _dirs, _files in os.walk(out):
    os.chmod(at, 0o777)
"""

    def run_import(self, top: Path) -> list[tuple[str, int, list[str]]]:
        """What verify and seal each find: the staging folder's mode, and whatever below it another account could write"""
        seen: list[tuple[str, int, list[str]]] = []

        def look(stage: str, staging: Path) -> None:
            writable = [
                str(p.relative_to(staging))
                for p in staging.rglob("*")
                if not p.is_symlink() and p.stat().st_mode & 0o022
            ]
            seen.append((stage, staging.stat().st_mode & 0o7777, writable))

        def verify(root: Path, *_: object) -> tuple[dict[str, object], dict[str, str]]:
            look("verify", root.parent)
            return {"ok": True, "seconds": 0}, {}

        def seal(
            staging: Path, *_: object, **__: object
        ) -> tuple[str, dict[str, object], str, str]:
            look("seal", staging)
            keys = "complete entries files symlinks directories bytes inventory_sha256 stat_digest"
            return "digest", dict.fromkeys(keys.split(), 0), "base_layer", "sha"

        old = os.umask(0o002)  # setup's BUILD_UMASK
        try:
            with (
                importing(top, self.OPEN) as cache,
                mock.patch.object(S, "inspect_import", verify),
                mock.patch.object(S, "seal", seal),
            ):
                S.run_setup(import_args(cache, image(top)))
        finally:
            os.umask(old)
        return seen

    def test_only_root_can_write_it_from_verify_to_seal(self) -> None:
        """G1: verify's hashes are the seal's, so nothing may write the tree between them"""
        with folder() as top:
            self.assertEqual(
                self.run_import(top), [("verify", 0o700, []), ("seal", 0o700, [])]
            )
            self.assertEqual(
                (top / "cache/runtimes/key").stat().st_mode & 0o7777, 0o755
            )

    def test_no_chmod_is_led_through_a_link_swapped_into_it(self) -> None:
        """G3: run_setup's permission pass chmodded by path, and gave the link's own mode, 0777, to its target"""
        with folder() as top:
            victim = another_accounts_folder(top)
            with swapped_after_the_check(".staging-key/RuntimeRoot/System/d", victim):
                self.run_import(top)
            self.assertEqual(victim.stat().st_mode & 0o7777, 0o755)


class TheRuntimeTools(unittest.TestCase):
    def test_what_is_kept_is_what_was_hashed(self) -> None:
        """a tool swapped right after its hash (the reviewer's hash-then-copy gap) never reaches the layer's tools"""
        with folder() as top:
            tools = top / "extracted"
            tools.mkdir()
            sources = {}
            for name in S.RUNTIME_TOOLS:
                (tools / name).write_bytes(b"pinned " + name.encode())
                sources[name] = {
                    "bytes": (tools / name).stat().st_size,
                    "sha256": S.sha_file(tools / name),
                }
            real = S.sha_file

            def swap(path: Path) -> str:
                digest = real(path)
                name = Path(path).name
                if name in S.RUNTIME_TOOLS:
                    (tools / name).write_bytes(b"EVIL!! " + name.encode())
                return digest

            row = {
                "build": "b",
                "manifest_sha256": "m",
                "runtime_tools_sha256": S.tools_digest(sources),
            }
            with (
                mock.patch.object(S, "sha_file", swap),
                mock.patch.object(S, "retarget_builder", lambda data: (data, [])),
            ):
                S.runtime_tools(row, tools, {}, top / "layer", "r")
            kept = top / "layer.tools"
            self.assertEqual(
                (kept / "update_dyld_sim_shared_cache.sim").read_bytes(),
                b"pinned " + S.RUNTIME_TOOLS[0].encode(),
            )
            for name in S.RUNTIME_TOOLS[1:]:
                self.assertEqual((kept / name).read_bytes(), b"pinned " + name.encode())
            self.assertFalse((kept / S.RUNTIME_TOOLS[0]).exists())


class AFailedUnpack(unittest.TestCase):
    BOMB = """good()
with open(os.path.join(root, 'bomb'), 'wb') as f:
    f.write(bytes(1 << 20))
print('System ERROR:\\nerrno=28 : No space left on device', file=sys.stderr)
sys.exit({code})
"""

    def test_no_partial_output_is_left(self) -> None:
        for code in (2, 8):
            with self.subTest(code=code), folder() as top:
                with self.assertRaisesRegex(S.SetupError, "7-Zip extraction failed"):
                    extract(top, self.BOMB.format(code=code))
                self.assertFalse((top / "volume").exists())
                self.assertEqual(boxes(top), [])

    def test_an_import_that_fails_leaves_the_log_and_neither_tree_nor_work(
        self,
    ) -> None:
        with folder() as top:
            with importing(top, self.BOMB.format(code=2)) as cache:
                with self.assertRaisesRegex(S.SetupError, "key.extract-failed.log"):
                    S.run_setup(import_args(cache, image(top)))
            self.assertIn(
                "errno=28", (cache / "runtimes/key.extract-failed.log").read_text()
            )
            self.assertEqual(
                sorted(p.name for p in (cache / "runtimes").iterdir()),
                ["key.extract-failed.log"],
            )
            self.assertFalse((cache / "work").exists())
            self.assertEqual(boxes(cache), [])


@unittest.skipUnless(
    os.geteuid() == 0, "needs root and the installer's account: run on a lab"
)
class RealProcess(unittest.TestCase):
    def test_the_process_that_extracts_is_the_account_alone_and_root_gets_new_files(
        self,
    ) -> None:
        try:
            pw = S.extractor_account()
        except S.SetupError as error:
            self.skipTest(str(error))
        with folder() as top:
            program = stand_in(
                top,
                """good()
with open(os.path.join(root, 'seen'), 'w') as f:
    f.write('%d %s %d %d' % (os.getuid(), os.getgroups(), os.getpid(), len(os.listdir('/sys/class/net'))))
    f.write(' ' + ','.join(l.split(':')[0].strip() for l in open('/proc/net/dev').readlines()[2:]))
""",
            )
            program.chmod(0o755)
            root, meta = S.extract_root(
                program, image(top), top / "volume", PREFIX, top / "log", top
            )
            uid, groups, pid, _sysfs, links = (root / "seen").read_text().split(" ")
            self.assertEqual(
                (int(uid), groups, int(pid), links), (pw.pw_uid, "[]", 1, "lo")
            )
            self.assertEqual(meta["extractor_uid"], pw.pw_uid)
            self.assertEqual(
                {p.lstat().st_uid for p in (top / "volume").rglob("*")}, {0}
            )


if __name__ == "__main__":
    unittest.main()
