"""lab 6 (11-24): the first-keyboard profile. Recorded once per runtime receipt and shared-cache generation (KeyboardWindow),
replayed first at boot for the generation the active kit admitted (boot_replay), never for another runtime or generation, and
bounded in size at both ends.
Run: python3 -m unittest canon/stack/tools/tests/test_readahead_first_keyboard.py"""

import hashlib
import importlib.util
import json
import marshal
import os
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("readahead_kbd", HERE / "readahead.py")
assert spec is not None and spec.loader is not None
ra = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ra)

PAGE = ra.PAGE
K1, K0 = "1" * 64, "0" * 64
RT, RT_OTHER = "e" * 64, "d" * 64


def row(path: Path, n: int = 4 * PAGE, start: int = 0) -> tuple:
    st = os.stat(path)
    return (
        0,
        str(path),
        st.st_dev,
        st.st_ino,
        st.st_size,
        st.st_mtime_ns,
        [(start, n)],
    )


class Fixture(unittest.TestCase):
    def setUp(self) -> None:
        self.t = tempfile.TemporaryDirectory()
        self.addCleanup(self.t.cleanup)
        self.state = state = Path(self.t.name)
        self.ra_dir = state / "protected/readahead"
        self.ra_dir.mkdir(parents=True)
        self.dyld = state / "protected/dyld"
        for key in (K1, K0):
            (self.dyld / key).mkdir(parents=True)
            (self.dyld / key / ra.CACHE_BASE).write_bytes(
                key[:1].encode() * (16 * PAGE)
            )
        self.glyphs = state / "derived/coreglyphs/bundle/Assets.car"
        self.glyphs.parent.mkdir(parents=True)
        self.glyphs.write_bytes(b"g" * (32 * PAGE))
        self.kit = state / "kit"
        self.kit.mkdir()
        (self.kit / "KIT-MANIFEST.sha256").write_text("kit manifest\n")
        (state / "machine.json").write_text(
            json.dumps({"runtime_base": {"receipt_sha256": RT}})
        )
        (state / "LAUNCH.lock").touch()
        # every variant ever launched, across generations (MEASURED lab 6: 34 entries, nine generations): never the selector
        (self.ra_dir / ".gen-last.json").write_text(
            json.dumps({"": K0, "warm": K1, "lean": K0})
        )
        self.admit(K1)

    def admit(self, key: str) -> None:
        kit_id = (
            "manifest:"
            + hashlib.sha256(
                (self.kit / "KIT-MANIFEST.sha256").read_bytes()
            ).hexdigest()
        )
        other = "manifest:" + hashlib.sha256(b"another kit").hexdigest()
        (self.dyld / ra.KITS_FILE).write_text(
            json.dumps(
                {
                    other: {"key": K0 if key == K1 else K1, "at": 9},
                    kit_id: {"key": key, "at": 1},
                }
            )
        )

    def profile(
        self,
        runtime: str,
        generation: str,
        rows: list,
        name: str | None = None,
        **extra: object,
    ) -> Path:
        rec = dict(
            {
                "version": 2,
                "kind": ra.KBD_KIND,
                "runtime": runtime,
                "generation": generation,
                "recorded": 1.0,
                "stats": {},
                "order": rows,
            },
            **extra,
        )
        path = self.ra_dir / (name or ra.kbd_name(runtime, generation))
        path.write_bytes(marshal.dumps(rec))
        return path

    def launch_record(self, *rows: tuple) -> None:
        (self.ra_dir / ("o" + "a" * 31 + ".order.marshal")).write_bytes(
            marshal.dumps({"version": 2, "order": list(rows)})
        )

    def boot(self) -> dict[str, Any]:
        return ra.boot_replay(self.state, self.kit)


