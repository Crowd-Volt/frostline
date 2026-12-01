"""tenancy P2: frostline_launch.py, the no-root launcher. Refusals are unit tests; the namespace itself is built for real
(a user + mount namespace of this account, folders of its own) and skipped where the kernel or the host's AppArmor refuses one.
Run: python3 -m unittest canon/stack/tools/tests/test_launch.py"""

import contextlib
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from collections.abc import Generator
from pathlib import Path
from typing import Any


@contextlib.contextmanager
def scratch_dir() -> Generator[str]:
    with tempfile.TemporaryDirectory() as d:
        yield d


TOOLS = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
spec = importlib.util.spec_from_file_location(
    "frostline_launch_t", TOOLS / "frostline_launch.py"
)
assert spec is not None and spec.loader is not None
L: Any = importlib.util.module_from_spec(spec)
spec.loader.exec_module(L)


def userns_allowed() -> bool:
    q = subprocess.run(
        [sys.executable, "-c", "import os; os.unshare(os.CLONE_NEWUSER)"],
        capture_output=True,
    )
    return q.returncode == 0


class Paths(unittest.TestCase):
    def test_root_chain_refused_when_a_parent_is_writable_or_foreign(self) -> None:
        with scratch_dir() as d:
            d = os.path.realpath(d)
            sub = os.path.join(d, "a", "b")
            os.makedirs(sub)
            os.chmod(os.path.join(d, "a"), 0o777)
            me = os.getuid()
            with self.assertRaises(L.Refused):
                L.check_root_path(sub, owners=(0, me))  # a parent anyone may write
            os.chmod(os.path.join(d, "a"), 0o755)
            os.chmod(d, 0o755)
            with self.assertRaises(L.Refused):
                L.check_root_path(sub, owners=(0,))  # not root's
            self.assertEqual(L.check_root_path("/usr", owners=(0,)), "/usr")

    def test_link_and_relative_paths_refused(self) -> None:
        with scratch_dir() as d:
            d = os.path.realpath(d)
            os.symlink("/usr", os.path.join(d, "l"))
            with self.assertRaises(L.Refused):
                L.check_root_path(os.path.join(d, "l"), owners=(0, os.getuid()))
            with self.assertRaises(L.Refused):
                L.check_root_path("usr", owners=(0,))

    def test_state_folder_must_be_mine_and_private(self) -> None:
        with scratch_dir() as d:
            d = os.path.realpath(d)
            s = os.path.join(d, "state")
            self.assertEqual(L.account_state(s, os.getuid()), s)  # made, 0700
            os.chmod(s, 0o755)
            with self.assertRaises(L.Refused):
                L.account_state(s, os.getuid())
            with self.assertRaises(L.Refused):
                L.account_state("relative", os.getuid())

    def test_store_parts_take_only_fixed_names_and_hex_keys(self) -> None:
        with scratch_dir() as d:
            d = os.path.realpath(d)
            for rel in (
                "cache/runtimes",
                "derived",
                "protected/views/" + "a" * 64,
                "protected/views/not-a-key",
                "protected/dyld/" + "b" * 64,
                "other",
            ):
                os.makedirs(os.path.join(d, rel))
            Path(d, "machine.json").write_text("{}")
            self.assertEqual(
                sorted(rel for rel, _ in L.store_parts(d)),
                ["cache/runtimes", "derived", "machine.json"],
            )  # without the account's own folder no key is mounted: a store's own keys are nobody's
            got = [rel for rel, _ in L.store_parts(d, d)]
            self.assertEqual(
                sorted(got),
                sorted(
                    [
                        "cache/runtimes",
                        "derived",
                        "machine.json",
                        "protected/views/" + "a" * 64,
                        "protected/dyld/" + "b" * 64,
                    ]
                ),
            )

    MOUNTINFO = (
        "30 1 8:1 / / rw,relatime shared:1 - ext4 /dev/root rw\n"
        "443 30 8:1 /var/lib/store /var/lib/store.d/1006 ro,relatime,idmapped shared:1 - ext4 /dev/root rw\n"
        "444 30 8:1 /var/lib/store /var/lib/store.d/1007 rw,relatime,idmapped shared:1 - ext4 /dev/root rw\n"
        "445 30 8:1 /var/lib/store /var/lib/store.d/1008 ro,relatime shared:1 - ext4 /dev/root rw\n"
        "446 30 8:1 /var/lib/other /var/lib/store.d/1009 ro,relatime,idmapped shared:1 - ext4 /dev/root rw\n"
        "447 30 8:1 /var/lib/store.a/1006 /var/lib/store.d/1006.own ro,relatime,idmapped shared:1 - ext4 /dev/root rw\n"
        "448 30 8:1 /var/lib/store.a/1007 /var/lib/store.d/1008.own ro,relatime,idmapped shared:1 - ext4 /dev/root rw\n"
    )

    def test_the_account_s_view_is_a_read_only_idmapped_bind_of_the_store_and_nothing_else(
        self,
    ) -> None:
        rows = L.mountinfo_rows(self.MOUNTINFO)
        L_check = L.check_root_parent
        L.check_root_parent = lambda v: v  # the folder above is root's on a real box
        try:
            self.assertEqual(
                L.store_view("/var/lib/store", 1006, rows), "/var/lib/store.d/1006"
            )
            self.assertEqual(
                L.store_view("/var/lib/store", 1006, rows, own=True),
                "/var/lib/store.d/1006.own",
            )
            with self.assertRaises(
                L.Refused
            ):  # another account's folder behind this account's name
                L.store_view("/var/lib/store", 1008, rows, own=True)
            for uid in (
                1007,
                1008,
                1009,
                1010,
            ):  # writable / not idmapped / another source / absent
                with self.assertRaises(L.Refused):
                    L.store_view("/var/lib/store", uid, rows)
        finally:
            L.check_root_parent = L_check

    def test_expected_root_follows_the_mount_the_store_lives_on(self) -> None:
        rows = L.mountinfo_rows(
            "30 1 8:1 / / rw - ext4 /dev/root rw\n31 30 8:2 /data /srv rw - ext4 /dev/sdb rw\n"
        )
        self.assertEqual(L.expected_root("/var/lib/store", rows), "/var/lib/store")
        self.assertEqual(L.expected_root("/srv/store", rows), "/data/store")


