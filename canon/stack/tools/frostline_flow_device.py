"""Maestro's steps that change the phone around the app: where it is, how it is held, light or dark, the keyboard, the clipboard, permissions,
and the steps that type something made up. Each is a `frostline device` verb or a typed text; frostline_core runs them."""

import re
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import random

WORDS = {"label", "optional"}
MADE_UP = (
    "Text",
    "Number",
    "Email",
    "PersonName",
    "CityName",
    "CountryName",
    "ColorName",
)
# command: the keys it takes
KEYS: dict[str, set[str]] = {
    "hideKeyboard": WORDS,
    "setOrientation": {"orientation"} | WORDS,
    "setLocation": {"latitude", "longitude"} | WORDS,
    "travel": {"points", "speed"} | WORDS,
    "setDarkMode": {"value"} | WORDS,
    "toggleDarkMode": WORDS,
    "assertDarkMode": WORDS,
    "assertLightMode": WORDS,
    "setClipboard": {"text"} | WORDS,
    "setPermissions": {"appId", "permissions"} | WORDS,
    **{
        f"inputRandom{kind}": ({"length"} | WORDS if n < 2 else WORDS)
        for n, kind in enumerate(MADE_UP)
    },
}
NO_ARGUMENT = {
    "hideKeyboard",
    "toggleDarkMode",
    "assertDarkMode",
    "assertLightMode",
    *(f"inputRandom{kind}" for kind in MADE_UP),
}
LOOKS = ("assertDarkMode", "assertLightMode", "setClipboard")  # they move nothing
# the one value of a command that is written without a map
ALONE = {
    "setOrientation": "orientation",
    "setDarkMode": "value",
    "setClipboard": "text",
}
ORIENTATIONS = {
    "portrait": "portrait",
    "landscapeleft": "landscape-left",
    "landscaperight": "landscape-right",
    "upsidedown": "upside-down",
}
STYLES = {
    "enabled": "dark",
    "disabled": "light",
}
SPEED = 4.0  # metres a second, Maestro's own
POINTS_MAX = 100  # one `device location route`

FIRST = ("Ada", "Ben", "Clara", "David", "Elena", "Farid", "Grace", "Hugo")
LAST = ("Abbott", "Berger", "Castro", "Dahl", "Evans", "Fischer", "Garcia", "Holm")
CITIES = ("Bergen", "Cusco", "Dakar", "Graz", "Kyoto", "Leeds", "Osaka", "Porto")
COUNTRIES = ("Austria", "Brazil", "Canada", "Ghana", "India", "Japan", "Norway", "Peru")
COLORS = ("black", "blue", "green", "orange", "purple", "red", "white", "yellow")


def as_map(cmd: str, arg: object) -> dict[str, Any]:
    """ARG of CMD as a map, also where the flow writes its one value alone"""
    if isinstance(arg, dict):
        return arg
    return {} if arg is None or cmd not in ALONE else {ALONE[cmd]: arg}


def coordinate(value: object, most: int) -> str:
    """VALUE as a latitude (MOST 90) or longitude (180); raises ValueError"""
    try:
        number = float(str(value))
    except ValueError:
        number = float("nan")
    if not -most <= number <= most:
        raise ValueError(
            f"{'latitude' if most == 90 else 'longitude'} is a number from -{most} to {most}, not {value!r}"
        )
    return str(value).strip()


def place(latitude: object, longitude: object) -> str:
    """the point as `device location` takes it"""
    return f"{coordinate(latitude, 90)},{coordinate(longitude, 180)}"


def route(a: dict[str, Any]) -> tuple[list[str], float]:
    """the points of `travel` and its speed"""
    points = a.get("points")
    if not isinstance(points, list) or not 2 <= len(points) <= POINTS_MAX:
        raise ValueError(f'points is a list of 2 to {POINTS_MAX} "latitude,longitude"')
    out = []
    for point in points:
        two = str(point).split(",")
        if len(two) != 2:
            raise ValueError(f'a point is "latitude,longitude", not {point!r}')
        out.append(place(*two))
    try:
        speed = float(SPEED if a.get("speed") is None else a["speed"])
    except (TypeError, ValueError):
        speed = 0.0
    if not 0 < speed < float("inf"):
        raise ValueError(
            f"speed is a number of metres a second above 0, not {a['speed']!r}"
        )
    return out, speed


