"""frostline_markers: stack names come only from the kit's shipped extension data, never from a caller"""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import frostline_markers as MK

DOC = {
    "controlled_field_class_prefixes": ["Ctl"],
    "alert_classes": ["Overlay"],
    "app_log_prefixes": ["App"],
    "deferred_content": [
        {
            "classes": ["RootA", "RootB"],
            "content": "ContentShown",
            "loaded": "ScriptLoaded",
        }
    ],
}


class Markers(unittest.TestCase):
    def tree(self, temp: str, doc: dict, installed: bool = False) -> Path:
        base = (
            Path(temp) / ("libexec/frostline" if installed else "extensions") / "stack"
        )
        base.mkdir(parents=True)
        (base / "markers.json").write_text(json.dumps(doc))
        return Path(temp)

    def test_source_tree_markers_merge_and_render_for_the_observer(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            m = MK.load(self.tree(temp, DOC))
            self.assertEqual(
                (
                    m["controlled_field_class_prefixes"],
                    m["alert_classes"],
                    m["app_log_prefixes"],
                ),
                (["Ctl"], ["Overlay"], ["App"]),
            )
            self.assertEqual(
                MK.deferred_content_env(m), "RootA,RootB;ContentShown;ScriptLoaded"
            )

    def test_how_an_app_is_given_its_content_reaches_the_observer(self) -> None:
        entry = {
            "classes": ["RootA"],
            "content": "ContentShown",
            "given": {
                "args": ["--url", "-Place"],
                "again": {"class": "Launcher", "default": "launcher.last"},
            },
        }
        with tempfile.TemporaryDirectory() as temp:
            m = MK.load(self.tree(temp, dict(DOC, deferred_content=[entry])))
        self.assertEqual(
            MK.deferred_content_env(m),
            "RootA;ContentShown;;--url,-Place;Launcher=launcher.last",
        )
        for bad in (
            [],
            {"args": "--url"},
            {"args": ["url"]},
            {"args": ["--a;b"]},
            {"again": {"class": "Launcher"}},
            {"again": {"class": "a b", "default": "x"}},
            {"again": {"class": "Launcher", "default": "a|b"}},
        ):
            with self.subTest(bad=bad), tempfile.TemporaryDirectory() as temp:
                doc = dict(DOC, deferred_content=[dict(entry, given=bad)])
                self.assertEqual(MK.load(self.tree(temp, doc))["deferred_content"], [])

    def test_a_file_that_does_not_fit_is_skipped_whole(self) -> None:
        for bad in (
            {"alert_classes": ["a b"]},
            {"alert_classes": "Overlay"},
            {"deferred_content": [{"classes": [], "content": "X"}]},
            {"deferred_content": [{"classes": ["A"]}]},
        ):
            with self.subTest(bad=bad), tempfile.TemporaryDirectory() as temp:
                m = MK.load(self.tree(temp, dict(DOC, **bad)))
                self.assertEqual((m["alert_classes"], m["deferred_content"]), ([], []))

    def test_falsy_ready_hold_values_are_invalid(self) -> None:
        for value in ({}, "", [], 0, False):
            with self.subTest(value=value), tempfile.TemporaryDirectory() as temp:
                entry = {
                    "classes": ["RootA"],
                    "content": "ContentShown",
                    "ready_hold": value,
                }
                parsed = MK.load(self.tree(temp, dict(DOC, deferred_content=[entry])))
                self.assertEqual(parsed["deferred_content"], [])

    def test_an_installed_kit_reads_only_root_owned_files_that_no_one_else_can_write(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = self.tree(temp, DOC, installed=True)
            self.assertEqual(
                MK.load(root)["alert_classes"], []
            )  # owned by this test's user, not root
            real = os.fstat
            with mock.patch.object(
                MK.os,
                "fstat",
                lambda fd: os.stat_result((0o100644, *real(fd)[1:4], 0, *real(fd)[5:])),
            ):
                MK._CACHE.clear()
                self.assertEqual(MK.load(root)["alert_classes"], ["Overlay"])
            with mock.patch.object(
                MK.os,
                "fstat",
                lambda fd: os.stat_result((0o100664, *real(fd)[1:4], 0, *real(fd)[5:])),
            ):
                MK._CACHE.clear()
                self.assertEqual(MK.load(root)["alert_classes"], [])

    def test_a_link_is_not_followed(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = self.tree(temp, DOC)
            target = root / "extensions/stack/markers.json"
            real = root / "real.json"
            target.rename(real)
            target.symlink_to(real)
            self.assertEqual(MK.load(root)["alert_classes"], [])

    def test_the_repository_ships_the_rn_extension_markers(self) -> None:
        m = MK.load()
        self.assertTrue(m["deferred_content"] and m["controlled_field_class_prefixes"])


if __name__ == "__main__":
    unittest.main()
