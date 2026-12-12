#!/usr/bin/env python3
"""The TPIDRRO table's kit row: libsystem_kernel and its firstpass name the kit's libsystem_pthread.

D65's hand row (kept by D227) pins libsystem_pthread by sha256 and LC_UUID inside the TPIDRRO table that libsystem_kernel and
libsystem_kernel_firstpass compile. A kernel whose row names another pthread never prebinds the probe site; on lab 6 (12-12)
that was "tpidrro-emulation not prebound image=libsystem_pthread.dylib reason=sha256" and no app reached a first screen.

One rule, three callers: core_public.py build (the public core), make_kit412.py (no kit is made with a mismatch) and
labctl overlay (no lab gets one). kit_verify binds an installed kit's files to the digests the kit build checked.

  tpidrro_rows.py check DIR   DIR holds the core artifacts (a kit's core/artifacts); exit 1 naming each kernel whose row
                              is not the kit pthread's

Layout (struct tpidrro_pin_image: name and path pointers, sha256[32], uuid[16], filetype; 72 bytes): the kit row is the
table's first, the generated rows (canon/darling/tpidrro-pins/<build>.json) follow it. Stdlib only.
"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
TABLES = HERE / "tpidrro-pins"
KERNEL = "libsystem_kernel.dylib"
KERNELS = (
    KERNEL,
    "libsystem_kernel_firstpass.dylib",
)  # the kernel must name the kit's pthread; a firstpass may have no kit row
PTHREAD = "libsystem_pthread.dylib"
ROW = 72  # sizeof(struct tpidrro_pin_image)
SHA_AT = 16  # sha256 then uuid, contiguous


def macho_uuid(data: bytes) -> bytes:
    """the LC_UUID of a 64-bit Mach-O image; ValueError for anything else"""
    if data[:4] != b"\xcf\xfa\xed\xfe":
        raise ValueError("not a 64-bit Mach-O image")
    ncmds, at = int.from_bytes(data[16:20], "little"), 32
    for _ in range(ncmds):
        cmd, size = (
            int.from_bytes(data[at : at + 4], "little"),
            int.from_bytes(data[at + 4 : at + 8], "little"),
        )
        if cmd == 0x1B:  # LC_UUID
            return data[at + 8 : at + 24]
        if size < 8:
            break
        at += size
    raise ValueError("the image has no LC_UUID")


def generated_digests(tables: Path = TABLES) -> list[bytes]:
    """the sha256 of every generated row (every runtime build's table); an all-zero digest (an image only in a cache) is
    no anchor"""
    out = []
    for p in sorted(tables.glob("*.json")):
        for img in json.loads(p.read_text())["images"]:
            d = bytes.fromhex(img["sha256"])
            if d.strip(b"\0"):
                out.append(d)
    return out


def named_pthread(kernel: bytes, generated: list[bytes]) -> tuple[bytes, bytes] | None:
    """(sha256, uuid) the kernel's kit row names: the row before the first generated row (two generated digests one ROW
    apart), when that row is a dylib's (filetype 6, MH_DYLIB; the generated dyld_sim row is 7). None when there is no kit
    row: a firstpass built before D65 has the generated rows only (MEASURED: the sealed 4.38.36 firstpass)"""
    offs = sorted({o for o in (kernel.find(d) for d in generated) if o >= 0})
    for o in offs:
        if o + ROW in offs and o >= ROW + SHA_AT:
            sha = (
                o - ROW
            )  # the kit row's sha256: its filetype follows the uuid, 64 bytes into the row
            if (
                int.from_bytes(kernel[sha - SHA_AT + 64 : sha - SHA_AT + 68], "little")
                != 6
            ):
                return None
            return kernel[sha : sha + 32], kernel[sha + 32 : sha + 48]
    return None


def table_image(sha: bytes, uuid: bytes, tables: Path = TABLES) -> bytes:
    """the bytes of a TPIDRRO table whose kit row names (SHA, UUID), the generated rows after it: the layout named_pthread
    reads, for the callers' tests (pointers zero)"""

    def row(d: bytes, u: bytes, filetype: int) -> bytes:
        return bytes(16) + d + u + filetype.to_bytes(4, "little") + bytes(4)

    gen = generated_digests(tables)
    return (
        b"\x7fkernel"
        + row(sha, uuid, 6)
        + b"".join(row(d, bytes(16), 7) for d in gen[:2])
    )


def ident(sha: bytes, uuid: bytes) -> str:
    return f"{sha.hex()[:12]}/{uuid.hex()}"


def problems(artifacts: dict[str, bytes], tables: Path = TABLES) -> list[str]:
    """one line per kernel in ARTIFACTS (name -> bytes) whose kit row does not name ARTIFACTS' libsystem_pthread"""
    if PTHREAD not in artifacts:
        return [f"no {PTHREAD} to check the TPIDRRO row against"]
    pthread = artifacts[PTHREAD]
    try:
        want = (hashlib.sha256(pthread).digest(), macho_uuid(pthread))
    except ValueError as e:
        return [f"{PTHREAD}: {e}"]
    gen, out = generated_digests(tables), []
    for k in KERNELS:
        if k not in artifacts:
            out.append(f"no {k} to check")
            continue
        if want[0] + want[1] in artifacts[k]:
            continue
        got = named_pthread(artifacts[k], gen)
        if got is None and k != KERNEL:
            continue  # a firstpass without a kit row (before D65) prebinds nothing of the kit's
        out.append(
            f"{k}'s TPIDRRO row names libsystem_pthread "
            f"{ident(*got) if got else '(no kit row)'}, the kit's is {ident(*want)}"
        )
    return out


def check_dir(d: Path, tables: Path = TABLES) -> list[str]:
    return problems(
        {n: (d / n).read_bytes() for n in KERNELS + (PTHREAD,) if (d / n).is_file()},
        tables,
    )


def main(argv: list[str]) -> int:
    if len(argv) != 2 or argv[0] != "check":
        print(__doc__, file=sys.stderr)
        return 2
    found = check_dir(Path(argv[1]))
    for line in found:
        print("tpidrro_rows: " + line, file=sys.stderr)
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
