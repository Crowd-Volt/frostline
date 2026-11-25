"""Measure service CLI startup through the first instruction of a handler."""

import os
import subprocess
import time

COMMANDS = {
    "screenshot": (("screenshot",), "frostline_commands.observation", "screenshot"),
    "tap": (("tap", "1", "1"), "frostline_commands.tap", "run"),
    "look": (("look",), "frostline_commands.observation", "run_session_look"),
    "version": (("version",), "frostline_core", "kit_version"),
}
PROGRAM = """
import os
import sys
import time

entry, module, handler, *argv = sys.argv[1:]
sys.argv = [entry, *argv]
sys.path.insert(0, entry.rpartition('/')[0])

def at_handler(frame, event, arg):
    if event == 'call' and frame.f_code.co_name == handler and frame.f_globals.get('__name__') == module:
        reached = time.monotonic_ns()
        sys.setprofile(None)
        print(reached, *sorted(sys.modules), flush=True)
        os._exit(0)

import frostline
sys.setprofile(at_handler)
if handler == "run_session_look":
    frostline.main(session_limit=5)
else:
    frostline.main()
"""


def sample(
    python: str,
    entry: str,
    command: str,
    env: dict[str, str],
    *,
    flags: tuple[str, ...] = (),
) -> tuple[float, set[str]]:
    args, module, handler = COMMANDS[command]
    started = time.monotonic_ns()
    child = subprocess.run(
        [python, *flags, "-P", "-c", PROGRAM, entry, module, handler, *args],
        env=env,
        capture_output=True,
        text=True,
        timeout=5,
    )
    child.check_returncode()
    reached, *modules = child.stdout.split()
    return (int(reached) - started) / 1e6, set(modules)


def environment(state: str) -> dict[str, str]:
    # An empty state root keeps the probe independent from live devices.
    env = {k: v for k, v in os.environ.items() if not k.startswith("FROSTLINE_")}
    env.pop("SUDO_USER", None)
    return dict(
        env, FROSTLINE_HOME=state, FROSTLINE_STATE=state, FROSTLINE_OUTPUT="json"
    )
