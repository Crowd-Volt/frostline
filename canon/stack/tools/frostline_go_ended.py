"""Why an app with a library written in Go ended at its start, when the phone could not give that library its thread data.

Go reads the address of a thread's own data from a register that Linux leaves empty. The guard in every app (guards/go_tls.c) changes
these reads before Go starts. It leaves a library alone whose layout it does not know, as that of a Go newer than this kit, and one that is
opened only later; then Go ends the app at its first step. The guard says so in the phone's log and nowhere else.

frostline_core._how_app_ended keeps the answer in the record of the end (app_exit, `go_refused`), and frostline_runs.app_ended says it.
"""

import re

# the guard's line: the library, and why it was left as it is. The app can write such a line too, so its words are taken from here and not
# from there, and it counts only when the app ended inside that very library
REFUSED = re.compile(
    r"^MEASURED frostline-gotls refused ([^\n:]{1,200}): ([^\n]{1,300})$", re.M
)
LATE = "late image"

NEWER = "{} is written in Go, and this kit does not know how it was built: most likely by a Go that is newer than the kit"
NEWER_HINT = (
    "update Frostline, or build that library with Go 1.27. If this is the newest kit, please report it with the line that "
    "`frostline logs --native --grep gotls` shows"
)
LATER = "{} is written in Go, and the app opened it only after its start: Frostline can prepare a Go library only when the app is linked with it"
LATER_HINT = "link the app with that library (in Xcode: Frameworks, Libraries, and Embedded Content) instead of opening it with dlopen, and build it again"


def reason(log: str, fault_at: str | None) -> dict[str, str] | None:
    """{why, hint} when the app ended in a Go library that the guard had left alone, else None. LOG: the phone's log. FAULT_AT: where the
    app ended, as the record has it (`at NAME+0x1f`)."""
    from frostline_runs import program_name

    for name, why in REFUSED.findall(log):
        shown = program_name(name)
        if fault_at and re.fullmatch(
            rf"(?:at|in a call from) {re.escape(shown)}\+0x[0-9a-f]+", fault_at
        ):
            words, hint = (LATER, LATER_HINT) if LATE in why else (NEWER, NEWER_HINT)
            return {"why": words.format(shown), "hint": hint}
    return None