class GenerationSelection(Fixture):
    def test_profile_of_the_active_kits_generation_is_read_first(self) -> None:
        main = self.dyld / K1 / ra.CACHE_BASE
        self.profile(RT, K1, [row(self.glyphs, 8 * PAGE), row(main, 2 * PAGE)])
        self.profile(RT, K0, [row(self.dyld / K0 / ra.CACHE_BASE, 16 * PAGE)])
        self.launch_record(row(main, 16 * PAGE))
        order = []
        pread = os.pread

        def read(fd: int, n: int, offset: int) -> bytes:
            order.append(os.readlink(f"/proc/self/fd/{fd}"))
            return pread(fd, n, offset)

        with (
            mock.patch.object(ra.os, "pread", side_effect=read),
            mock.patch.multiple(ra, QD=1, CHUNK=PAGE),
        ):
            out = self.boot()
        self.assertEqual(out["keyboard"]["read_bytes"], 10 * PAGE)
        self.assertEqual(out["keyboard"]["profile_bytes"], 10 * PAGE)
        self.assertIsInstance(out["keyboard"]["finished_s"], float)
        self.assertEqual(out["launch"]["read_bytes"], 16 * PAGE)
        self.assertEqual(out["read_bytes"], 26 * PAGE)
        # the keyboard's pages come before every launch-record page, and the other generation's profile is never read
        self.assertEqual(order[:10], [str(self.glyphs)] * 8 + [str(main)] * 2)
        self.assertNotIn(str(self.dyld / K0 / ra.CACHE_BASE), order)

    def test_switching_the_admitted_generation_switches_the_profile(self) -> None:
        self.profile(RT, K1, [row(self.glyphs, 8 * PAGE)])
        self.profile(RT, K0, [row(self.dyld / K0 / ra.CACHE_BASE, 4 * PAGE)])
        self.admit(K0)
        out = self.boot()
        self.assertEqual(out["keyboard"]["read_bytes"], 4 * PAGE)

    def test_no_profile_for_the_generation_still_replays_the_launch_record(
        self,
    ) -> None:
        self.profile(
            RT, K0, [row(self.glyphs, 8 * PAGE)]
        )  # a profile exists, for another generation
        main = self.dyld / K1 / ra.CACHE_BASE
        self.launch_record(row(main, 4 * PAGE))
        out = self.boot()
        self.assertEqual(out["keyboard"], {"skipped": "missing"})
        self.assertEqual(out["launch"]["read_bytes"], 4 * PAGE)

    def test_kit_not_in_the_admission_index_reads_nothing(self) -> None:
        self.profile(RT, K1, [row(self.glyphs, 8 * PAGE)])
        (self.kit / "KIT-MANIFEST.sha256").write_text(
            "a kit whose generation was never admitted\n"
        )
        self.assertEqual(self.boot(), {"skipped": "no admitted shared cache"})

    def test_profile_name_is_keyed_to_runtime_and_generation(self) -> None:
        names = {ra.kbd_name(r, g) for r in (RT, RT_OTHER) for g in (K1, K0)}
        self.assertEqual(len(names), 4)
        self.assertTrue(all(ra.KBD_NAME.fullmatch(n) for n in names))


class StaleProfile(Fixture):
    def test_profile_of_another_generation_under_the_live_name_is_ignored(self) -> None:
        self.profile(RT, K0, [row(self.glyphs, 8 * PAGE)], name=ra.kbd_name(RT, K1))
        out = self.boot()
        self.assertEqual(
            out["keyboard"], {"skipped": "another shared-cache generation"}
        )
        self.assertEqual(out["read_bytes"], 0)

    def test_profile_of_another_runtime_under_the_live_name_is_ignored(self) -> None:
        self.profile(
            RT_OTHER, K1, [row(self.glyphs, 8 * PAGE)], name=ra.kbd_name(RT, K1)
        )
        self.assertEqual(self.boot()["keyboard"], {"skipped": "another runtime"})

    def test_changed_files_are_skipped_and_the_rest_replayed(self) -> None:
        main = self.dyld / K1 / ra.CACHE_BASE
        self.profile(RT, K1, [row(self.glyphs, 8 * PAGE), row(main, 2 * PAGE)])
        self.glyphs.write_bytes(
            b"G" * (33 * PAGE)
        )  # rebuilt in place: other size, other mtime
        out = self.boot()
        self.assertEqual(out["keyboard"]["read_bytes"], 2 * PAGE)
        self.assertEqual(
            ra.kbd_current(self.ra_dir / ra.kbd_name(RT, K1), RT, K1), "files changed"
        )  # recorded again

    def test_garbage_and_wrong_kind_are_ignored(self) -> None:
        (self.ra_dir / ra.kbd_name(RT, K1)).write_bytes(b"\x00not marshal")
        self.assertEqual(self.boot()["keyboard"], {"skipped": "unreadable"})
        self.profile(RT, K1, [row(self.glyphs)], kind="launch")
        self.assertEqual(
            self.boot()["keyboard"], {"skipped": "not a first-keyboard profile"}
        )
        self.profile(RT, K1, [("x",)])
        self.assertEqual(self.boot()["keyboard"], {"skipped": "malformed"})

    def test_kbd_current_names_why_a_profile_must_be_recorded(self) -> None:
        path = self.ra_dir / ra.kbd_name(RT, K1)
        self.assertEqual(ra.kbd_current(path, RT, K1), "missing")
        self.profile(RT, K1, [row(self.glyphs)])
        self.assertIsNone(ra.kbd_current(path, RT, K1))
        self.assertEqual(
            ra.kbd_current(path, RT, K0), "another shared-cache generation"
        )
        self.assertEqual(ra.kbd_current(path, RT_OTHER, K1), "another runtime")


