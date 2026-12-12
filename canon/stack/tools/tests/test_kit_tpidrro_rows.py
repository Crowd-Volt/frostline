"""make_kit412.py refuses a core whose libsystem_kernel names another libsystem_pthread in its TPIDRRO row (lab 6 12-12:
mldr never prebound the public pthread under the sealed row, and no app reached a first screen). The rule is
canon/darling/tpidrro_rows.py, the one core_public.py and labctl overlay apply too."""

import ast
import hashlib
import importlib.util
import tempfile
import unittest
from pathlib import Path
from typing import Any

STACK = Path(__file__).resolve().parents[2]
DARLING = STACK.parent / "darling"


def load_function(path: Path, name: str) -> Any:  # noqa: ANN401 - a function extracted from source
    tree = ast.parse(path.read_text())
    node = next(
        n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name
    )
    namespace: dict[str, Any] = {}
    exec(
        compile(ast.Module(body=[node], type_ignores=[]), str(path), "exec"), namespace
    )
    return namespace[name]


def macho(uuid: bytes, body: bytes = b"") -> bytes:
    lc_uuid = (0x1B).to_bytes(4, "little") + (24).to_bytes(4, "little") + uuid
    return (
        b"\xcf\xfa\xed\xfe"
        + bytes(12)
        + (1).to_bytes(4, "little")
        + (24).to_bytes(4, "little")
        + bytes(8)
        + lc_uuid
        + body
    )


class KitTpidrroRows(unittest.TestCase):
    def test_a_kernel_naming_another_pthread_stops_the_kit(self) -> None:
        if not (DARLING / "tpidrro_rows.py").is_file():
            self.skipTest(
                "canon/darling is not in this copy of the tree (the kit build always has it)"
            )
        spec = importlib.util.spec_from_file_location(
            "tpidrro_rows", DARLING / "tpidrro_rows.py"
        )
        assert spec is not None and spec.loader is not None
        tr = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(tr)

        problems = load_function(STACK / "kit/make_kit412.py", "tpidrro_problems")
        with tempfile.TemporaryDirectory(prefix="kit-tpidrro-") as d:
            art = Path(d)
            pthread = macho(bytes(range(16)), b"public")
            mine = hashlib.sha256(pthread).digest()
            other = hashlib.sha256(b"the sealed pthread").digest()
            (art / "libsystem_pthread.dylib").write_bytes(pthread)
            (art / "libsystem_kernel.dylib").write_bytes(
                tr.table_image(other, bytes(16))
            )
            (art / "libsystem_kernel_firstpass.dylib").write_bytes(
                tr.table_image(mine, bytes(range(16)))
            )
            self.assertEqual(
                problems(art, DARLING),
                [
                    "libsystem_kernel.dylib's TPIDRRO row names libsystem_pthread "
                    f"{other.hex()[:12]}/{bytes(16).hex()}, "
                    f"the kit's is {mine.hex()[:12]}/{bytes(range(16)).hex()}"
                ],
            )
            (art / "libsystem_kernel.dylib").write_bytes(
                tr.table_image(mine, bytes(range(16)))
            )
            self.assertEqual(problems(art, DARLING), [])


if __name__ == "__main__":
    unittest.main()
