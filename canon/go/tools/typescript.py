#!/usr/bin/env python3
"""The TypeScript compiler of the pre-run type check (go/codemode/typecheck): the pinned npm packages, and how one is
unpacked into the folder a kit ships (stack/tools/frostline-tsc, with the compiler's digest beside it).

  typescript.py ARCH DEST CACHE    fetch ARCH's package into CACHE if it is not there, and unpack it to DEST

TypeScript 7 is one static Go binary and its library declarations (Apache-2.0). Only the compiler, the libraries
`--lib es2023` reads and the licence texts are kept."""

import hashlib
import os
import re
import sys
import tarfile
from pathlib import Path
from urllib.request import urlopen

VERSION = "7.0.2"
# sha256 and size of https://registry.npmjs.org/@typescript/typescript-<package>/-/typescript-<package>-7.0.2.tgz; each
# matched the registry's sha512 integrity on 2026-12-03.
PACKAGES = {
    "linux-arm64": (
        "linux-arm64",
        "c83d931ac9dd7549cde6e71246aa9d6a9812843023df3e277fe3b5dcf41dd0ea",
        8900516,
    ),
    "linux-amd64": (
        "linux-x64",
        "7ecad6f67377e831856367ab062ef394f21506a611405bf8ac0ff039348637d3",
        9669334,
    ),
}
# the folder `unpack` makes of the linux-arm64 package (seal.py tree_digest), which every kit carries: canon/ci/release_kit_files.py
# compares a release's with it. Measured twice, 2026-12-23: the folder of kit 4.38.48, and one unpacked anew.
TREE_SHA256 = "3bb8395b727a3ca2a39900fee0f037c3536bb0c4aa897dc59b555c23085a970a"
LIBRARY = "es2023"
REFERENCE = re.compile(r'^/// <reference lib="([a-z0-9.]+)"', re.M)


def fetch(arch: str, cache: Path) -> Path:
    """ARCH's package archive in CACHE, downloaded once and checked against its pin every time"""
    package, digest, size = PACKAGES[arch]
    archive = cache / f"typescript-{package}-{VERSION}.tgz"
    if not archive.is_file():
        cache.mkdir(parents=True, exist_ok=True)
        url = f"https://registry.npmjs.org/@typescript/typescript-{package}/-/{archive.name}"
        partial = archive.with_name(f".{archive.name}.{os.getpid()}")
        with urlopen(url, timeout=120) as source:  # noqa: S310 -- a pinned https address
            partial.write_bytes(source.read(size + 1))
        partial.replace(archive)
    if hashlib.sha256(archive.read_bytes()).hexdigest() != digest:
        raise ValueError(f"{archive}: not the pinned TypeScript package")
    return archive


def unpack(archive: Path, dest: Path) -> None:
    """DEST gets tsc, the libraries it reads and the licences; DEST.sha256 gets tsc's digest, which the box checks"""
    dest.mkdir(parents=True)
    with tarfile.open(archive, "r:gz") as tar:

        def read(name: str) -> bytes:
            member = tar.extractfile(f"package/{name}")
            if member is None:
                raise ValueError(f"{archive}: no {name}")
            return member.read()

        def write(name: str, data: bytes, mode: int = 0o644) -> None:
            path = dest / Path(name).name
            path.write_bytes(data)
            path.chmod(mode)

        compiler = read("lib/tsc")
        write("tsc", compiler, 0o755)
        write(
            "lib.d.ts", read("lib/lib.d.ts")
        )  # the compiler refuses to start without it, whatever --lib says
        wanted, seen = [LIBRARY], set()
        while wanted:
            library = wanted.pop()
            if library not in seen:
                seen.add(library)
                data = read(f"lib/lib.{library}.d.ts")
                write(f"lib.{library}.d.ts", data)
                wanted.extend(REFERENCE.findall(data.decode()))
        for name in ("LICENSE", "NOTICE.txt"):
            write(name, read(name))
    pin = dest.with_name(dest.name + ".sha256")
    pin.write_text(hashlib.sha256(compiler).hexdigest() + "\n")
    pin.chmod(0o644)


def main(argv: list[str]) -> int:
    arch, dest, cache = argv
    unpack(fetch(arch, Path(cache)), Path(dest))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