class DeviceNumber(Fixture):
    """MEASURED lab 3 (11-25): an Azure deallocate/start renumbered the root filesystem (st_dev 2049 -> 2065)"""

    @staticmethod
    def moved(r: tuple) -> tuple:
        return (r[0], r[1], r[2] + 16, *r[3:])

    def test_a_renumbered_device_still_replays_both_phases(self) -> None:
        main = self.dyld / K1 / ra.CACHE_BASE
        self.profile(RT, K1, [self.moved(row(self.glyphs, 8 * PAGE))])
        self.launch_record(self.moved(row(main, 4 * PAGE)))
        out = self.boot()
        self.assertEqual(out["keyboard"]["read_bytes"], 8 * PAGE)
        self.assertEqual(out["launch"]["read_bytes"], 4 * PAGE)
        self.assertIsNone(ra.kbd_current(self.ra_dir / ra.kbd_name(RT, K1), RT, K1))

    def test_another_inode_is_still_skipped(self) -> None:
        r = row(self.glyphs, 8 * PAGE)
        self.profile(RT, K1, [(r[0], r[1], r[2], r[3] + 1, *r[4:])])
        self.assertEqual(self.boot()["keyboard"]["read_bytes"], 0)
        self.assertEqual(
            ra.kbd_current(self.ra_dir / ra.kbd_name(RT, K1), RT, K1), "files changed"
        )


class SizeBound(Fixture):
    def test_boot_refuses_a_profile_over_the_bound(self) -> None:
        self.profile(RT, K1, [row(self.glyphs, 8 * PAGE)])
        with mock.patch.object(ra, "KBD_LIMIT", 8 * PAGE):
            self.assertEqual(self.boot()["keyboard"]["read_bytes"], 8 * PAGE)
        with mock.patch.object(ra, "KBD_LIMIT", 8 * PAGE - 1):
            out = self.boot()
        self.assertTrue(
            out["keyboard"]["skipped"].startswith("over the size bound"), out
        )
        self.assertEqual(out["read_bytes"], 0)

    def test_default_bound_is_tens_of_mib(self) -> None:
        self.assertLessEqual(ra.KBD_LIMIT, 96 << 20)

    def test_writer_refuses_an_oversized_profile(self) -> None:
        with mock.patch.object(ra, "KBD_LIMIT", PAGE):
            with self.assertRaises(ValueError):
                ra.kbd_write(
                    self.ra_dir / ra.kbd_name(RT, K1),
                    [row(self.glyphs, 2 * PAGE)],
                    RT,
                    K1,
                    {},
                )
        self.assertFalse((self.ra_dir / ra.kbd_name(RT, K1)).exists())

    def test_writer_keeps_a_few_generations(self) -> None:
        for i in range(ra.KBD_KEEP + 3):
            path = self.ra_dir / ra.kbd_name(RT, f"{i:064x}")
            ra.kbd_write(path, [row(self.glyphs)], RT, f"{i:064x}", {})
            os.utime(path, (i, i))
        self.assertEqual(
            len([p for p in self.ra_dir.iterdir() if ra.KBD_NAME.fullmatch(p.name)]),
            ra.KBD_KEEP,
        )
        self.assertTrue(path.exists())


