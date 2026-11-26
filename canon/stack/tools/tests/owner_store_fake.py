"""An in-memory frostline-core ownership store for tests (REVIEW-1660 finding 4: owners live only in the core's store).

    with owner_store() as owners:
        owners.claim(devdir, 'bob')        # what an `up` records
        U.read_owner(devdir)               # 'bob'

It replaces frostline_users.owner_call, the one client of the core's _owner verb, for the duration of the block."""

import contextlib
import re
from collections.abc import Generator
from pathlib import Path
from typing import Any
from unittest import mock

import frostline_users as U


class FakeOwners:
    def __init__(self) -> None:
        self.rows = {}
        self.calls = []
        self.fail = False

    def call(
        self, action: str, kind: str, name: str | None = None, owner: str | None = None
    ) -> dict[str, Any]:
        self.calls.append((action, kind, name, owner))
        if self.fail:
            raise U.OwnerStoreError(
                5, "the ownership store (frostline-core) did not answer: test"
            )
        if kind not in ("device", "run"):
            raise U.OwnerStoreError(5, f"the ownership store refused {action} {kind}")
        if action == "get":
            return {"owner": self.rows.get((kind, name))}
        if action == "set":
            if not owner or not re.fullmatch(U.OWNER_RE, owner):
                raise U.OwnerStoreError(5, f"the ownership store refused set {kind}")
            self.rows[(kind, name)] = owner
            return {}
        if action == "clear":
            self.rows.pop((kind, name), None)
            return {}
        if action == "list":
            return {"owners": {n: o for (k, n), o in self.rows.items() if k == kind}}
        raise U.OwnerStoreError(5, f"the ownership store refused {action}")

    def claim(self, directory: str | Path, owner: str) -> None:
        kind = U._owner_kind(Path(directory))
        assert kind is not None, directory
        self.rows[kind] = owner

    def owner(self, directory: str | Path) -> str | None:
        return self.rows.get(U._owner_kind(Path(directory)))


@contextlib.contextmanager
def owner_store(
    owners: FakeOwners | None = None, multi: bool = True
) -> Generator[FakeOwners]:
    """multi=True also makes frostline_users.multi_user() true (read_owner/owners see nothing on a single-user box)"""
    owners = owners or FakeOwners()
    with (
        mock.patch.object(U, "owner_call", owners.call),
        mock.patch.object(U, "multi_user", lambda: multi),
    ):
        yield owners