def orientation(value: object) -> str:
    """the word of `device rotate` for Maestro's LANDSCAPE_LEFT, landscapeLeft or landscape left"""
    word = ORIENTATIONS.get(re.sub(r"[\s_-]", "", str(value)).lower())
    if word is None:
        raise ValueError(
            f"takes PORTRAIT, LANDSCAPE_LEFT, LANDSCAPE_RIGHT or UPSIDE_DOWN, not {value!r}"
        )
    return word


def style(value: object) -> str:
    word = STYLES.get(str(value).lower())
    if word is None:
        raise ValueError(f"takes enabled or disabled, not {value!r}")
    return word


def length(a: dict[str, Any]) -> int:
    """how many characters a made-up text has: 8 without a word, as in Maestro"""
    try:
        n = int(8 if a.get("length") is None else a["length"])
    except (TypeError, ValueError):
        raise ValueError(f"length is a whole number, not {a['length']!r}") from None
    if n > 1000:
        raise ValueError(f"length is at most 1000, not {n}")
    return n if n > 0 else 8


def check(
    cmd: str, arg: object, app_id: str | None, permissions: Callable[..., object]
) -> None:
    """refuse what CMD cannot do with ARG, before the flow runs; raises ValueError. A value with ${...} is checked when it is known"""
    a = as_map(cmd, arg)
    if arg is not None and not isinstance(arg, dict) and cmd not in ALONE:
        raise ValueError(f"takes no single value, got {arg!r}")
    if needs := KEYS[cmd] - WORDS - {"speed", "length", "appId"} - set(a):
        raise ValueError(f"needs {' and '.join(sorted(needs))}")
    if "${" in str(arg):
        return
    if cmd == "setLocation":
        place(a["latitude"], a["longitude"])
    elif cmd == "travel":
        route(a)
    elif cmd == "setOrientation":
        orientation(a["orientation"])
    elif cmd == "setDarkMode":
        style(a["value"])
    elif cmd == "setPermissions":
        if a.get("appId", app_id) != app_id:
            raise ValueError(f"appId {a['appId']!r}: one app per session ({app_id})")
        permissions(a["permissions"])
    elif cmd.startswith("inputRandom"):
        length(a)


def made_up(cmd: str, a: dict[str, Any], pick: "random.Random | None" = None) -> str:
    """the text that inputRandom... types. An address ends on example.com, which belongs to nobody"""
    import random  # every command reads this file, few make up a text

    r, kind = pick or random.SystemRandom(), cmd.removeprefix("inputRandom")
    if kind == "Number":  # no 0 at the front: a number field would drop it
        return r.choice("123456789") + "".join(
            r.choice("0123456789") for _ in range(length(a) - 1)
        )
    if kind == "Text":
        return "".join(
            r.choice("abcdefghijklmnopqrstuvwxyz0123456789") for _ in range(length(a))
        )
    if kind == "Email":
        return f"{r.choice(FIRST)}.{r.choice(LAST)}{r.randrange(10000):04d}@example.com".lower()
    if kind == "PersonName":
        return f"{r.choice(FIRST)} {r.choice(LAST)}"
    return r.choice(
        {"CityName": CITIES, "CountryName": COUNTRIES, "ColorName": COLORS}[kind]
    )


def verb(cmd: str, a: dict[str, Any]) -> list[str]:
    """the words of the `frostline` command that CMD is; raises ValueError for a value that was not known before the flow ran"""
    if cmd == "hideKeyboard":
        return ["key", "dismiss", "--json"]
    if cmd == "setOrientation":
        return ["device", "rotate", orientation(a["orientation"]), "--json"]
    if cmd == "setDarkMode":
        return ["device", "appearance", style(a["value"]), "--json"]
    if cmd == "setLocation":  # -- : a southern latitude begins with a minus
        return [
            "device",
            "location",
            "set",
            "--json",
            "--",
            place(a["latitude"], a["longitude"]),
        ]
    points, speed = route(a)
    return [  # the option first: behind `route` it ends the list of words that are no options, and the points would not be read
        "device",
        "location",
        "--speed",
        f"{speed:g}",
        "route",
        "--json",
        "--",
        " ".join(points),
    ]
