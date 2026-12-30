"""A machine whose disk takes no idmapped mount (an unprivileged container on ZFS) keeps the shared store on the disk for one account
(frostline_store_mode.py). Two kinds of tests: what is decided and said runs as anybody; `RealMounts` makes the store, its views and a
published layer for real and tries as the account to write there. It needs root over a range of ids: InANamespace gives it a user
namespace of its own. By hand:

    unshare --user --map-root-user --map-auto --mount python3 -m unittest canon/stack/tools/tests/test_store_one_owner.py"""

import contextlib
import ctypes
import io
import json
import mmap
import os
import re
import secrets
import signal
import stat
import subprocess
import sys
import tempfile
import traceback
import types
import unittest
from collections.abc import Callable, Generator
from pathlib import Path
from typing import Any
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
sys.path.insert(0, str(TOOLS))
import frostline_arbiter as ARB  # noqa: E402
import frostline_nsd as N  # noqa: E402
import frostline_setup as SETUP  # noqa: E402
import frostline_store as S  # noqa: E402
import frostline_store_mode as M  # noqa: E402
import frostline_update  # noqa: E402

INSTALL = (TOOLS.parent / "kit/install.sh").read_text()
ME = os.getuid()
ACCOUNT, STRANGER = (
    1000,
    1001,
)  # ids of the namespace the rooted tests run in; no such account has to exist


@contextlib.contextmanager
def machine(owner: int | None = None) -> Generator[Path]:
    """A machine of its own below a new folder: its /etc/frostline and its /var/lib."""
    with tempfile.TemporaryDirectory(dir=os.environ.get("FROSTLINE_TEST_DISK")) as d:
        top = Path(os.path.realpath(d))
        top.chmod(0o755)
        (top / "lib").mkdir(mode=0o755)
        with (
            mock.patch.object(M, "RECORD", top / "etc/store-owner"),
            mock.patch.object(M, "ROOT_UID", ME),
            mock.patch.object(S, "POINTER", top / "etc/store"),
            mock.patch.object(S, "DEFAULT_STORE", str(top / "lib/frostline-store")),
        ):
            if owner is not None:
                M.write(M.Owner(owner, owner))
            yield top


def call(
    function: Callable[[Any], int], **args: object
) -> tuple[int, dict[str, Any], str]:
    """(exit code, its JSON answer, what it said) of one of the store's commands"""
    said, out, code = io.StringIO(), io.StringIO(), 0
    wanted: dict[str, object] = dict(store=None, account=None, state=None, uid=None)
    with contextlib.redirect_stderr(said), contextlib.redirect_stdout(out):
        try:
            code = function(types.SimpleNamespace(**(wanted | args)))
        except SystemExit as end:
            code = int(end.code or 0)
    text = out.getvalue().strip()
    return code, json.loads(text.splitlines()[-1]) if text else {}, said.getvalue()


class Record(unittest.TestCase):
    def test_no_record_is_a_shared_machine_and_its_view_is_where_it_was(self) -> None:
        with machine():
            self.assertIsNone(M.one_owner())
            self.assertEqual(M.view_path("/v/store", 7), "/v/store.d/7")
            self.assertEqual(M.view_path("/v/store", 7, own=True), "/v/store.d/7.own")

    def test_a_one_owner_view_lies_beside_the_closed_folder(self) -> None:
        with machine(owner=7):
            self.assertEqual(M.one_owner(), M.Owner(7, 7))
            self.assertEqual(M.view_path("/v/fs/store", 7), "/v/fs.d/7")

    def test_a_record_that_proves_nothing_is_never_taken_for_a_shared_machine(
        self,
    ) -> None:
        with machine(owner=7):
            for text in ("", "[]", "{}", '{"uid": 0, "gid": 0}', '{"uid": "7"}'):
                M.RECORD.write_text(text)
                with self.assertRaises(M.BadRecord, msg=text):
                    M.one_owner()
            M.write(M.Owner(7, 7))
            M.RECORD.chmod(0o666)
            with self.assertRaises(M.BadRecord):
                M.one_owner()
            M.RECORD.unlink()
            M.RECORD.symlink_to("/dev/null")
            with self.assertRaises(M.BadRecord):
                M.one_owner()


