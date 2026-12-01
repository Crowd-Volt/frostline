"""A CLI tree run directly by a person on a team box, against the test's real frostline-core `_owner` handler.

argv: MODE (admin | restricted | member) SCRATCH. The test (owner_store_test.go) decides who is in frostline-admin; this side runs the
real `up` staging step that records the direct caller as run owner (up_effects.stage_launch) and the ownership reads
`look` and `down` gate on. Nothing between frostline_users and the core is faked."""
import contextlib
import os
import sys
from pathlib import Path
from unittest.mock import patch

sys.argv, (mode, scratch) = ["frostline"], sys.argv[1:]
import frostline_core as core  # noqa: E402
from frostline_commands import up_effects  # noqa: E402

users = core.USERS
users.CORE_SOCKET = os.environ["TEST_CORE_SOCKET"]
me, service = users.read_actor()
assert me and not service, (me, service)
runs = Path(scratch) / "runs"
runs.mkdir()
run = runs / "lab-run"


class Staged(Exception):
    """the claim is recorded: the rest of `up` needs a runtime this test does not have"""


def stop(*_args):
    raise Staged


def refused(call, why):
    """CALL is refused by the core in words containing WHY; it never answers."""
    try:
        answer = call()
    except users.OwnerStoreError as e:
        assert why in str(e), e
    else:
        raise AssertionError(f"a call that should be refused answered {answer!r}")


HANDLER = "_owner is for the Frostline service and frostline-admin only"
if mode == "restricted":
    # each marker of an origin that is no person's own shell, as the CLI's real _owner calls declare it
    for marker, why in (("FROSTLINE_SERVE_CHILD", HANDLER), ("FROSTLINE_MCP_CHILD", HANDLER),
                        ("FROSTLINE_MCP_RUN_AUTH", HANDLER), ("SSH_ORIGINAL_COMMAND", HANDLER),
                        ("FROSTLINE_RUN_ID", "a code-mode run reaches only a device its member owns")):
        with patch.dict(os.environ, {marker: "1"}), patch.object(users, "multi_user", return_value=True):
            refused(lambda: users.claim(run, me), why)
            refused(lambda: users.read_owner(run), why)
            refused(lambda: users.owners("run"), why)
    sys.exit(0)


with contextlib.ExitStack() as stack:
    # a team box (frostline-users exists); a tree that is not installed, run without sudo: no caller, not MULTI
    stack.enter_context(patch.object(users, "multi_user", return_value=True))
    for name, value in (("RUNS", runs), ("INSTALLED", False), ("MULTI", False), ("CALLER", None),
                        ("_launch_secrets", lambda *_a: (None, None)), ("session_lifetime", stop)):
        stack.enter_context(patch.object(core, name, value))
    args = core.parser().parse_args(["up", "Inert", "--name", run.name])
    up_effects.plan.apply_defaults(args)  # configure_launch's, which this staging step comes after
    intent = up_effects.LaunchIntent(None, None, None, 0, 0, None, {}, {})
    reservation = up_effects.Reservation(-1, None, 0, None, None, None, None)
    try:
        up_effects.stage_launch(args, core.CommandHost(vars(core)), intent, reservation)
    except Staged:
        assert mode == "admin", "a member's direct up recorded an owner"
    except users.OwnerStoreError as e:
        assert mode == "member", e
        assert HANDLER in str(e), e
    else:
        raise AssertionError("staging did not stop")

if mode == "admin":
    # the CLI marks itself and its children; those markers are no origin, so its own calls still go through
    assert users.GATE_ENV in os.environ
    with patch.dict(os.environ, {"FROSTLINE_JOURNAL_VIA": "cli"}), patch.object(users, "multi_user", return_value=True):
        assert users.read_owner(run) == me
        assert users.owners("run") == {run.name: me, "their-run": "flb-someone-else"}
        assert users.read_denial(runs.parent, None, {"run": str(run)}) is None
        users.claim(run, me)  # already theirs
        # another account's name is not the admin's to record, nor is another account's run, nor any device
        refused(lambda: users.claim(run, "flb-someone-else"), "their own account")
        refused(lambda: users.claim(runs / "their-run", me), "owned by another account")
        refused(lambda: users.claim(runs.parent / "devices" / "d9", me), "run only, never of a device")
        assert users.read_owner(run) == me
        assert users.read_owner(runs / "their-run") == "flb-someone-else"
else:
    with patch.object(users, "multi_user", return_value=True):
        # refused reads raise; they never answer "no owner"
        for read in (lambda: users.read_owner(run), lambda: users.owners("run")):
            refused(read, HANDLER)
