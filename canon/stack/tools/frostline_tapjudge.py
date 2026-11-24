"""dj-field B10/B16 (DJ field report 2026-11-23): judging whether a tap worked.

In DJ's parity pass 6 of about 45 input steps were reported failed although they worked, and each one stopped a `do` sequence:
- tap-label "Message DJ" was "covered": the touch went to the RCTUITextView that holds the label (its placeholder), the same
  field, and the keyboard came up (MEASURED in the run's agent-calls: receiver frame [32,799,313,38] holds the label's
  [32,807,313,22], its text "Message DJ Message DJ" holds "Message DJ").
- raw taps were "not-hittable" although the screen and the tree changed (MEASURED: tap 201 200, screen_changed and
  tree_changed true, target_hittable false).
- taps on animating targets were "no-effect": the moving tiles are left out of the screen comparison, so a change that lands
  where something moves is not seen while it moves (INFERRED from target_animating true on each).
"""

from __future__ import annotations

from collections.abc import Callable, Collection
from typing import Any, Protocol

FRAME_TOLERANCE = 2.0
AFTER_ANIMATION_S = 3.0


def own_field(receiver: dict[str, Any] | None, node: dict[str, Any]) -> bool:
    """the view that takes the touch is the element that holds this label (an input's placeholder or title inside its own
    field): its frame contains the label's frame and its text is the label, possibly repeated"""
    if not receiver or not node:
        return False
    if not str(receiver.get("cls", "")).endswith(
        ("TextField", "TextView", "SearchField")
    ):
        return False
    rf, nf = (
        receiver.get("frame") or receiver.get("f"),
        node.get("f") or node.get("frame"),
    )
    label = str(node.get("label") or node.get("text") or "").strip()
    field_label = str(receiver.get("label") or receiver.get("text") or "").strip()
    if not (rf and nf and label) or field_label not in (label, f"{label} {label}"):
        return False
    t = FRAME_TOLERANCE
    return (
        rf[0] - t <= nf[0]
        and rf[1] - t <= nf[1]
        and nf[0] + nf[2] <= rf[0] + rf[2] + t
        and nf[1] + nf[3] <= rf[1] + rf[3] + t
    )


class Settling(Protocol):
    """what the rejudge reads of frostline.Settle"""

    @property
    def base(self) -> list | int | None: ...

    @property
    def sig(self) -> object: ...

    def tiles(self) -> list | int | None: ...

    def tree(self) -> tuple: ...


def rejudge_after_animation(
    fin: Settling,
    effect: dict[str, Any],
    watch: Callable[[float], dict],
    tree_sig: Callable,
    ignore: Collection[int] = (),
) -> bool:
    """the effect of a tap whose target was animating, judged once the screen is still: the screen outside the tiles that
    were moving (IGNORE: a carousel that settles on its next slide is not the tap's effect) against the frame before the tap,
    and a fresh tree (a pill, toast or tray the tap made shows there). Updates EFFECT and returns whether the action still
    shows no effect. A screen that keeps moving is reported as unjudged (not as no effect)."""
    w = watch(AFTER_ANIMATION_S)
    if not w.get("settled"):
        effect["unjudged"] = (
            "the target kept animating; the effect could not be judged from the screen"
        )
        return False
    after = fin.tiles()
    base = fin.base
    if isinstance(base, list) and isinstance(after, list):
        screen = any(
            a != b
            for i, (a, b) in enumerate(zip(base, after, strict=False))
            if i not in ignore
        )
    else:  # an activity count (no pixels: FROSTLINE_SETTLE_PIXELS=0, or a frame that was not answered): the watch's own verdict
        screen = bool(w.get("changed"))
    tree = None
    if fin.sig is not None:
        try:
            tree = tree_sig(fin.tree()[1]) != fin.sig
        except Exception:  # noqa: BLE001 - a tree read that fails leaves the tree verdict open
            tree = None
    effect.update(
        screen_changed=bool(screen) or effect.get("screen_changed"),
        judged_after_animation=True,
    )
    if tree is not None:
        effect["tree_changed"] = tree or bool(effect.get("tree_changed"))
    return not effect["screen_changed"] and not effect.get("tree_changed")
