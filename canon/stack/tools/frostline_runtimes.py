"""The default iOS runtime, for the tools, from the runtime descriptors (iOS-version-as-data).

The tools used to spell the default runtime as literals (its setup key and its 'iOS <version> (<build>)' label). They ask this
module instead; it reads canon/stack/runtimes (checkout) or stack/runtimes (kit), the folder next to this one, through
the one loader there (runtime_descriptor.py), so the CLI, setup and the launch inputs apply one set of catalog rules. Setup keys fail loudly when the descriptors are missing; display text
falls back to a plain 'iOS' so a broken install still prints its doctor and home screens.
"""

import hashlib
import importlib.util
import json
from functools import cache
from pathlib import Path
from types import ModuleType

HERE = Path(__file__).resolve().parent
DESCRIPTORS = HERE.parent / "runtimes"


@cache
def loader() -> ModuleType:
    """canon/stack/runtimes/runtime_descriptor.py as a module (raises SystemExit naming the folder when absent)."""
    p = DESCRIPTORS / "runtime_descriptor.py"
    if not p.is_file():
        raise SystemExit(
            f"frostline: the runtime descriptors are missing ({DESCRIPTORS}); reinstall the kit"
        )
    spec = importlib.util.spec_from_file_location("frostline_runtime_descriptor", p)
    if spec is None or spec.loader is None:
        raise SystemExit(f"frostline: cannot load the runtime catalog reader at {p}")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


@cache
def default_descriptor() -> dict:
    """The default descriptor of the checked catalog: the same fail-closed rules as frostline setup and the launch inputs
    (one complete default, schema 2, unique builds and pins; review of #1255 R1). Loaded only when a caller needs it."""
    rd = loader()
    try:
        return rd.load_descriptor()
    except rd.DescriptorError as e:
        raise SystemExit(f"frostline: {e}") from e


def default_setup_key() -> str:
    """The cache/state directory name of the default runtime (its descriptor's runtime.cache_key)."""
    return default_descriptor()["runtime"]["cache_key"]


def catalog_error() -> str | None:
    """None, or the reason the runtime catalog cannot be used (for doctor: an explicit diagnosis, not a crash)."""
    try:
        default_descriptor()
        return None
    except SystemExit as e:
        return str(e)


def default_version(fallback: str = "?") -> str:
    try:
        return default_descriptor()["runtime"]["version"]
    except SystemExit:  # display only: never take a doctor or home screen down
        return fallback


def default_label(fallback: str = "iOS") -> str:
    """'<platform> <version> (<build>)' of the default runtime."""
    try:
        rt = default_descriptor()["runtime"]
        return f"{rt['platform']} {rt['version']} ({rt['build']})"
    except SystemExit as e:
        return f"{fallback} (runtime catalog error: {str(e)[:300]})"


OWN_LIST_TREE = "additions-glass"  # the default's tree that a launch takes; every additions tree of it holds the same files of ours


def own_lists(d: dict, kit: Path) -> dict[str, dict]:
    """The launch-input layouts of opt-in runtime D (its descriptor) that nobody has to write down: {tree: layout}, or {}.

    A runtime whose descriptor pins its font (pins.font) brings every file of Apple's itself. It needs from this kit only
    Frostline's own files, and those are the ones the default runtime's list has: so its two lists are made from that list
    and from the descriptor, here, for the derive and for the launch alike. They name two files of the runtime (the font
    and the libobjc trampolines), each by the descriptor's pin. A kit that ships a folder derive/runtimes/KEY uses that."""
    pins = d.get("pins") or {}
    if (
        d.get("default")
        or not pins.get("font")
        or (kit / "derive/runtimes" / d["runtime"]["cache_key"]).is_dir()
    ):
        return {}
    font, tramp = pins["font"], pins["additions"]["trampolines"]
    build, version = d["runtime"]["build"], d["runtime"]["version"]
    chain = (
        "source_full_receipt_sha256",
        "source_full_manifest_sha256",
        "trampolines_receipt_sha256",
    )
    record = {"runtime_version": version, "runtime_build": build} | {
        k: pins["additions"][k] for k in chain
    }

    def read(rel: str) -> dict:
        return json.loads((kit / "derive" / rel).read_text())

    def layer(e: dict, pin: dict) -> dict:
        return dict(e, h=pin["sha256"], s=pin["size"], src="layer:" + pin["relative"])

    def entry(pin: dict, mode: int) -> dict:
        path = "Contents/Resources/RuntimeRoot/" + pin["relative"]
        return {
            "path": path,
            "type": "file",
            "mode": mode,
            "sha256": pin["sha256"],
            "size": pin["size"],
        }

    def sealed(base: dict, receipt: dict, entries: list) -> dict:
        text = json.dumps(receipt, indent=2, sort_keys=True) + "\n"
        digest = hashlib.sha256(text.encode()).hexdigest()
        made = dict(
            next(e for e in base["entries"] if e["p"] == "receipt.json"),
            h=digest,
            s=len(text),
            src="made",
            text=text,
        )
        return dict(
            base,
            receipt_sha256=digest,
            entries=sorted([*entries, made], key=lambda e: e["p"]),
        )

    base, old = read("font/layout.json"), read("font/files/receipt.json")
    receipt = {k: v for k, v in record.items() if k != "trampolines_receipt_sha256"}
    receipt.update(
        kind=old["kind"],
        entry=entry(font, 0o100644),
        source="RuntimeRoot/" + font["relative"],
        scope=old["scope"],
    )
    lists = {
        "font": sealed(
            base,
            receipt,
            [
                layer(e, font)
                for e in base["entries"]
                if e["p"] == Path(font["relative"]).name
            ],
        )
    }

    base, old = (
        read(OWN_LIST_TREE + "/layout.json"),
        read(OWN_LIST_TREE + "/files/receipt.json"),
    )
    ours = {
        e["p"]: e
        for e in base["entries"]
        if e.get("src") == "kit" and e["p"] != "receipt.json"
    }
    folders = {str(up) for p in ours for up in Path(p).parents}
    rows = [r for r in old["resources"] if "resources/" + r["relative"] in ours]
    reason = (
        "Frostline's own files; every other file of this runtime is the runtime's own"
    )
    receipt = dict(
        record,
        kind=old["kind"],
        reason=old["reason"],
        resources=rows,
        resources_reason=reason,
        entry=entry(tramp, 0o100755),
        source="RuntimeRoot/" + tramp["relative"],
        source_file_unchanged=True,
    )
    entries = [
        dict(e, src=f"kit:derive/{OWN_LIST_TREE}/files/{p}") for p, e in ours.items()
    ]
    entries += [e for e in base["entries"] if e["k"] == "d" and e["p"] in folders]
    entries += [
        layer(e, tramp)
        for e in base["entries"]
        if e["p"] == Path(tramp["relative"]).name
    ]
    lists[OWN_LIST_TREE] = sealed(base, receipt, entries)
    return lists