class Window(Fixture):
    """KeyboardWindow with the page-table walk replaced: what it keeps from the samples it sees"""

    def run_window(
        self, samples: list[dict[str, list]], limit: int | None = None, out: bool = True
    ) -> tuple[dict[str, Any], Path]:
        samples = list(samples)
        snaps = iter(samples)
        last = samples[-1]
        with (
            mock.patch.object(
                ra, "present", side_effect=lambda pids: next(snaps, last)
            ),
            mock.patch.object(ra, "launch_processes", return_value=[1]),
            mock.patch.object(ra, "KBD_SAMPLE_S", 3600),
            mock.patch.object(ra, "_bind_roots", return_value=[]),
            mock.patch.object(
                ra, "KBD_LIMIT", limit if limit is not None else ra.KBD_LIMIT
            ),
        ):
            w = ra.KeyboardWindow("/prefix", [self.dyld / K1, self.state / "derived"])
            w.start()
            target = self.ra_dir / ra.kbd_name(RT, K1)
            return w.finish(target if out else None, RT, K1), target

    @staticmethod
    def pages(*idx: int) -> list[tuple[int, int]]:
        return [(i * PAGE, (i + 1) * PAGE) for i in idx]

    def test_only_pages_new_in_the_window_inside_the_roots_are_kept(self) -> None:
        app = self.state / "apps/My.app/My"
        app.parent.mkdir(parents=True)
        app.write_bytes(b"a" * (8 * PAGE))
        main = self.dyld / K1 / ra.CACHE_BASE
        before = {str(self.glyphs): self.pages(0, 1), str(main): self.pages(0)}
        after = {
            str(self.glyphs): self.pages(0, 1, 20, 21),
            str(main): self.pages(0, 5),
            str(app): self.pages(3),
        }
        res, target = self.run_window([before, after])
        self.assertEqual(res["written"], str(target))
        rec = marshal.loads(target.read_bytes())
        got = {r[1]: r[6] for r in rec["order"]}
        self.assertEqual(
            got,
            {str(self.glyphs): [(20 * PAGE, 2 * PAGE)], str(main): [(5 * PAGE, PAGE)]},
        )
        self.assertIsNone(ra.kbd_current(target, RT, K1))
        self.assertEqual(rec["stats"]["bytes"], 3 * PAGE)

    def test_window_over_the_bound_writes_nothing(self) -> None:
        before = {str(self.glyphs): self.pages(0)}
        after = {str(self.glyphs): self.pages(0, *range(10, 30))}
        res, target = self.run_window([before, after], limit=4 * PAGE)
        self.assertTrue(res["refused"].startswith("over the size bound"))
        self.assertFalse(target.exists())

    def test_window_without_new_pages_or_without_a_keyboard_writes_nothing(
        self,
    ) -> None:
        same = {str(self.glyphs): self.pages(0, 1)}
        res, target = self.run_window([same, same])
        self.assertEqual(res["refused"], "the window mapped no new shared page")
        res, target = self.run_window(
            [same, {str(self.glyphs): self.pages(0, 1, 9)}], out=False
        )
        self.assertNotIn("written", res)
        self.assertFalse(target.exists())


HOME = HERE.parent
os.environ.setdefault("FROSTLINE_HOME", str(HOME.parent))
os.environ.setdefault("FROSTLINE_STATE", scratch_dir(prefix="fl-kbd-"))
sys.path.insert(0, str(HERE))
sys.argv = ["frostline"]
sys.dont_write_bytecode = True
import frostline_core as F  # noqa: E402
import session_store_fake as SSF  # noqa: E402