class Service(unittest.TestCase):
    """frostline_nsd.store_view: what the service mounts for an account"""

    ROWS = (
        "30 1 0:5 /root / rw,relatime,idmapped - zfs pool rw\n"
        "41 30 0:5 /root/v/fs/store /v/fs.d/7 ro,relatime,idmapped - zfs pool rw\n"
        "42 30 0:5 /root/v/fs/store.a/7 /v/fs.d/7.own ro,relatime - zfs pool rw\n"
    )

    def view(
        self, uid: int = 7, rows: str = ROWS, shut: bool = True, own: bool = False
    ) -> str:
        with (
            mock.patch.object(N, "check_root_path", lambda p, *a: p),
            mock.patch.object(M, "is_closed", return_value=shut),
        ):
            return N.store_view("/v/fs/store", uid, N.mountinfo_rows(rows), own=own)

    def test_a_plain_read_only_bind_is_the_owners_view(self) -> None:
        with machine(owner=7):
            self.assertEqual(self.view(), "/v/fs.d/7")
            self.assertEqual(self.view(own=True), "/v/fs.d/7.own")

    def test_a_shared_machine_still_asks_for_an_idmapped_one(self) -> None:
        rows = "30 1 8:1 / / rw - ext4 d rw\n41 30 8:1 /v/fs/store /v/fs/store.d/7 ro - ext4 d rw\n"
        with machine(), self.assertRaisesRegex(N.Refused, "read-only idmapped mount"):
            self.view(rows=rows)

    def test_a_writable_bind_another_source_an_open_folder_and_another_account_are_refused(
        self,
    ) -> None:
        with machine(owner=7):
            for bad in (
                self.ROWS.replace("/v/fs.d/7 ro,", "/v/fs.d/7 rw,"),
                self.ROWS.replace("/root/v/fs/store /v", "/root/v/fs/other /v"),
            ):
                with self.assertRaisesRegex(N.Refused, "not a read-only mount"):
                    self.view(rows=bad)
            with self.assertRaisesRegex(N.Refused, "mode 0700"):
                self.view(shut=False)
            with self.assertRaisesRegex(N.Refused, "one account"):
                self.view(uid=8)

    def test_a_bad_record_starts_nothing(self) -> None:
        with machine(owner=7):
            M.RECORD.write_text("?")
            with self.assertRaises(N.Refused):
                self.view()


class Prepare(unittest.TestCase):
    """which of the two a machine becomes"""

    def prepare(
        self, refused: str | None = "the disk (zfs) is idmapped", **args: object
    ) -> tuple[int, dict[str, Any], str]:
        made: list[Any] = []
        self.made = made
        wanted: dict[str, object] = dict(one_account=False, others="", team=False)
        with (
            mock.patch.object(S, "require_root"),
            mock.patch.object(S, "resolve_uid", return_value=(7, 7)),
            mock.patch.object(S, "try_idmap", return_value=refused),
            mock.patch.object(S, "is_view", return_value=False),
            mock.patch.object(S, "make_one_owner", lambda *a: made.append(a)),
        ):
            return call(S.prepare, **(wanted | args))

    def test_where_the_mount_works_the_store_is_shared(self) -> None:
        with machine():
            code, answer, _ = self.prepare(refused=None)
            self.assertEqual((code, answer["mode"], self.made), (0, "shared", []))

    def test_a_new_machine_that_refuses_it_goes_on_for_its_one_account(self) -> None:
        with machine() as top:
            code, answer, _ = self.prepare()
            self.assertEqual((code, answer["mode"]), (0, "one-owner"))
            self.assertIn("idmapped", answer["why"])
            self.assertEqual(self.made, [(top / "lib/frostline-store", M.Owner(7, 7))])

    def test_an_install_that_is_there_is_not_changed_without_the_word(self) -> None:
        with machine() as top:
            S.write_pointer(top / "lib/frostline-store")
            code, _, said = self.prepare()
            self.assertEqual((code, self.made), (2, []))
            self.assertIn("--one-account", said)
            self.assertNotRegex(said, r"5\.12|2\.39")
            self.assertEqual(self.prepare(one_account=True)[0], 0)
            self.assertEqual(len(self.made), 1)

    def test_nobody_loses_a_place_on_it(self) -> None:
        with machine():
            for others, team in (("ben", False), ("", True)):
                for word in (False, True):
                    code, _, said = self.prepare(
                        one_account=word, others=others, team=team
                    )
                    self.assertEqual((code, self.made), (2, []), said)

    def test_it_stays_what_it_is_and_whose_it_is(self) -> None:
        with machine(owner=7) as top:
            S.write_pointer(top / "lib/frostline-store/store")
            code, answer, _ = self.prepare(refused=None)
            self.assertEqual((code, answer["mode"], self.made), (0, "one-owner", []))
        with machine(owner=8):
            code, _, said = self.prepare()
            self.assertEqual(code, 2)
            self.assertIn("for one account", said)

    def test_a_pointer_that_was_not_written_any_more_is_written(self) -> None:
        with machine(owner=7) as top:
            S.write_pointer(top / "lib/frostline-store")
            self.assertEqual(self.prepare()[0], 0)
            self.assertEqual(S.store_dir(), top / "lib/frostline-store/store")

    def test_root_leaves_the_fingerprint_to_the_account_the_runtime_belongs_to(
        self,
    ) -> None:
        """before: `skipped: refused: not a directory of this user (or the shared store)`, in the middle of a good update"""
        with (
            mock.patch.dict(os.environ, {"FROSTLINE_HOME": "/no/kit"}),
            mock.patch.object(SETUP, "builder_uid", return_value=os.geteuid() + 1),
        ):
            self.assertIn(
                "the account it belongs to",
                SETUP.refresh_base_layer_custody()["skipped"],
            )
        with mock.patch.dict(os.environ, {"FROSTLINE_HOME": "/no/kit"}):
            self.assertNotIn(
                "the account it belongs to",
                str(SETUP.refresh_base_layer_custody()),
            )


