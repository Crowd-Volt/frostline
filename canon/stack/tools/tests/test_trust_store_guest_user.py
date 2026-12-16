"""kit-cut 12-16: the device user trust store has a row for the user a device's processes run as.

D355 (#2921) runs a device's processes as the simulator's user, darlingserver's DTAPE_GUEST_UID (501), and trustd queries the user
domain as that user. A store seeded only for uid 0 and the Linux uid trusted no `frostline device trust` root (MEASURED lab 5, kit
4.38.42: every lab-CA fixture handshake ended in "certificate unknown"; the board lost icecubes, mastodon, bluesky and wikipedia).
uid 0 stays for a device that keeps root (variant guestroot, /etc/frostline/guest-ids). The guest uid is read from the darlingserver
patch, so a change there that this module does not follow fails here.
Run: python3 -m unittest canon/stack/tools/tests/test_trust_store_guest_user.py"""

from __future__ import annotations

import base64
import json
import re
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parent.parent
CANON = TOOLS.parent.parent
sys.path.insert(0, str(TOOLS))
sys.dont_write_bytecode = True
import trust_roots as TR  # noqa: E402

CASES = TOOLS / "tests" / "trust_subjects" / "cases.json"


def darlingserver_guest_uid() -> int:
    """the uid darlingserver gives a device's first process (D355's DTAPE_GUEST_UID), from the patch series"""
    found = {
        int(m.group(1))
        for p in sorted((CANON / "darling" / "series").glob("*.patch"))
        for m in re.finditer(
            r"#define DTAPE_GUEST_UID (\d+)", p.read_text(errors="replace")
        )
    }
    if len(found) != 1:
        raise AssertionError(
            f"expected one DTAPE_GUEST_UID in canon/darling/series, found {sorted(found)!r}"
        )
    return found.pop()


def seeded_uuids(roots: list[bytes]) -> dict[bytes, set[bytes]]:
    """{certificate sha256: the uuids of its rows} in the store seed_store builds for ROOTS"""
    with tempfile.TemporaryDirectory(prefix="fl-trust-guest-") as tmp:
        roots_dir = Path(tmp) / "roots"
        for der in roots:
            TR.add(roots_dir, der)
        built = TR.seed_store(roots_dir)
        assert built is not None
        store = Path(tmp) / "TrustStore.sqlite3"
        store.write_bytes(built[0])
        db = sqlite3.connect(store)
        try:
            out: dict[bytes, set[bytes]] = {}
            for sha, uuid in db.execute("SELECT sha256, uuid FROM tsettings"):
                out.setdefault(bytes(sha), set()).add(bytes(uuid))
            return out
        finally:
            db.close()


class GuestUserRows(unittest.TestCase):
    def test_every_root_has_a_row_for_the_guest_user_and_for_root(self) -> None:
        cases = json.loads(CASES.read_text())[:3]
        rows = seeded_uuids([base64.b64decode(c["der"]) for c in cases])
        self.assertEqual(len(rows), len(cases))
        guest = darlingserver_guest_uid()
        for sha, uuids in rows.items():
            self.assertIn(
                TR.user_uuid(guest),
                uuids,
                f"no row for the guest user {guest} ({sha.hex()[:16]})",
            )
            self.assertIn(
                TR.user_uuid(0),
                uuids,
                "no row for uid 0, which guestroot devices run as",
            )

    def test_the_module_follows_darlingserver(self) -> None:
        self.assertEqual(TR.USER_UIDS, (darlingserver_guest_uid(), 0))

    def test_the_uuid_is_membership_compatibility_form(self) -> None:
        self.assertEqual(TR.user_uuid(501).hex(), "ffffeeeeddddccccbbbbaaaa000001f5")


if __name__ == "__main__":
    unittest.main()
