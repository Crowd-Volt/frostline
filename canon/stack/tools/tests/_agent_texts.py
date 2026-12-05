"""the Code Mode texts an agent reads, as the catalog holds them (the Go front renders the MCP execute description from these)"""

from collections.abc import Iterator

import frostline_code_mode as CODE


def agent_texts() -> str:
    """every Code Mode text an agent reads: the catalog's surface and each method's description and declaration"""

    def strings(o: object) -> Iterator[str]:
        if isinstance(o, str):
            yield o
        for x in (
            o.values() if isinstance(o, dict) else o if isinstance(o, list) else ()
        ):
            yield from strings(x)

    return "\n".join(
        [
            *strings(CODE.surface()),
            *(e["description"] + "\n" + e["signature"] for e in CODE.entries()),
        ]
    )