class Cause(unittest.TestCase):
    """what is said of a refused mount"""

    def why(
        self,
        kernel: str = "6.14.0-1",
        util: str = "mount from util-linux 2.39.3 (libmount)",
        options: tuple[str, ...] = ("rw",),
        uids: str = "0 0 4294967295",
    ) -> str:
        with (
            tempfile.NamedTemporaryFile("w") as uid_map,
            mock.patch.object(S, "UID_MAP", Path(uid_map.name)),
            mock.patch.object(
                S.os, "uname", return_value=types.SimpleNamespace(release=kernel)
            ),
            mock.patch.object(
                S.subprocess, "run", return_value=types.SimpleNamespace(stdout=util)
            ),
            mock.patch.object(S, "disk_of", return_value=("zfs", list(options))),
        ):
            uid_map.write(uids)
            uid_map.flush()
            return S.why_no_idmap(Path("/v"), "mount said this")

    def test_the_kernel_and_util_linux_are_named_only_when_they_are_old(self) -> None:
        self.assertIn("5.12", self.why(kernel="5.4.0"))
        self.assertIn("2.39", self.why(util="mount from util-linux 2.37.2"))
        for now in (
            self.why(options=("rw", "idmapped")),
            self.why(uids="0 1000000 1000000000"),
            self.why(),
        ):
            self.assertNotRegex(now, r"5\.12|2\.39")

    def test_the_container_is_the_cause_where_it_is(self) -> None:
        self.assertIn("idmapped by the host", self.why(options=("rw", "idmapped")))
        self.assertIn("belongs to the host", self.why(uids="0 1000000 1000000000"))
        self.assertIn("mount said this", self.why())


class Team(unittest.TestCase):
    def test_neither_a_member_nor_a_team_is_made(self) -> None:
        with (
            machine(owner=ME or 7),
            mock.patch.object(ARB, "load_team", return_value=None),
            mock.patch.object(ARB, "locked", lambda _: contextlib.nullcontext()),
            mock.patch.object(ARB, "N", N),
        ):
            peer: Any = types.SimpleNamespace(uid=0)
            for ask in (
                lambda: ARB.op_team_add(None, peer, {"name": "ben"}, []),
                lambda: ARB.op_team_set(
                    None, peer, {"init": "ada", "box_slots": 4}, []
                ),
            ):
                with self.assertRaises(N.Refused) as refused:
                    ask()
                self.assertEqual(refused.exception.code, "one-account")
                self.assertIn("DEV-BOX.md", str(refused.exception))


class Installer(unittest.TestCase):
    """the installer's own lines, on made-up files"""

    def lines(
        self, *names: str, then: str, **variables: str
    ) -> subprocess.CompletedProcess[str]:
        parts = []
        for name in names:
            found = re.search(rf"^{name}\(\) ?\{{.*?^\}}\n", INSTALL, re.S | re.M)
            assert found, name
            parts.append(found.group(0))
        given = "".join(f"{k}='{v}'\n" for k, v in variables.items())
        return subprocess.run(
            ["bash", "-c", f"set -euo pipefail\n{given}{''.join(parts)}{then}"],
            capture_output=True,
            text=True,
        )

    def test_whose_store_it_is(self) -> None:
        with machine(owner=7) as top:
            ask = f'store_owner "{M.RECORD}"'
            self.assertEqual(self.lines("store_owner", then=ask).stdout, "7\n")
            M.RECORD.write_text('{"uid": 0}')
            self.assertEqual(self.lines("store_owner", then=ask).returncode, 1)
            gone = self.lines("store_owner", then=f'store_owner "{top}/none"')
            self.assertEqual((gone.returncode, gone.stdout), (0, ""))

    def test_a_check_by_the_account_finds_the_runtime_through_its_view(self) -> None:
        with machine() as top:
            S.write_pointer(top / "lib/fs/store")
            layer = top / "lib/fs.d/7/cache/runtimes/ios-26.5-23F77-arm64"
            layer.mkdir(parents=True)
            ask = f'runtime_here "{top}/state" "{S.POINTER}"'
            self.assertNotEqual(
                self.lines("runtime_here", then=ask, ACCOUNT_UID="7").returncode, 0
            )
            (layer / "receipt.json").write_text("{}")
            self.assertEqual(
                self.lines("runtime_here", then=ask, ACCOUNT_UID="7").returncode, 0
            )

    def test_the_step_comes_before_the_download_and_says_what_was_decided(self) -> None:
        self.assertLess(
            INSTALL.index("\n  prepare_store\n"),
            INSTALL.index('frostline_store.py" build'),
        )
        with machine() as top:
            tail = (
                f'doit() {{ shift; printf "%s " "$@" > {top}/ran; echo made; }}\n'
                f"store_owner() {{ [ ! -e {top}/ran ] || echo 7; }}\n"
                "others_here() { printf 'ben\\t8\\t/x\\n'; }\nprepare_store"
            )
            done = self.lines(
                "prepare_store",
                then=tail,
                ACCOUNT="ada",
                ACCOUNT_UID="7",
                PREFIX="/p",
                ONE_ACCOUNT="1",
                TEAM="0",
            )
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertIn("for ada alone", done.stdout)
            self.assertTrue(
                (top / "ran")
                .read_text()
                .endswith("prepare --account ada --others ben --one-account ")
            )

    def test_an_older_kit_that_cannot_use_the_store_is_not_gone_back_to(self) -> None:
        with machine() as top:
            tail = (
                "store_owner() { echo 7; }\n"
                'bad() { echo "$1: $2"; }\n'
                f"refuse_older_than_one_owner {top}/old; echo went on"
            )
            done = self.lines("refuse_older_than_one_owner", then=tail)
            self.assertEqual(done.returncode, 1)
            self.assertIn("one account", done.stdout)
            (top / "old/stack/tools").mkdir(parents=True)
            (top / "old/stack/tools/frostline_store_mode.py").touch()
            self.assertIn(
                "went on", self.lines("refuse_older_than_one_owner", then=tail).stdout
            )


