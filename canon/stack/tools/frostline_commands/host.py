"""Access the remaining entry-point services while their owners are migrated."""

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from frostline_adapters.tap_shadow import LegacyTapShadow


class Host:
    def __init__(
        self,
        symbols: dict[str, object],
        *owners: dict[str, object],
        entry_file: str | None = None,
        tap_shadow: "LegacyTapShadow | None" = None,
    ) -> None:
        self.symbols = (symbols, *owners)
        self.tap_shadow = tap_shadow
        self.entry_file = entry_file or str(symbols.get("__file__", ""))

    def __getattr__(self, name: str) -> Any:  # noqa: ANN401 - unmigrated service boundary
        for owner in self.symbols:
            if name in owner:
                return owner[name]
        raise AttributeError(name)

    def select_auto_device(self) -> None:
        owner = next(owner for owner in self.symbols if "_DEV_ARG" in owner)
        owner["_DEV_ARG"] = "auto"
