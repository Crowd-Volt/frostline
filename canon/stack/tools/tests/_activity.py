"""active-density r7 test helper: the activity record (FRAMES/display.present + 192) as frostline_demand reads it.

Signal-only waits (settle, expect, wait-stable, back, tree waits) read this record and never pixels. Tests feed it either as
dicts (a `read` callable: frostline_demand.activity's return value, None = no record) or as a display.present file."""

import struct
import sys
from collections.abc import Callable, Hashable
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import frostline_demand as DEMAND  # noqa: E402

type Box = tuple[int, int, int, int]
type Record = dict[str, Any]

W, H = 402, 874
FULL: Box = (0, 0, W, H)
CONTENT: Box = (0, 200, W, 400)  # a change in the app's content (below the status rows)
STATUS: Box = (300, 10, 60, 30)  # the status bar clock
CARET: Box = (85, 497, 2, 24)  # a text caret blink
PRESENT_HEAD = struct.Struct("<IIQQQddIIII")


def record(
    count: int, ns: int = 0, box: Box = CONTENT, served: int = 0, rasterized: int = 0
) -> Record:
    return {
        "count": count,
        "ns": ns,
        "box": tuple(box),
        "served": served,
        "rasterized": rasterized,
    }


def present_bytes(
    count: int = 1,
    ns: int = 1,
    box: Box = CONTENT,
    *,
    seq: int = 2,
    magic: int = DEMAND.ACT_MAGIC,
    version: int = 1,
    served: int = 0,
    present_count: int = 1,
    activity: bool = True,
) -> bytes:
    """a 256-byte display.present: the present record at 0 and (activity=True) the activity record at 192"""
    page = bytearray(256)
    head = PRESENT_HEAD.pack(0x52504C46, 1, 2, present_count, 1, 0, 0, W, H, 1, 0)
    page[: len(head)] = head
    if activity:
        end = DEMAND.ACT_OFFSET + DEMAND.ACT.size
        page[DEMAND.ACT_OFFSET : end] = DEMAND.ACT.pack(
            magic, version, seq, count, ns, *box, served, 0, 0
        )
    return bytes(page)


def write_present(frames: str | Path, **kw: Any) -> None:  # noqa: ANN401 - present_bytes' keywords
    (Path(frames) / "display.present").write_bytes(present_bytes(**kw))


class Timeline:
    """read() follows a script over a clock: at(t) -> (state, change_s) or (state, change_s, box); a new state is one more
    update. state None is a gap (no record)."""

    def __init__(self, clock: Any, at: Callable[[float], tuple[Any, ...]]) -> None:  # noqa: ANN401 - any fake clock
        self.clock, self.at = clock, at
        self.count, self.state, self.ns, self.box = 1, None, 0, CONTENT
        self.started = False

    def read(self) -> Record | None:
        got = self.at(
            self.clock.t if hasattr(self.clock, "t") else self.clock.monotonic()
        )
        state, when, box = (*tuple(got), None, None)[:3]
        if state is None:
            return None
        if not self.started:
            self.started, self.state = True, state
            if when is not None:
                self.ns = int(when * 1e9)
        elif state != self.state:
            self.count += 1
            self.state = state
            self.ns = int(when * 1e9) if when is not None else self.ns
            self.box = tuple(box) if box else CONTENT
        return record(self.count, self.ns, self.box)


class Sequence:
    """read() pops the next screen state from a list (the last one stays): a state different from the previous one is one more
    prepared CA update. A state is a hashable label, (label, box) for a damage box, or None (no record at that read)."""

    def __init__(self, states: list[Hashable], box: Box = CONTENT, ns: int = 0) -> None:
        self.states = list(states)
        self.cur: Hashable = self.states[0] if self.states else "still"
        self.count, self.ns, self.default_box = 1, ns, tuple(box)
        self.box, self.prev, self.reads = tuple(box), self.cur, 0

    @staticmethod
    def _split(state: Hashable, default: Box) -> tuple[Hashable, Box]:
        if isinstance(state, tuple) and len(state) == 2 and isinstance(state[1], tuple):
            return state[0], state[1]
        return state, default

    def read(self, *_: object) -> Record | None:
        self.reads += 1
        if self.states:
            self.cur = self.states.pop(0)
        if self.cur is None:
            return None
        label, box = self._split(self.cur, self.default_box)
        if (
            self.prev is not None
            and label != self._split(self.prev, self.default_box)[0]
        ):
            self.count += 1
            self.box = tuple(box)
        self.prev = self.cur
        return record(self.count, self.ns, self.box)