def ids_here() -> bool:
    """root, over more ids than its own"""
    if os.geteuid() != 0:
        return False
    with open("/proc/self/uid_map") as rows:
        return any(
            int(r.split()[0]) <= 1000 < sum(map(int, r.split()[::2])) for r in rows
        )


NAMESPACE = ("unshare", "--user", "--map-root-user", "--map-auto", "--mount")


class InANamespace(unittest.TestCase):
    def test_the_real_mounts_as_root_of_a_user_namespace(self) -> None:
        try:
            able = subprocess.run([*NAMESPACE, "true"], capture_output=True, text=True)
        except OSError as error:
            self.skipTest(f"no user namespace over a range of ids: {error}")
        if able.returncode:
            self.skipTest(
                f"no user namespace over a range of ids: {able.stderr.strip()}"
            )
        with tempfile.TemporaryDirectory() as d:
            os.chmod(d, 0o755)
            # the account of the tests has to come through to it, and the folders above it may be shut: so it is seen at /mnt there
            done = subprocess.run(
                [
                    *NAMESPACE,
                    "/bin/sh",
                    "-c",
                    'mount --bind "$1" /mnt && shift && exec "$@"',
                    "_",
                    d,
                    sys.executable,
                    "-B",
                    "-m",
                    "unittest",
                    f"{Path(__file__).stem}.RealMounts",
                ],
                cwd=Path(__file__).parent,
                env=dict(os.environ, TMPDIR="/mnt", FROSTLINE_TEST_DISK="/mnt"),
                capture_output=True,
                text=True,
            )
        self.assertEqual(done.returncode, 0, done.stderr[-6000:])
        ran = re.search(r"^Ran (\d+) tests", done.stderr, re.M)
        assert ran
        here = unittest.TestLoader().getTestCaseNames(RealMounts)
        self.assertEqual((int(ran[1]), "skipped" in done.stderr), (len(here), False))


