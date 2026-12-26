"""canon4.34: the cached view GC keeps the views an installed kit uses (key.view_source and the additions in it), and mounted,
recent and donor views; it never chmods a file."""

import json
import os
import stat
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import frostline_views as FV  # noqa: E402

DAY = 86400
OLD, NEW = "0a" * 32, "0b" * 32  # an uninstalled kit's resource_view.py digest, the installed kit's


def mkview(
    root: Path,
    key: str,
    source: str,
    built: float,
    donor: bool = True,
    shared: Path | None = None,
    additions: str | None = None,
) -> Path:
    v = root / key
    (v / "runtime-resources" / "sub").mkdir(parents=True)
    doc = {
        "built": built,
        "key": {"view_source": source, "additions_receipt": additions},
    }
    (v / "record.json").write_text(json.dumps(doc))
    if donor:
        (v / "donor.json").write_text(json.dumps(doc))
    f = v / "runtime-resources" / "sub" / "file"
    if shared is not None:
        os.link(shared, f)  # a sealed file's hard link
    else:
        f.write_text("x")
    os.chmod(v / "runtime-resources" / "sub", 0o555)  # sealed directories are read-only
    os.utime(v, (built, built))
    return v


class ViewsGC(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "views"
        self.root.mkdir()
        self.sealed = Path(self.tmp.name) / "sealed"
        self.sealed.write_text("apple bytes stand-in")
        os.chmod(self.sealed, 0o444)
        self.now = time.time()
        self.keys = {c: c * 64 for c in "1234"}
        mkview(self.root, self.keys["1"], OLD, self.now - 9 * DAY, shared=self.sealed)
        mkview(self.root, self.keys["2"], OLD, self.now - 7 * DAY, donor=False)
        mkview(self.root, self.keys["3"], OLD, self.now - 5 * DAY)  # the newest old view with a donor.json
        mkview(self.root, self.keys["4"], NEW, self.now - 9 * DAY)  # an installed kit's, however old

    def tearDown(self) -> None:
        for root, dirs, _ in os.walk(self.tmp.name):
            for d in dirs:
                os.chmod(os.path.join(root, d), 0o755)
        self.tmp.cleanup()

    def age(self, key: str, days: int) -> None:  # an edit in a view counts as its use
        os.utime(self.root / key, (self.now - days * DAY, self.now - days * DAY))

    def verdicts(
        self,
        sources: dict[str, set[str] | None] | None = None,
        mounted: list[str] | None = None,
    ) -> dict[str, tuple[str, str]]:
        kits = {NEW: None} if sources is None else sources
        rows = FV.plan(self.root, kits, mounted=mounted or [])
        return {name[:1]: (verdict, why) for name, _, _, verdict, why in rows}

    def test_installed_kit_source_kept_other_removed(self) -> None:
        v = self.verdicts()
        self.assertEqual(v["4"], ("keep", "an installed kit uses it"))
        self.assertEqual(v["3"], ("keep", "reuse donor (the previous view)"))
        self.assertEqual(v["1"], ("remove", "no installed kit uses it"))
        self.assertEqual(v["2"], ("remove", "no installed kit uses it"))

    def test_no_installed_kit_keeps_all(self) -> None:
        v = self.verdicts({})
        self.assertEqual(
            set(v.values()), {("keep", "no installed kit was found")}
        )

    def test_a_kits_file_with_the_additions_of_another_kit_is_no_use(self) -> None:
        # MEASURED 12-24: 4.38.48 and the kit after it have the same resource_view.py; the view of the one that is gone stayed
        mkview(self.root, "5" * 64, NEW, self.now - 8 * DAY, additions="gone")
        mkview(self.root, "6" * 64, NEW, self.now - 8 * DAY, additions="here")
        v = self.verdicts({NEW: {"here"}})
        self.assertEqual(v["5"], ("remove", "no installed kit uses it"))
        self.assertEqual(v["6"], ("keep", "an installed kit uses it"))
        self.assertEqual(v["4"][0], "keep")  # its key names no additions
        self.assertEqual(self.verdicts({NEW: None})["5"][0], "keep")  # they cannot be told
        # such a view can be the one that the next build takes its links from
        mkview(self.root, "7" * 64, NEW, self.now - 4 * DAY, additions="gone")
        v = self.verdicts({NEW: {"here"}})
        self.assertEqual(v["7"], ("keep", "reuse donor (the previous view)"))
        self.assertEqual(v["3"][0], "remove")

    def test_mounted_and_recent(self) -> None:
        mounted = ["/var/lib/frostline/protected/views/%s/runtime-resources" % self.keys["1"]]
        self.assertEqual(self.verdicts(mounted=mounted)["1"], ("keep", "mounted"))
        (self.root / self.keys["2"] / ".used").touch()  # just used
        self.assertEqual(self.verdicts()["2"], ("keep", "used in the last 60 min"))

    def test_donor_is_newest_old_view_with_donor_json(self) -> None:
        # a view an installed kit uses is never the donor kept for the next build: it stays anyway
        mkview(self.root, "5" * 64, NEW, self.now - 2 * DAY)
        self.assertEqual(self.verdicts()["3"][0], "keep")
        # a view without its tree is no donor (view_cache._donor): the next newest one is
        os.chmod(self.root / self.keys["3"] / "runtime-resources" / "sub", 0o755)
        os.rename(
            self.root / self.keys["3"] / "runtime-resources",
            self.root / self.keys["3"] / "moved",
        )
        self.age(self.keys["3"], 5)
        v = self.verdicts()
        self.assertEqual(v["3"][0], "remove")
        self.assertEqual(v["1"], ("keep", "reuse donor (the previous view)"))

    def test_donor_json_preferred_over_record(self) -> None:
        view = self.root / self.keys["2"]
        (view / "donor.json").write_text(
            json.dumps({"built": self.now - 7 * DAY, "key": {"view_source": NEW}})
        )
        with mock.patch.object(
            Path, "read_text", autospec=True, side_effect=Path.read_text
        ) as read:
            self.assertEqual(self.verdicts()["2"], ("keep", "an installed kit uses it"))
        self.assertNotIn(view / "record.json", [c.args[0] for c in read.call_args_list])
        (view / "donor.json").unlink()  # a view from before donor.json: its record answers
        self.age(self.keys["2"], 7)
        self.assertEqual(self.verdicts()["2"][0], "remove")

    def test_gc_removes_without_chmod_on_files(self) -> None:
        before = os.stat(self.sealed)
        out = FV.gc(self.root, {NEW: None})
        self.assertEqual(out["errors"], [])
        self.assertEqual(sorted(p.name[:1] for p in self.root.iterdir()), ["3", "4"])
        self.assertEqual({r["source"] for r in out["removed"]}, {OLD[:16]})
        after = os.stat(self.sealed)
        self.assertEqual(stat.S_IMODE(after.st_mode), 0o444)  # the sealed file's mode is untouched
        self.assertEqual(after.st_nlink, before.st_nlink - 1)  # its link in the removed view is gone

    def test_dry_run_changes_nothing(self) -> None:
        out = FV.gc(self.root, {NEW: None}, dry_run=True)
        self.assertEqual(len(out["removed"]), 2)
        self.assertEqual(len(list(self.root.iterdir())), 4)

    def test_mount_state_live_vs_stale(self) -> None:
        ns_live = Path(self.tmp.name) / "dn-aaaaaaaa"
        ns_old = Path(self.tmp.name) / "sr-bbbbbbbb"
        for ns in (ns_live, ns_old):
            (ns / "p").mkdir(parents=True)
            os.utime(ns, (self.now - 3 * DAY, self.now - 3 * DAY))
        mounts = [
            (self.keys["3"], str(ns_live / "p/runtime-resources")),
            (self.keys["4"], str(ns_old / "p/runtime-resources")),
        ]
        with (
            mock.patch.object(FV, "_view_mounts", return_value=mounts),
            mock.patch.object(
                FV, "_live_text", return_value="python3 monitor.py %s/p run 600" % ns_live
            ),
        ):
            st = FV.mount_state(self.now)
        self.assertEqual(st[self.keys["3"]]["live"], [str(ns_live / "p/runtime-resources")])
        self.assertEqual(st[self.keys["4"]]["stale"], [str(ns_old / "p/runtime-resources")])

    def test_gc_for_judges_by_the_installed_kits(self) -> None:
        class C:
            state = self.tmp.name
            protected = self.tmp.name

        with mock.patch(
            "frostline_store.kit_view_sources", return_value={NEW: None}
        ) as sources:
            out = FV.gc_for(C(), dry_run=True)
        sources.assert_called_once()
        self.assertEqual(sources.call_args.args[-1], Path(self.tmp.name, "machine.json"))
        self.assertEqual(len(out["removed"]), 2)
        self.assertIn("cache_builds", out)


if __name__ == "__main__":
    unittest.main()
