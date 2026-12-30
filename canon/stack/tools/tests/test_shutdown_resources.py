"""Shutdown observations never authorize eviction or hide unknown cleanup."""

import json
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any, cast
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import frostline_shutdown as S
from _names import STATE_RUN_DIR


class Resources(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = Path(self.tmp.name)
        self.run = self.state / STATE_RUN_DIR / "r/20261114T211829Z-aaaa"
        self.run.mkdir(parents=True)
        prefix = str(self.state / "dn-12345678/p")
        self.session: dict[str, Any] = dict(prefix=prefix, app_run=str(self.run))
        self.generation = "a" * 64
        self.target = str(self.state / "sr-aaaaaaaa/p/runtime-resources")
        self.source = str(
            self.state / "protected/views" / self.generation / "runtime-resources"
        )
        self.mount = dict(mount_id="574", root=self.source, target=self.target)
        self.receipt = dict(
            stable_simulator_root=dict(
                path=self.target,
                generation=self.generation,
                state="mounted",
                named_by="generation",
                mount=self.mount.copy(),
            ),
            view_cache=dict(key=self.generation),
            resource_view=dict(
                view_root=prefix + "/runtime-resources",
                view_generation=dict(
                    key=self.generation, home=str(Path(self.source).parent)
                ),
            ),
        )
        self.write()

    def write(self):
        (self.run / "result.json").write_text(json.dumps(self.receipt))

    def inspect(self, rows=None, stopped=True):
        with patch.object(
            S, "mount_census", return_value=[self.mount] if rows is None else rows
        ):
            return S.inspect(self.state, self.session, self.run, stopped)

    def test_known_retained_cache_and_repeat(self):
        for _ in range(2):
            out = self.inspect()
            self.assertTrue(out["cleanup_verified"])
            self.assertEqual(out["private_mounts"], "clean")
            self.assertEqual(out["retained_shared_caches"][0]["mount_id"], "574")

    def test_a_stable_view_fallback_receipt_is_verified_without_a_retained_cache(
        self,
    ) -> None:
        self.receipt["stable_simulator_root"] = dict(
            path=self.target,
            state="fallback",
            generation=self.generation,
            named_by="generation",
            reason="the mount helper refused rc 2: the shared stable view already has a mount",
        )
        self.write()
        out = self.inspect(
            rows=[]
        )  # nothing of this launch is mounted: it kept its private view
        self.assertTrue(out["cleanup_verified"])
        self.assertEqual(out["retained_shared_caches"], [])
        self.assertIn("private view", out["shared_cache_identity"])
        self.receipt["stable_simulator_root"].pop(
            "reason"
        )  # a fallback names its reason, or the receipt is not trusted
        self.write()
        self.assertFalse(self.inspect(rows=[])["cleanup_verified"])

    def test_a_launch_without_a_stable_root_is_verified_by_its_private_view(
        self,
    ) -> None:
        """the XCTest runner path (no lsd token, runner/launch.py) records no stable_simulator_root; its down is not a failure"""
        self.receipt["view_cache"] = dict(
            key=self.generation, state="reused", mount={"mount_id": "395"}
        )
        for absent in (
            True,
            False,
        ):  # the key left out (as run.py writes it) and written as null
            with self.subTest(absent=absent):
                receipt: dict[str, Any] = self.receipt
                if absent:
                    receipt.pop("stable_simulator_root", None)
                else:
                    receipt["stable_simulator_root"] = None
                self.write()
                out = self.inspect(rows=[])
                self.assertTrue(out["cleanup_verified"], out)
                self.assertEqual(out["errors"], [])
                self.assertEqual(out["retained_shared_caches"], [])
                self.assertIn("no stable simulator root", out["shared_cache_identity"])
        # "built": the launch made the view itself (canary 12-02: the first XCTest launch after an install answered
        # cleanup-failed, and passed on the retry that reused the view)
        for state in ("mounted", "built", "built-concurrently"):
            with self.subTest(state=state):
                self.receipt["view_cache"]["state"] = state
                self.write()
                out = self.inspect(rows=[])
                self.assertTrue(out["cleanup_verified"], out)

    def test_a_launch_without_a_stable_root_still_needs_a_matching_private_view_and_clean_mounts(
        self,
    ) -> None:
        self.receipt.pop("stable_simulator_root")
        self.receipt["view_cache"] = dict(key=self.generation, state="reused")
        self.write()
        good = json.loads(json.dumps(self.receipt))
        self.assertTrue(self.inspect(rows=[])["cleanup_verified"])
        private = dict(
            self.mount, target=str(Path(self.state) / "dn-12345678/p/runtime-resources")
        )
        self.assertFalse(
            self.inspect(rows=[private])["cleanup_verified"]
        )  # its private mount is still there
        for label, edit in [
            ("another cache key", lambda r: r["view_cache"].update(key="b" * 64)),
            (
                "an unknown cache state",
                lambda r: r["view_cache"].update(state="stolen"),
            ),
            ("no view cache", lambda r: r.pop("view_cache")),
            (
                "another view root",
                lambda r: r["resource_view"].update(view_root="/elsewhere"),
            ),
            (
                "another generation home",
                lambda r: r["resource_view"]["view_generation"].update(
                    home="/elsewhere"
                ),
            ),
            (
                "a malformed key",
                lambda r: [
                    r["view_cache"].update(key="x"),
                    r["resource_view"]["view_generation"].update(key="x"),
                ],
            ),
        ]:
            with self.subTest(label):
                broken = json.loads(json.dumps(good))
                edit(broken)
                self.receipt.clear()
                self.receipt.update(broken)
                self.write()
                out = self.inspect(rows=[])
                self.assertFalse(out["cleanup_verified"])
                self.assertEqual(
                    out["errors"], ["run-receipt-or-cache-identity-unverified"]
                )

    def test_reused_receipt_has_only_mount_id(self):
        self.receipt["stable_simulator_root"].update(
            state="reused", mount={"mount_id": "574"}
        )
        self.write()
        self.assertTrue(self.inspect()["cleanup_verified"])

    def test_applied_overlay_reports_private_cleanup_and_reused_view(self) -> None:
        desired = {"display_host": "b" * 64}
        self.session.update(dev_overlay={"requested": desired, "applied": desired})
        self.receipt["dev_overlay"] = {"artifacts": desired, "applied": desired}
        self.receipt["view_cache"]["state"] = "reused"
        stable = self.receipt.pop("stable_simulator_root")
        self.write()
        result = self.inspect()
        self.assertTrue(result["cleanup_verified"], result)
        self.assertEqual(result["retained_shared_caches"], [])
        self.assertEqual(result["private_mounts"], "clean")
        self.assertFalse(self.inspect(stopped=False)["cleanup_verified"])
        self.receipt["stable_simulator_root"] = stable
        self.write()
        self.assertFalse(self.inspect()["cleanup_verified"])
        self.receipt.pop("stable_simulator_root")
        self.receipt["dev_overlay"]["applied"] = {"display_host": "c" * 64}
        self.write()
        self.assertFalse(self.inspect()["cleanup_verified"])

    def test_busy_private_and_runtime_survivor(self):
        private = dict(self.mount, target=self.session["prefix"] + "/runtime-resources")
        self.assertEqual(
            self.inspect([private, self.mount])["private_mounts"], "remaining"
        )
        self.assertFalse(self.inspect([private, self.mount])["cleanup_verified"])
        for state in (False, None):
            self.assertFalse(self.inspect(stopped=state)["cleanup_verified"])

    def test_state_on_its_own_mount(self):
        """canon4.36 (lab 2 on kit r2): mountinfo names a bind mount's root inside its source filesystem"""
        disk = dict(
            mount_id="40", root="/", target=str(self.state)
        )  # a data disk mounted at the state
        on_disk = "/protected/views/%s/runtime-resources" % self.generation
        row = dict(self.mount, root=on_disk)
        self.assertEqual(S.fs_root([disk], self.source), on_disk)
        for receipt_mount in ({"mount_id": "574"}, dict(self.mount, root=on_disk)):
            self.receipt["stable_simulator_root"].update(
                state="reused" if len(receipt_mount) == 1 else "mounted",
                mount=receipt_mount,
            )
            self.write()
            out = self.inspect([disk, row])
            self.assertTrue(out["cleanup_verified"], out)
            self.assertEqual(out["retained_shared_caches"][0]["source"], self.source)
        bind = dict(
            mount_id="41", root="/home/u/lab-run/state", target=str(self.state)
        )  # a bind-mounted lab state
        self.receipt["stable_simulator_root"].update(
            state="reused", mount={"mount_id": "574"}
        )
        self.write()
        self.assertTrue(
            self.inspect(
                [bind, dict(self.mount, root="/home/u/lab-run/state" + on_disk)]
            )["cleanup_verified"]
        )
        self.assertFalse(
            self.inspect([bind, self.mount])["cleanup_verified"]
        )  # the unmapped path is no longer the root there
        self.assertFalse(
            self.inspect([disk, dict(self.mount, root="/elsewhere" + on_disk)])[
                "cleanup_verified"
            ]
        )

    def test_a_view_renamed_under_its_mount_is_still_the_receipts(self) -> None:
        """a view that did not pass its check gets another name while devices have it mounted (view_cache.py); `down` of such a device
        said that its cleanup could not be verified, with nothing left behind"""
        views = str(self.state / "protected/views")
        renamed = f"{views}/.revoked-{self.generation}-1798236711/runtime-resources"
        out = self.inspect([dict(self.mount, root=renamed)])
        self.assertTrue(out["cleanup_verified"], out)
        self.assertEqual(out["retained_shared_caches"][0]["mount_id"], "574")
        for other in (
            renamed.replace(self.generation, "b" * 64),
            renamed.replace("1798236711", "x"),
            renamed.replace(views, "/elsewhere"),
            renamed + "/inside",
            f"{views}/.revoked-{self.generation}/runtime-resources",
        ):
            with self.subTest(root=other):
                self.assertFalse(
                    self.inspect([dict(self.mount, root=other)])["cleanup_verified"]
                )

    def test_a_view_that_moved_to_the_store_is_still_the_receipts(self) -> None:
        """an update moves an account's view from its own folder into the machine's store and shows it at the same path: `down` of a device
        that had ended before said, each time, that its cleanup could not be verified, with nothing left behind"""
        inside = f"/protected/views/{self.generation}/runtime-resources"
        bind = dict(mount_id="41", root="/home/u/state", target=str(self.state))
        store = dict(
            mount_id="42",
            root="/store.a/1000/protected/views/" + self.generation,
            target=str(Path(self.source).parent),
        )
        private = str(self.state / "dn-12345678/p/runtime-resources")

        simulator_root = cast(dict[str, object], self.receipt["stable_simulator_root"])

        def verified(root: str) -> bool:
            for stable in ({"mount_id": "574"}, dict(self.mount, root=root)):
                simulator_root.update(
                    state="reused" if len(stable) == 1 else "mounted", mount=stable
                )
                self.receipt["view_cache"] = dict(
                    key=self.generation,
                    mount=dict(mount_id="575", root=root, target=private),
                )
                self.write()
                if not self.inspect([bind, store])["cleanup_verified"]:
                    return False
            return True

        self.assertTrue(verified("/home/u/state" + inside))
        self.assertTrue(verified("/store.a/1000" + inside))
        for other in (
            "/home/u/state" + inside.replace(self.generation, "b" * 64),
            "/home/u/state" + inside + "/System",
            "/home/u/state/x/../" + inside.lstrip("/"),
            f"/home/u/elsewhere/{self.generation}/runtime-resources",
        ):
            with self.subTest(root=other):
                self.assertFalse(verified(other))
        # what is mounted now is held against where the view stands now, as before
        simulator_root.update(state="reused", mount={"mount_id": "574"})
        self.receipt["view_cache"] = dict(key=self.generation)
        self.write()
        old = dict(self.mount, root="/home/u/state" + inside)
        self.assertFalse(self.inspect([bind, store, old])["cleanup_verified"])

    def test_state_without_kit_custody_skips_only_the_receipt_check(self):
        (self.run / "result.json").write_text(
            "bad"
        )  # a lab-route receipt names views outside protected/
        with patch.object(S, "mount_census", return_value=[]):
            out = S.inspect(self.state, self.session, self.run, True, custody=False)
            self.assertTrue(out["cleanup_verified"])
            self.assertEqual(out["errors"], [])
            self.assertIn("not-checked", out["shared_cache_identity"])
            self.assertFalse(
                S.inspect(self.state, self.session, self.run, None, custody=False)[
                    "cleanup_verified"
                ]
            )
        private = dict(self.mount, target=self.session["prefix"] + "/runtime-resources")
        with patch.object(S, "mount_census", return_value=[private]):
            self.assertFalse(
                S.inspect(self.state, self.session, self.run, True, custody=False)[
                    "cleanup_verified"
                ]
            )
        self.assertFalse(
            self.inspect()["cleanup_verified"]
        )  # with custody the bad receipt still fails

    def test_unknown_stale_and_malformed_receipts(self):
        for key, value in [("root", "/unrelated"), ("target", self.target + "/child")]:
            with self.subTest(key=key):
                self.assertFalse(
                    self.inspect([dict(self.mount, **{key: value})])["cleanup_verified"]
                )
        # canon4.37.7.1: the same mount seen from another mount namespace (the launch tree's, #792) has another ID: verified,
        # and the ID reported is the one of the namespace that was read
        out = self.inspect([dict(self.mount, mount_id="846")])
        self.assertTrue(out["cleanup_verified"], out)
        self.assertEqual(out["retained_shared_caches"][0]["mount_id"], "846")
        (self.run / "result.json").write_text("bad")
        self.assertFalse(self.inspect()["cleanup_verified"])
        (self.run / "result.json").unlink()
        self.assertFalse(self.inspect([])["cleanup_verified"])

    def test_inspection_failure_and_unrelated_device_not_exposed(self):
        with patch.object(S, "mount_census", side_effect=PermissionError):
            out = S.inspect(self.state, self.session, self.run, True)
            self.assertFalse(out["cleanup_verified"])
            self.assertEqual(out["private_mounts"], "unknown")
        other = dict(
            self.mount, target=str(self.state / "dn-87654321/p/runtime-resources")
        )
        out = self.inspect([self.mount, other])
        self.assertTrue(out["cleanup_verified"])
        self.assertNotIn("87654321", json.dumps(out))
        self.assertEqual(
            other["target"], str(self.state / "dn-87654321/p/runtime-resources")
        )

    def test_wrong_run_mapping_or_generation_fails(self):
        self.session["app_run"] = str(self.run) + "-old"
        self.assertFalse(self.inspect()["cleanup_verified"])
        self.session["app_run"] = str(self.run)
        self.receipt["resource_view"]["view_generation"]["key"] = "b" * 64
        self.write()
        self.assertFalse(self.inspect()["cleanup_verified"])


if __name__ == "__main__":
    unittest.main()