class RealMounts(unittest.TestCase):
    def setUp(self) -> None:
        # names of this run's own: publish asks /proc who has a key open, and another run of these tests is there too
        self.KEY, self.CACHE = secrets.token_hex(32), secrets.token_hex(32)
        self.top = self.enterContext(machine())
        self.shut = self.top / "lib/frostline-store"
        self.store = self.shut / "store"
        self.view = self.top / f"lib/frostline-store.d/{ACCOUNT}"
        self.own = self.top / f"lib/frostline-store.d/{ACCOUNT}.own"
        self.home = self.top / "home"
        self.home.mkdir()
        os.chown(self.home, ACCOUNT, ACCOUNT)
        for name, value in {
            "leases_off": lambda: None,
            "refresh_namespace": lambda uid: None,
            "namespace_mounts": lambda uid: [],
            "resolve_uid": lambda args: (args.uid, args.uid),
            "account_name": lambda uid: f"uid {uid}",
        }.items():
            self.enterContext(mock.patch.object(S, name, value))
        self.addCleanup(self.unmount)

    def unmount(self) -> None:
        for view in (self.own, self.view):
            S.unmount(view)

    def prepare(self, **args: object) -> tuple[int, dict[str, Any], str]:
        wanted: dict[str, object] = dict(
            uid=ACCOUNT, one_account=True, others="", team=False
        )
        return call(S.prepare, **(wanted | args))

    def built(self) -> None:
        """what root's build leaves, with the modes the runtime's checks are for"""
        S.ensure_store(self.store)
        layer = self.store / "cache/runtimes/ios"
        (layer / "sub").mkdir(parents=True)
        (layer / "receipt.json").write_text("{}")
        (layer / "receipt.json").chmod(0o600)
        (layer / "sub/tool").write_text("tool")
        (layer / "sub/tool").chmod(0o4755)
        (layer / "sub/link").symlink_to("/etc/passwd")
        (layer / "sub/folder").symlink_to("../sub")
        (self.store / "cache/work/ios").mkdir(parents=True)
        (self.store / "derived").mkdir()
        (self.store / "derived/f").write_text("derived")
        (self.store / "machine.json").write_text("{}")
        S.normalize(self.store)

    def attach(self) -> None:
        code, _, said = call(S.attach, uid=ACCOUNT, no_unit=True)
        self.assertEqual(code, 0, said)

    def as_account(self, action: Callable[[], Any], uid: int = ACCOUNT) -> None:
        """ACTION in a process of the account's; an assertion that fails there fails here"""
        read, write = os.pipe()
        pid = os.fork()
        if pid == 0:
            try:
                os.close(read)
                os.setgroups([])
                os.setresgid(uid, uid, uid)
                os.setresuid(uid, uid, uid)
                action()
            except BaseException:
                os.write(write, traceback.format_exc().encode()[-4000:])
            finally:
                os._exit(0)
        os.close(write)
        with os.fdopen(read, "rb") as said:
            text = said.read().decode()
        os.waitpid(pid, 0)
        self.assertEqual(text, "")

    def ready(self) -> None:
        self.assertEqual(self.prepare()[0], 0)
        self.built()
        self.attach()

    def test_a_runtime_handed_over_is_not_walked_again_and_what_is_new_is(self) -> None:
        self.assertEqual(self.prepare()[0], 0)
        self.built()
        runtimes = self.store / "cache/runtimes"
        (runtimes / "ios/RuntimeRoot/usr").mkdir(parents=True)
        (runtimes / "ios/RuntimeRoot/usr/f").write_text("iOS")
        with (
            mock.patch.object(S.os, "fchown", side_effect=KeyboardInterrupt),
            self.assertRaises(KeyboardInterrupt),
        ):
            S.hand_over_store(self.store)
        root = runtimes / "ios/RuntimeRoot"
        self.assertEqual(
            ((root / "usr/f").lstat().st_uid, root.lstat().st_uid), (ACCOUNT, 0)
        )
        S.hand_over_store(self.store)  # one that was cut off is finished by the next
        everything = [runtimes, *runtimes.rglob("*")]
        self.assertEqual({p.lstat().st_uid for p in everything}, {ACCOUNT})
        seen, look = [], os.listdir

        def listdir(fd: int) -> list[str]:
            seen.append(os.readlink(f"/proc/self/fd/{fd}"))
            return look(fd)

        (runtimes / "other/RuntimeRoot").mkdir(parents=True)
        (runtimes / "other/RuntimeRoot/f").write_text("another iOS")
        (runtimes / "ios/new").write_text("beside the runtime's files")
        with mock.patch.object(S.os, "listdir", listdir):
            S.hand_over_store(self.store)
        for new in ("other", "other/RuntimeRoot", "other/RuntimeRoot/f", "ios/new"):
            self.assertEqual((runtimes / new).lstat().st_uid, ACCOUNT, new)
        self.assertIn(str(runtimes / "other/RuntimeRoot"), seen)
        self.assertNotIn(str(runtimes / "ios/RuntimeRoot"), seen)

    def test_the_account_sees_its_own_files_and_cannot_change_one(self) -> None:
        self.ready()
        layer = self.view / "cache/runtimes/ios"

        def tries() -> None:
            held = os.lstat(layer / "receipt.json")
            assert (held.st_uid, stat.S_IMODE(held.st_mode)) == (ACCOUNT, 0o600)
            assert (layer / "receipt.json").read_text() == "{}"
            assert os.lstat(layer / "sub/link").st_uid == ACCOUNT
            assert os.lstat(layer / "sub/folder").st_uid == ACCOUNT
            assert stat.S_IMODE(os.lstat(layer / "sub/tool").st_mode) == 0o4755
            fd = os.open(layer / "receipt.json", os.O_RDONLY)
            folder = os.open(layer, os.O_RDONLY | os.O_DIRECTORY)
            path = os.open(layer / "receipt.json", os.O_PATH)
            home = str(self.home)
            for name, attempt in {
                "write": lambda: os.open(layer / "receipt.json", os.O_RDWR),
                "make": lambda: os.mkdir(layer / "x"),
                "remove": lambda: os.unlink(layer / "receipt.json"),
                "chmod": lambda: os.chmod(layer / "receipt.json", 0o666),
                "fchmod": lambda: os.fchmod(fd, 0o666),
                "utime": lambda: os.utime(layer / "receipt.json"),
                "xattr": lambda: os.setxattr(layer / "receipt.json", "user.x", b"1"),
                "reopened": lambda: os.open(f"/proc/self/fd/{fd}", os.O_RDWR),
                "reopened path": lambda: os.open(f"/proc/self/fd/{path}", os.O_RDWR),
                "from the folder": lambda: os.open(
                    "receipt.json", os.O_RDWR, dir_fd=folder
                ),
                "hard link": lambda: os.link(layer / "receipt.json", f"{home}/l"),
                "hard link of a descriptor": lambda: os.link(
                    f"/proc/self/fd/{fd}", f"{home}/l", follow_symlinks=True
                ),
                "rename": lambda: os.rename(layer / "receipt.json", f"{home}/r"),
                "the closed folder": lambda: os.listdir(self.shut),
                "through the closed folder": lambda: os.open(
                    self.store / "derived/f", os.O_RDWR
                ),
                "out of the view": lambda: os.open(
                    self.view / "../frostline-store/store/derived/f", os.O_RDONLY
                ),
                "opening the folder": lambda: os.chmod(self.shut, 0o755),
                "root's processes": lambda: os.listdir(
                    f"/proc/{os.getppid()}/root{self.store}"
                ),
            }.items():
                try:
                    attempt()
                except OSError:
                    continue
                raise AssertionError(f"{name}: the account could")

        self.as_account(tries)
        code, report, _ = call(S.check)
        problems = [p for p in report["problems"] if "lease" not in p]
        self.assertEqual((problems, code in (0, 1)), ([], True))

    def test_the_mount_is_never_writable_not_even_while_it_is_made(self) -> None:
        """each mount of the view the kernel is asked for is read-only before it is attached"""
        self.assertEqual(self.prepare()[0], 0)
        self.built()
        order: list[str] = []
        real = N._libc.syscall

        def syscall(number: ctypes.c_long, *args: object) -> int:
            named = {N.SYS_MOUNT_SETATTR: "read-only", N.SYS_MOVE_MOUNT: "attached"}
            order.append(named.get(number.value, "made"))
            return int(real(number, *args))

        with mock.patch.object(N, "_libc", types.SimpleNamespace(syscall=syscall)):
            self.attach()
        self.assertEqual(order, ["made", "read-only", "attached"] * 2)

    def test_a_second_build_changes_nothing_that_is_there_and_hands_over_what_is_new(
        self,
    ) -> None:
        self.ready()
        layer = self.store / "cache/runtimes/ios"
        old = [layer, layer / "receipt.json", layer / "sub/tool"]
        before = [os.lstat(p).st_ctime_ns for p in old]
        (self.store / "derived/g").write_text("new")
        (self.store / "derived/g").chmod(0o600)
        S.normalize(self.store)
        self.assertEqual([os.lstat(p).st_ctime_ns for p in old], before)
        self.assertEqual(os.lstat(self.store / "derived/g").st_uid, ACCOUNT)
        self.assertEqual(os.lstat(self.store / "cache/work/ios").st_uid, 0)

    def test_roots_setup_goes_on_in_a_store_it_has_handed_over(self) -> None:
        self.ready()
        cache = self.store / "cache"
        real = frostline_update.others_can_write

        def below_the_test(path: str, uid: int) -> str:
            why = real(path, uid)  # / and /tmp are nobody's in this namespace
            return why if why.startswith(str(self.top)) else ""

        self.enterContext(
            mock.patch.object(frostline_update, "others_can_write", below_the_test)
        )
        with mock.patch.dict(os.environ, {"FROSTLINE_STORE_OWNER": str(ACCOUNT)}):
            SETUP.cache_safe(cache)
            left = cache / "runtimes/.unverified-x"
            left.mkdir()
            os.chown(left, ACCOUNT, ACCOUNT)
            self.assertEqual(SETUP.sweep_unverified(cache / "runtimes"), 1)
            os.chown(cache / "runtimes/ios", STRANGER, STRANGER)
            with self.assertRaises(SETUP.SetupError):
                SETUP.cache_safe(cache)
        os.chown(cache / "runtimes/ios", ACCOUNT, ACCOUNT)
        with (
            mock.patch.dict(os.environ, {"FROSTLINE_STORE_OWNER": ""}),
            self.assertRaises(SETUP.SetupError),
        ):
            SETUP.cache_safe(cache)
        with mock.patch.object(S, "lock_dir", return_value=self.top):
            env = S.build_env(self.store, self.top)
        self.assertEqual(env["FROSTLINE_STORE_OWNER"], str(ACCOUNT))

    def layers(self) -> Path:
        state = self.home / "state"
        view = state / "protected/views" / self.KEY
        (view / "runtime-resources").mkdir(parents=True)
        (view / "runtime-resources/f").write_text("x")
        (view / "record.json").write_text('{"identity": "old"}')
        (view / "record.json").chmod(0o600)
        cache = state / "protected/dyld" / self.CACHE
        cache.mkdir(parents=True)
        (cache / "part").write_text("cache")
        for folder, _, files in os.walk(state):
            os.chown(folder, ACCOUNT, ACCOUNT)
            os.chmod(folder, 0o700)
            for name in files:
                os.chown(os.path.join(folder, name), ACCOUNT, ACCOUNT)
        return state

    def publish(self, state: Path) -> dict[str, Any]:
        def identity(view: Path) -> tuple[str, int]:
            held = os.lstat(view / "runtime-resources/f")
            return f"{held.st_ino} {held.st_ctime_ns} {held.st_uid}", 1

        with mock.patch.object(S, "tree_identity", identity):
            code, report, said = call(S.publish, state=str(state), dry_run=False)
        self.assertEqual(code, 0, (report, said))
        return report

    def test_a_published_layer_is_the_accounts_again_and_read_only(self) -> None:
        self.ready()
        state = self.layers()
        inode = os.lstat(state / f"protected/views/{self.KEY}/record.json").st_dev
        self.assertEqual(len(self.publish(state)["published"]), 2)
        view = self.own / "protected/views" / self.KEY
        held = os.lstat(view / "runtime-resources/f")
        self.assertEqual((held.st_uid, held.st_dev), (ACCOUNT, inode))
        # the record was made after the last change of owner: a launch compares the ctime
        recorded = json.loads((view / "record.json").read_text())["identity"]
        self.assertEqual(recorded, f"{held.st_ino} {held.st_ctime_ns} {ACCOUNT}")

        def tries() -> None:
            assert json.loads((view / "record.json").read_text())["entries"] == 1
            for path in (
                view / "record.json",
                self.own / f"protected/dyld/{self.CACHE}/part",
            ):
                try:
                    os.open(path, os.O_RDWR)
                except OSError:
                    continue
                raise AssertionError(f"{path}: the account could write")

        self.as_account(tries)

    def test_a_layer_that_a_process_has_open_stays_where_it_is(self) -> None:
        self.ready()
        state = self.layers()
        for held in ("runtime-resources", "record.json"):
            with subprocess.Popen(
                ["/usr/bin/sleep", "60"],
                stdin=os.open(state / "protected/views" / self.KEY / held, os.O_RDONLY),
            ) as holder:
                try:
                    report = self.publish(state)
                finally:
                    holder.kill()
            key = f"protected/views/{self.KEY}"
            self.assertIn(f"process {holder.pid}", report["kept"][key])
            self.assertNotIn(key, report["published"])
        self.assertIn(f"protected/views/{self.KEY}", self.publish(state)["published"])

    def test_a_mapping_of_a_layer_counts_though_its_descriptor_is_closed(self) -> None:
        self.ready()
        state = self.layers()
        fd = os.open(state / f"protected/dyld/{self.CACHE}/part", os.O_RDWR)
        held = mmap.mmap(fd, 0)
        os.close(fd)
        read, write = os.pipe()
        pid = os.fork()
        if pid == 0:
            os.closerange(3, 4096)  # mmap keeps a copy of the descriptor too
            signal.pause()
            os._exit(0)
        os.close(write)
        os.read(read, 1)  # ends when the child has closed them all
        os.close(read)
        held.close()
        try:
            report = self.publish(state)
        finally:
            os.kill(pid, signal.SIGKILL)
            os.waitpid(pid, 0)
        key = f"protected/dyld/{self.CACHE}"
        self.assertIn(f"process {pid}", report["kept"][key])

    def test_who_opens_a_layer_after_the_first_look_gets_nothing_of_it(self) -> None:
        self.ready()
        state = self.layers()
        view, cache = f"protected/views/{self.KEY}", f"protected/dyld/{self.CACHE}"
        os.link(state / cache / "part", state / view / "shared")
        real, holders = S.open_keys, []

        def look() -> dict[str, int]:
            found = real()
            if not holders:  # right after the first look, before the rename
                folder = os.open(state / cache, os.O_RDONLY | os.O_DIRECTORY)
                holders.append(subprocess.Popen(["/usr/bin/sleep", "60"], stdin=folder))
                os.close(folder)
            return found

        try:
            with mock.patch.object(S, "open_keys", look):
                report = self.publish(state)
        finally:
            for holder in holders:
                holder.kill()
                holder.wait()
        self.assertEqual(report["published"], [])
        for key in (view, cache):  # the view shares a file with what was opened
            self.assertIn(f"process {holders[0].pid}", report["kept"][key])
            self.assertFalse((self.own / key).exists())
        self.assertEqual(os.listdir(f"{self.store}.a/.stage"), [])

    def test_nobody_else_gets_a_view_or_a_layer(self) -> None:
        self.ready()
        for command in (S.attach, S.prepare):
            code, _, said = call(
                command,
                uid=STRANGER,
                no_unit=True,
                one_account=True,
                others="",
                team=False,
            )
            self.assertEqual(code, 2)
            self.assertIn("for one account", said)
        self.assertFalse((self.view.parent / str(STRANGER)).exists())

    def test_an_install_that_came_as_far_as_the_refused_mount_keeps_its_runtime(
        self,
    ) -> None:
        old = self.shut
        (old / "cache/runtimes/ios").mkdir(parents=True)
        (old / "cache/runtimes/ios/receipt.json").write_text("sealed")
        inode = os.lstat(old / "cache/runtimes/ios/receipt.json").st_ino
        Path(f"{old}.a/{ACCOUNT}/protected/views").mkdir(parents=True)
        S.write_pointer(old)
        self.assertEqual(self.prepare()[0], 0)
        S.ensure_store(self.store)
        S.normalize(self.store)
        self.attach()
        seen = self.view / "cache/runtimes/ios/receipt.json"
        self.assertEqual((os.lstat(seen).st_ino, seen.read_text()), (inode, "sealed"))
        self.assertEqual(stat.S_IMODE(os.lstat(self.shut).st_mode), 0o700)
        self.assertFalse(Path(f"{old}.a").exists())

    def test_a_cut_off_change_is_finished_by_the_next_call(self) -> None:
        for stop in range(4):
            with self.subTest(stop=stop), machine() as top:
                old = top / "lib/frostline-store"
                (old / "cache/runtimes/ios").mkdir(parents=True)
                Path(f"{old}.a").mkdir()
                S.write_pointer(old)
                real, left = Path.rename, [stop]

                def rename(
                    path: Path,
                    to: Path,
                    real: Callable[[Path, Path], Path] = real,
                    left: list[int] = left,
                ) -> Path:
                    if left[0] == 0:
                        raise KeyboardInterrupt
                    left[0] -= 1
                    return real(path, to)

                with (
                    mock.patch.object(S.Path, "rename", rename),
                    contextlib.suppress(KeyboardInterrupt),
                ):
                    self.prepare()
                self.assertEqual(self.prepare()[0], 0)
                self.assertTrue((old / "store/cache/runtimes/ios").is_dir())
                self.assertTrue((old / "store.a").is_dir())
                self.assertEqual(S.store_dir(), old / "store")
                self.assertEqual(M.one_owner(), M.Owner(ACCOUNT, ACCOUNT))

    def test_a_store_that_phones_used_is_not_changed_in_place(self) -> None:
        S.write_pointer(self.shut)
        self.shut.mkdir()
        used = Path(f"{self.shut}.a/{ACCOUNT}/protected/dyld/{self.CACHE}")
        used.mkdir(parents=True)
        code, _, said = self.prepare()
        self.assertEqual(code, 2)
        self.assertIn("--import FILE", said)
        self.assertTrue(used.is_dir())
        self.assertIsNone(M.one_owner())

    def test_a_refused_mount_leaves_none_behind(self) -> None:
        source, view = self.top / "source", self.top / "view"
        source.mkdir()
        view.mkdir()
        script = self.top / "mount"
        script.write_text(
            '#!/bin/bash\n/usr/bin/mount --bind "${@: -2:1}" "${@: -1}"\necho refused >&2\nexit 2\n'
        )
        script.chmod(0o755)
        real: Any = subprocess.run

        def run(command: list[str], **kw: object) -> subprocess.CompletedProcess[str]:
            if command[0] == "/usr/bin/mount":
                command = [str(script), *command[1:]]
            return real(command, **kw)

        with mock.patch.object(S.subprocess, "run", run):
            self.assertEqual(S.bind_idmapped(source, view, ACCOUNT, ACCOUNT), "refused")
        self.assertEqual(S.mounts_under(str(view)), [])
        self.assertEqual(sorted(p.name for p in (self.top / "lib").iterdir()), [])

    def test_check_names_what_the_account_could_write_or_not_read(self) -> None:
        self.ready()
        (self.store / "derived/new").write_text("root's")
        self.shut.chmod(0o755)
        problems = "\n".join(call(S.check)[1]["problems"])
        self.assertIn("derived/new: owner 0", problems)
        self.assertIn(f"{self.shut}: not root's alone", problems)


def load_tests(
    loader: unittest.TestLoader, found: unittest.TestSuite, pattern: str | None
) -> unittest.TestSuite:
    """RealMounts by itself only where it can run; elsewhere InANamespace runs it, and no skip is counted for it"""
    cases = [Record, Service, Prepare, Cause, Team, Installer]
    cases.append(RealMounts if ids_here() else InANamespace)
    return unittest.TestSuite(loader.loadTestsFromTestCase(case) for case in cases)


if __name__ == "__main__":
    unittest.main()