class Arguments(unittest.TestCase):
    def test_options_are_a_closed_list(self) -> None:
        self.assertEqual(
            L.parse_opts(["--cwd", "/x", "--", "a", "b"], ("cwd",)),
            ({"cwd": "/x"}, ["a", "b"]),
        )
        for bad in (["--mount", "/x", "--", "a"], ["--cwd"], ["a"], ["--cwd", "/x"]):
            with self.assertRaises(L.Refused):
                L.parse_opts(bad, ("cwd",))

    def test_relative_redirect_refused(self) -> None:
        with self.assertRaises(L.Refused):
            L.abs_opt({"cwd": "rel"}, "cwd")

    def test_only_the_kits_python_tools_run(self) -> None:
        tool = str(TOOLS / "frostline_tree.py")
        self.assertEqual(
            L.allowed_program(["/usr/bin/python3", "-B", tool, "cleanup"])[:2],
            ["/usr/bin/python3", "-B"],
        )
        for bad in (
            ["/bin/sh", "-c", "id"],
            ["/usr/bin/python3", "-c", "import os"],
            ["/usr/bin/python3", "-B", "/tmp/x.py"],
            ["/usr/bin/env", "true"],
            ["/usr/bin/python3"],
            [],
        ):
            with self.assertRaises(L.Refused):
                L.allowed_program(bad)

    def test_mount_verbs_are_the_three(self) -> None:
        self.assertEqual(L.BROKER_VERBS, ("mount", "tmpfs", "umount"))

    def test_unknown_operation_refused(self) -> None:
        self.assertEqual(L.main(["shell"]), 2)
        self.assertEqual(L.main([]), 2)


