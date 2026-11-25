"""frostline doctor --host: the service's own group must hold no person (review of #1447, e4e03a5f)."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import frostline_hostcheck as HC  # noqa: E402

Accounts = list[tuple[str, int]]
Groups = dict[int, tuple[str, list[str]]]


def users(*rows: tuple[str, int]) -> Accounts:
    return list(rows)


def groups(*rows: tuple[int, str, list[str]]) -> Groups:
    return {gid: (name, members) for gid, name, members in rows}


class ServiceGroupCheck(unittest.TestCase):
    def check(self, pw: Accounts, gr: Groups) -> dict:
        return HC.service_group_check("frostline", pw, gr)

    def test_a_group_with_only_the_service_is_fine(self) -> None:
        r = self.check(
            users(("frostline", 900), ("ana", 1001)),
            groups((900, "frostline", ["frostline"])),
        )
        self.assertEqual((r["name"], r["status"]), ("service group", "ok"))

    def test_a_listed_member_is_a_warning_that_names_them_and_the_fix(self) -> None:
        r = self.check(
            users(("frostline", 900), ("ana", 1001)),
            groups((900, "frostline", ["frostline", "ana"])),
        )
        self.assertEqual(r["status"], "warn")
        self.assertIn("ana", r["saw"])
        self.assertIn("gpasswd -d NAME frostline", r["fix"])

    def test_an_account_whose_primary_group_it_is_counts(self) -> None:
        r = self.check(
            users(("frostline", 900), ("bob", 900)), groups((900, "frostline", []))
        )
        self.assertEqual(r["status"], "warn")
        self.assertIn("bob", r["saw"])

    def test_several_people_are_all_named_and_the_service_is_not(self) -> None:
        r = self.check(
            users(("frostline", 900), ("bob", 900), ("ana", 1001)),
            groups((900, "frostline", ["frostline", "ana"])),
        )
        self.assertIn("ana, bob", r["saw"])
        self.assertNotIn("frostline,", r["saw"].split("also holds")[1])

    def test_no_service_account_is_not_a_failure(self) -> None:
        r = self.check(users(("ana", 1001)), groups())
        self.assertEqual(r["status"], "ok")

    def test_the_row_replaces_the_one_of_the_same_name_and_sets_the_verdict(
        self,
    ) -> None:
        r = {
            "checks": [
                {"name": "service group", "status": "ok"},
                {"name": "arch", "status": "ok"},
            ],
            "ok": True,
            "status": "ok",
        }
        row = self.check(
            users(("frostline", 900), ("ana", 900)), groups((900, "frostline", []))
        )
        HC.merge_check(r, row)
        self.assertEqual([c["name"] for c in r["checks"]].count("service group"), 1)
        self.assertEqual((r["ok"], r["status"]), (True, "warn"))


if __name__ == "__main__":
    unittest.main()