class CapturePass(unittest.TestCase):
    def setUp(self) -> None:
        self.t = tempfile.TemporaryDirectory()
        self.addCleanup(self.t.cleanup)
        self.ra_dir = Path(self.t.name)
        self.target = (
            self.ra_dir / ra.kbd_name(RT, K1),
            RT,
            K1,
            Path("/runtime/Preferences.app"),
        )
        for p in (
            mock.patch.object(F, "readahead_dir", return_value=self.ra_dir),
            mock.patch.object(F, "_kbd_target", return_value=self.target),
            mock.patch.object(F, "_ls_pending", return_value=[]),
            mock.patch.object(F, "_kbd_foreground_since", return_value=False),
        ):
            p.start()
            self.addCleanup(p.stop)

    def test_needed_until_recorded_and_gives_up_after_the_tries(self) -> None:
        self.assertEqual(F._kbd_needed(), "missing")
        (self.ra_dir / F.KBD_LAST).write_text(
            json.dumps({"generation": K0, "tries": F.KBD_TRIES})
        )
        self.assertEqual(
            F._kbd_needed(), "missing"
        )  # tries of another generation do not count
        (self.ra_dir / F.KBD_LAST).write_text(
            json.dumps({"generation": K1, "tries": F.KBD_TRIES})
        )
        self.assertIsNone(F._kbd_needed())
        with mock.patch.dict(os.environ, {"FROSTLINE_READAHEAD_KBD": "off"}):
            (self.ra_dir / F.KBD_LAST).unlink()
            self.assertIsNone(F._kbd_needed())

    def test_kick_after_a_foreground_down_records_a_missing_profile(self) -> None:
        with (
            mock.patch.multiple(
                F,
                INSTALLED=True,
                DEVICE="d1",
                _bg_busy=lambda: False,
                _bg_record=lambda: {"state": "done", "app": "/s"},
                _order_stale_edit=lambda fn: [],
            ),
            mock.patch.object(
                F, "_cache_spawn", return_value={"state": "building"}
            ) as spawn,
        ):
            self.addCleanup(lambda: F.BG_DUE.unlink(missing_ok=True))
            out = F._cache_reorder_kick()
            assert out is not None
            self.assertEqual(
                (out["state"], out["apps"]), ("due", ["the first keyboard"])
            )
            spawn.assert_not_called()  # the core starts it after a long pause
            (self.ra_dir / F.KBD_LAST).write_text(
                json.dumps({"generation": K1, "tries": F.KBD_TRIES})
            )
            self.assertIsNone(F._cache_reorder_kick())

    def test_pass_launches_as_the_service_user_and_reports_a_refused_up(self) -> None:
        seen: list[dict[str, str]] = []

        def launch(
            argv: list[str], env: dict[str, str], timeout: int, stdin: str | None = None
        ) -> tuple[str, str, int, None]:
            seen.append(env)
            if "_runtime" in argv:
                return (
                    '{"ok": false, "error": "permission", "message": "refused"}\n',
                    "",
                    8,
                    None,
                )
            return "{}\n", "", 0, None

        caller = {"FROSTLINE_CALLER": "member", "KEEP": "1"}
        with mock.patch.multiple(
            F,
            _order_held=lambda: None,
            _bg_launch=launch,
            _bg_cpus=lambda: "6-7",
        ):
            row = F._bg_keyboard(["fl"], caller)
        assert row is not None
        self.assertEqual(
            row["result"]["up"], {"error": "permission", "message": "refused"}
        )
        self.assertTrue(seen)
        for env in seen:
            self.assertNotIn("FROSTLINE_CALLER", env)
            self.assertEqual(env["KEEP"], "1")
        self.assertEqual(json.loads((self.ra_dir / F.KBD_LAST).read_text())["tries"], 1)

    def test_echo_needs_the_key_in_a_visible_text_input(self) -> None:
        self.assertTrue(
            F._kbd_echo(
                [{"cls": "UISearchBarTextField", "vis": True, "value": "a"}], "a"
            )
        )
        self.assertFalse(
            F._kbd_echo(
                [
                    {
                        "cls": "UISearchBarTextField",
                        "vis": True,
                        "value": "",
                        "label": "Search",
                    }
                ],
                "a",
            )
        )
        self.assertFalse(
            F._kbd_echo(
                [{"cls": "UISearchBarTextField", "vis": False, "value": "a"}], "a"
            )
        )
        self.assertFalse(
            F._kbd_echo([{"cls": "UILabel", "vis": True, "text": "a"}], "a")
        )

    def run_pass(
        self, tap_rc: int = 0, echo: bool = True, quiet: bool = True
    ) -> tuple[dict | None, list[list[str]], list]:
        """_bg_keyboard against a fake device: Settings comes up with a search field; the window records what finish gets"""
        argvs: list[list[str]] = []
        finishes: list = []
        devices = Path(self.t.name) / "agent"
        (devices / "devices" / F.BG_DEVICE).mkdir(parents=True, exist_ok=True)
        SSF.STORE.put(F.BG_DEVICE, {"prefix": "/prefix"})
        field = {
            "cls": "UISearchBarTextField",
            "vis": True,
            "c": [201, 120],
            "value": "a" if echo else "",
        }

        def launch(
            argv: list[str], env: dict[str, str], timeout: int, stdin: str | None = None
        ) -> tuple[str, str, int, None]:
            argvs.append(argv)
            if "_runtime" in argv:
                return '{"ok": true}\n', "", 0, None
            if "look" in argv:
                return json.dumps({"nodes": [field]}) + "\n", "", 0, None
            if "tap" in argv:
                return "{}\n", "", tap_rc, None
            return "{}\n", "", 0, None

        class Window:
            def __init__(self, prefix: str, roots: list) -> None:
                pass

            def start(self) -> dict:
                return {}

            def finish(self, out: object, runtime: str, generation: str) -> dict:
                finishes.append(out)
                return {"written": str(out)} if out else {}

        fake_ra = mock.Mock(
            KeyboardWindow=Window,
            BOOT_CACHE_DIRS=ra.BOOT_CACHE_DIRS,
            kbd_name=ra.kbd_name,
            kbd_current=ra.kbd_current,
        )
        with (
            mock.patch.multiple(
                F,
                _order_held=lambda: None if quiet else "devices are up: mine",
                _bg_launch=launch,
                _bg_cpus=lambda: "6-7",
                AGENT_ROOT=devices,
                _ra=lambda: fake_ra,
                KBD_ECHO_S=0.5,
            ),
            mock.patch.object(F.time, "sleep", lambda s: None),
        ):
            row = F._bg_keyboard(["fl"], {})
        return row, argvs, finishes

    def test_a_failed_tap_or_no_echo_writes_no_profile(self) -> None:
        row, _, finishes = self.run_pass(tap_rc=1)
        assert row is not None
        self.assertEqual(finishes, [None])
        self.assertIn("tap exit 1", row["result"]["refused"])
        (self.ra_dir / F.KBD_LAST).unlink()
        row, _, finishes = self.run_pass(echo=False)
        assert row is not None
        self.assertEqual(finishes, [None])
        self.assertIn("did not show", row["result"]["refused"])
        (self.ra_dir / F.KBD_LAST).unlink()
        row, _, finishes = self.run_pass()
        assert row is not None
        self.assertEqual(finishes, [self.target[0]])

    def test_a_busy_host_launches_nothing_and_counts_no_try(self) -> None:
        row, argvs, _ = self.run_pass(quiet=False)
        self.assertEqual(row, {"skipped": "devices are up: mine"})
        self.assertEqual(argvs, [])
        self.assertFalse((self.ra_dir / F.KBD_LAST).exists())

    def test_queued_launchservices_preps_go_first(self) -> None:
        with mock.patch.object(F, "_ls_pending", return_value=[{"app": "x"}]):
            row, argvs, _ = self.run_pass()
        self.assertEqual(row, {"skipped": "LaunchServices preps are queued"})
        self.assertEqual(argvs, [])

    def test_a_pass_a_member_interrupted_is_no_try(self) -> None:
        with mock.patch.object(F, "_kbd_foreground_since", return_value=True):
            row, _, _ = self.run_pass(echo=False)
        assert row is not None
        self.assertEqual(row["state"], "interrupted")
        self.assertEqual(json.loads((self.ra_dir / F.KBD_LAST).read_text())["tries"], 0)
        self.assertEqual(F._kbd_needed(), "missing")

    def test_the_build_records_the_keyboard_after_the_launchservices_preps(
        self,
    ) -> None:
        import inspect

        src = inspect.getsource(F.cmd_cache_build)
        self.assertLess(
            src.rindex("_bg_ls_drain(env)"), src.index("kbd = _bg_keyboard(me, env)")
        )

    def test_field_is_the_first_visible_text_input(self) -> None:
        nodes = [
            {"cls": "UILabel", "label": "Settings", "c": [50, 50], "vis": True},
            {"cls": "UISearchBarTextField", "c": [10, 10], "vis": False},
            {"cls": "UITextField", "secure": True, "c": [20, 20], "vis": True},
            {
                "cls": "UISearchBarTextField",
                "label": "Search",
                "c": [201, 120],
                "vis": True,
            },
            {"cls": "UITextField", "c": [201, 400], "vis": True},
        ]
        self.assertEqual(F._kbd_field(nodes), [201, 120])
        self.assertIsNone(F._kbd_field(nodes[:3]))


if __name__ == "__main__":
    unittest.main()
