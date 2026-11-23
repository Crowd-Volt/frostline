"""The default iOS runtime, for the tools, from the runtime descriptors (iOS-version-as-data).

The tools used to spell the default runtime as literals (its setup key and its 'iOS <version> (<build>)' label). They ask this
module instead; it reads canon/stack/runtimes (checkout) or stack/runtimes (kit), the folder next to this one, through
the one loader there (runtime_descriptor.py), so the CLI, setup and the launch inputs apply one set of catalog rules. Setup keys fail loudly when the descriptors are missing; display text
falls back to a plain 'iOS' so a broken install still prints its doctor and home screens.
"""

import importlib.util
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
