"""cv-ci r4: the kit's bin/frostline imports frostline.py from a bytecode cache on every route, never runs it as a script.

Before, it cached in $FROSTLINE_STATE/cache/pycache only when that or the cache folder was writable: with no state cache (a lab's
own state folder) it ran `python3 -B frostline.py` (compiled every call), and with a pycache this user cannot write it set the
prefix anyway (compiled every call, nothing cached): 0.46 and 0.74 s of CPU per call against 0.10 s (MEASURED dev-box, two runs).
Now those cases use the caller's own checked-hash cache (frostline_pyc.py). The wrapper is the real text make_kit412.py writes;
frostline.py is a stub that reports how it was started."""

import ast
import json
import os
import shutil
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1]
MAKE_KIT = TOOLS.parent / "kit/make_kit412.py"
STUB = """import json, os, sys
def main():
    with open('/proc/self/cmdline', 'rb') as f:
        cmd = f.read().split(b'\\0')
    print(json.dumps({'prefix': sys.pycache_prefix, 'argv': sys.argv, 'name': __name__,
                      'cmdline_names_cli': any(x.endswith(b'frostline.py') for x in cmd)}))
"""


def wrapper_text() -> str:
    for node in ast.walk(ast.parse(MAKE_KIT.read_text())):
        if (
            isinstance(node, ast.Call)
            and getattr(node.func, "id", None) == "put"
            and node.args
            and getattr(node.args[0], "value", None) == "bin/frostline"
        ):
            return next(
                ast.literal_eval(k.value) for k in node.keywords if k.arg == "text"
            )
    raise AssertionError("make_kit412.py writes no bin/frostline")


@unittest.skipUnless(shutil.which("sh"), "needs a POSIX shell")
class WrapperCache(unittest.TestCase):
    def setUp(self) -> None:
        self.t = Path(tempfile.mkdtemp(prefix="fl-wrap-"))
        self.addCleanup(shutil.rmtree, self.t, True)
        os.chmod(self.t, 0o700)
        self.kit = self.t / "kit"
        tools = self.kit / "stack/tools"
        tools.mkdir(parents=True)
        (self.kit / "bin").mkdir()
        (tools / "frostline.py").write_text(STUB)
        base = repr(str(self.t / "pyc-")) + " + str(uid)"
        (tools / "frostline_pyc.py").write_text(
            (TOOLS / "frostline_pyc.py")
            .read_text()
            .replace('f"/var/tmp/frostline-pyc-{uid}"', base)
        )
        self.bin = self.kit / "bin/frostline"
        self.bin.write_text(wrapper_text())
        self.bin.chmod(0o755)
        self.state = self.t / "state"
        self.state.mkdir(mode=0o700)

    def test_the_agent_of_a_forward_is_imported_from_the_cache_too(self) -> None:
        """each `rn up` starts one per port and waits for it: 0.47 s as a script (MEASURED)"""
        client = (
            "import json, os, sys; sys.path.insert(0, sys.argv.pop(1)); import frostline_client_main as M\n"
            "os.execv = lambda path, argv: (print(json.dumps(argv)), sys.exit(0))\nM.main()"
        )
        words = ("_forward-agent", "--id", "a", "--port", "8090")
        env = {
            **os.environ,
            "HOME": str(self.t),
            "PYTHONDONTWRITEBYTECODE": "1",
            "XDG_CACHE_HOME": str(self.t / "xdg"),
        }
        env.pop("FROSTLINE_NO_PYCACHE", None)
        asked = subprocess.run(
            ["python3", "-c", client, str(TOOLS), "--device", "d1", *words],
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )
        argv = json.loads(asked.stdout.splitlines()[-1])
        stub = str(self.kit / "stack/tools/frostline.py")
        argv[argv.index(str(TOOLS / "frostline.py"))] = stub
        said = subprocess.run(argv, env=env, capture_output=True, text=True, timeout=60)
        got = json.loads(said.stdout)
        self.assertEqual(got["argv"], [stub, "--device", "d1", *words])
        self.assertTrue(got["prefix"].startswith(f"{self.t}/pyc-"), got)
        self.assertEqual((got["name"], got["cmdline_names_cli"]), ("frostline", True))

    def run_cli(self, *args: str, **env: str) -> dict:
        e = {
            k: v
            for k, v in os.environ.items()
            if k
            not in ("FROSTLINE_NO_PYCACHE", "PYTHONPYCACHEPREFIX", "XDG_CACHE_HOME")
        }
        e.update(
            FROSTLINE_HOME=str(self.kit),
            FROSTLINE_STATE=str(self.state),
            XDG_CACHE_HOME=str(self.t / "xdg"),
            **env,
        )
        r = subprocess.run(
            [str(self.bin), *args], capture_output=True, text=True, env=e, timeout=60
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def own_cache(self) -> Path:
        return self.t / f"pyc-{os.getuid()}"

    def test_a_writable_state_cache_is_used_as_before(self) -> None:
        (self.state / "cache").mkdir(mode=0o700)
        out = self.run_cli("status", "--json")
        self.assertEqual(out["prefix"], str(self.state / "cache/pycache"))
        self.assertEqual(
            out["argv"],
            [str(self.kit / "stack/tools/frostline.py"), "status", "--json"],
        )
        self.assertEqual(
            out["name"], "frostline"
        )  # imported, never __main__ (a script is compiled every call)
        self.assertTrue(
            out["cmdline_names_cli"]
        )  # process finders that look for frostline.py in argv still match

    def test_no_state_cache_uses_the_callers_own_cache(self) -> None:
        out = self.run_cli("look")
        self.assertEqual(Path(out["prefix"]).parent, self.own_cache())
        self.assertEqual(out["name"], "frostline")
        self.assertTrue(out["cmdline_names_cli"])
        self.run_cli("look")
        pycs = list(self.own_cache().rglob("frostline.*.pyc"))
        self.assertTrue(pycs)
        self.assertEqual(
            pycs[0].read_bytes()[4:8], b"\3\0\0\0"
        )  # checked-hash: a changed source is recompiled, never run

    def test_a_pycache_this_user_cannot_write_is_not_used(self) -> None:
        (self.state / "cache").mkdir(mode=0o700)
        (self.state / "cache/pycache").mkdir(mode=0o500)
        self.addCleanup(os.chmod, self.state / "cache/pycache", 0o700)
        out = self.run_cli("look")
        self.assertEqual(Path(out["prefix"]).parent, self.own_cache())

    def test_a_pycache_link_is_not_followed(self) -> None:
        (self.state / "cache").mkdir(mode=0o700)
        elsewhere = self.t / "elsewhere"
        elsewhere.mkdir()
        (self.state / "cache/pycache").symlink_to(elsewhere)
        out = self.run_cli("look")
        self.assertEqual(Path(out["prefix"]).parent, self.own_cache())
        self.assertEqual(list(elsewhere.iterdir()), [])

    def test_the_off_switch_caches_nothing(self) -> None:
        (self.state / "cache").mkdir(mode=0o700)
        out = self.run_cli("look", FROSTLINE_NO_PYCACHE="1")
        self.assertIsNone(out["prefix"])
        self.assertEqual(out["name"], "frostline")
        self.assertFalse((self.state / "cache/pycache").exists())
        self.assertFalse(self.own_cache().exists())

    def test_the_own_cache_is_private(self) -> None:
        self.run_cli("look")
        st = self.own_cache().stat()
        self.assertEqual((stat.S_IMODE(st.st_mode), st.st_uid), (0o700, os.getuid()))


if __name__ == "__main__":
    unittest.main()