@unittest.skipUnless(
    userns_allowed(), "no unprivileged user namespace here (kernel or AppArmor)"
)
class Namespace(unittest.TestCase):
    """A real namespace in a child process: it maps one id, refuses a nested user namespace, makes /etc read-only, and the
    holder answers the three mount verbs for this account only."""

    def run_child(self, code: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-B", "-c", code],
            capture_output=True,
            text=True,
            timeout=60,
        )

    def test_namespace_and_broker(self) -> None:
        with scratch_dir() as d:
            d = os.path.realpath(d)
            for n in ("real", "target", "etc", "kit", "run"):
                os.makedirs(
                    os.path.join(d, n), mode=0o700 if n in ("real", "run") else 0o755
                )
            os.makedirs(os.path.join(d, "real", "dn-12345678", "p"))
            code = f"""
import json, os, socket, sys, threading, time
sys.path.insert(0, {str(TOOLS)!r})
import frostline_launch as L
d = {d!r}
os.environ['XDG_RUNTIME_DIR'] = d + '/run'
lay = L.Layout(state_target=d + '/target', etc=d + '/etc')
rec = L.build_namespace(d + '/real', d + '/kit', os.getuid(), os.getgid(), 'tester', layout=lay)
out = {{'uid_map': open('/proc/self/uid_map').read().split(), 'max': open('/proc/sys/user/max_user_namespaces').read().strip()}}
try:
    os.unshare(L.CLONE_NEWUSER); out['nested'] = 'allowed'
except OSError as e:
    out['nested'] = e.errno
try:
    open(d + '/etc/x', 'w'); out['etc_rw'] = True
except OSError as e:
    out['etc_rw'] = False
out['trusted'] = rec['trusted']
out['record_in_ns'] = L.inside_namespace(d + '/etc/userns.json')
# the broker, on the account's own socket, in this process (a thread), for the real verbs
os.makedirs(d + '/run/frostline-ns', exist_ok=True)
t = threading.Thread(target=L.serve_mounts, args=(os.getuid(), os.getgid(), d + '/target'), daemon=True)
t.start()
for _ in range(100):
    if os.path.exists(L.broker_path(os.getuid())):
        break
    time.sleep(0.05)
pre = d + '/target/dn-12345678/p'
out['tmpfs'] = L.mount_request(['tmpfs', pre, str(300 << 20)])[0]
out['mounted'] = any(l.split()[4] == pre for l in open('/proc/self/mountinfo'))
out['refused_etc'] = L.mount_request(['umount', '/etc'])[0]
out['refused_shell'] = L.mount_request(['bind', '/', '/mnt'])[0]
out['umount'] = L.mount_request(['umount', pre])[0]
out['unmounted'] = not any(l.split()[4] == pre for l in open('/proc/self/mountinfo'))
print(json.dumps(out))
"""
            q = self.run_child(code)
            self.assertEqual(q.returncode, 0, q.stderr[-2000:])
            out = json.loads(q.stdout.strip().splitlines()[-1])
            self.assertEqual(out["uid_map"][2], "1")
            self.assertEqual(out["max"], "0")
            self.assertEqual(out["nested"], 28)  # ENOSPC: no nested user namespace
            self.assertFalse(out["etc_rw"])
            self.assertTrue(out["record_in_ns"])
            self.assertIn(d + "/etc", out["trusted"])
            self.assertEqual(out["tmpfs"], 0)
            self.assertTrue(out["mounted"])
            self.assertEqual(out["refused_etc"], 2)
            self.assertEqual(out["refused_shell"], 2)
            self.assertEqual(out["umount"], 0)
            self.assertTrue(out["unmounted"])

    def test_capabilities_dropped_before_exec(self) -> None:
        code = f"""
import sys, os
sys.path.insert(0, {str(TOOLS)!r})
import frostline_launch as L
uid, gid = os.getuid(), os.getgid()
os.unshare(L.CLONE_NEWUSER | L.CLONE_NEWNS); L.write_maps(uid, gid)
assert L.cap_sets()['CapEff'] != 0
L.drop_all_caps()
c = L.cap_sets()
print(c['CapEff'], c['CapPrm'], c['CapInh'], c['CapAmb'], c['CapBnd'])
"""
        q = self.run_child(code)
        self.assertEqual(q.returncode, 0, q.stderr[-1500:])
        self.assertEqual(q.stdout.split(), ["0"] * 5)


if __name__ == "__main__":
    unittest.main()
