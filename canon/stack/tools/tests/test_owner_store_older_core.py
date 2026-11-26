"""An installed core that predates the ownership store (4.38) answers `unknown command _owner`; a lab or dev tree's
tools then keep 4.38's owner.json. Any other refusal still fails closed. Remove with _PreStoreCore at the 4.39 seal."""

import errno
import json
import sys
import tempfile
import unittest
from collections.abc import Callable
from pathlib import Path
from typing import NoReturn
from unittest import mock

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))

import frostline_users as U  # noqa: E402


def refusing(why: str) -> Callable[..., NoReturn]:
    def call(
        action: str, kind: str, name: str | None = None, owner: str | None = None
    ) -> NoReturn:
        if "unknown command _owner" in why:
            raise U._PreStoreCore(errno.ENOSYS, why)
        raise U.OwnerStoreError(
            errno.EIO, f"the ownership store refused {action} {kind}: {why}"
        )

    return call


class OlderCore(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.dev = Path(self.tmp.name) / "devices" / "d1"
        self.dev.mkdir(parents=True)
        self.addCleanup(self.tmp.cleanup)
        p = mock.patch.object(U, "multi_user", return_value=True)
        p.start()
        self.addCleanup(p.stop)

    def test_claim_then_read_keep_owner_json_on_a_pre_store_core(self) -> None:
        with mock.patch.object(U, "owner_call", refusing("unknown command _owner")):
            self.assertIsNone(U.read_owner(self.dev))
            U.claim(self.dev, "alice")
            self.assertEqual(
                json.loads((self.dev / "owner.json").read_text()), {"owner": "alice"}
            )
            self.assertEqual(U.read_owner(self.dev), "alice")

    def test_any_other_refusal_still_fails_closed(self) -> None:
        (self.dev / "owner.json").write_text(json.dumps({"owner": "alice"}))
        with mock.patch.object(U, "owner_call", refusing("store busy")):
            with self.assertRaises(U.OwnerStoreError):
                U.read_owner(self.dev)
            with self.assertRaises(U.OwnerStoreError):
                U.claim(self.dev, "bob")

    def test_the_wire_answer_of_an_older_core_is_recognised(self) -> None:
        frame = {"t": "exit", "code": 2, "error": {"message": "unknown command _owner"}}
        conn = mock.MagicMock()
        conn.__enter__.return_value = conn
        with (
            mock.patch("socket.socket", return_value=conn),
            mock.patch.object(U, "_read_frame", return_value=frame),
        ):
            with self.assertRaises(U._PreStoreCore):
                U.owner_call("get", "device", "d1")


if __name__ == "__main__":
    unittest.main()
