#!/usr/bin/env python3
"""check.py PRODUCTS [--devices 2] [--out FOLDER]: runs the tests of Basics on phones and says for each basic call of XCUITest whether it works.

PRODUCTS is the folder with the .xctestrun of `flb xcodebuild build-for-testing -scheme Basics -sdk iphonesimulator`. Two things are right when
they are not green: the test that skips itself, and the one of `Stops` that fails as wanted; the test behind that one has to run in the same
runner. A test in GAPS is known to fail: it has to fail, and once it passes the check is red until it is off the list. Exit 0 when nothing
else is wrong, else 1."""

import argparse
import json
import re
import subprocess
import tempfile
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
ENDS = ["test1EndsAtTheFailure", "test2RunsInTheSameRunner"]
SAME = "a failure, then the next test in the same runner"
# What does not work yet: the test, and why in one sentence.
GAPS = {
    "test10TwoFingerTap": "red in every version we ran it on, cause not found yet",
}


def names() -> list[str]:
    """the tests of the class Basics, in the order of the file"""
    given = HERE / "names.txt"  # a copy without the sources has its list beside it
    if given.is_file():
        return given.read_text().split()
    source = (HERE / "BasicsUITests/BasicsTests.swift").read_text()
    return re.findall(r"func (test\d\d\w+)", source)


def verdicts(junit: Path) -> dict[str, str]:
    """{test: "ok", or the kind and the words of what the report says of it}"""
    found = {}
    for case in ET.parse(junit).iter("testcase"):
        bad = [x for x in case if x.tag in ("failure", "error", "skipped")]
        words = (
            " ".join((bad[0].get("message") or "", bad[0].text or "")) if bad else ""
        )
        found[(case.get("name") or "").split("(")[0]] = (
            f"{bad[0].tag}: {words[:400]}".replace("\n", " ") if bad else "ok"
        )
    return found


def wrong(said: dict[str, str], gaps: dict[str, str]) -> dict[str, str]:
    """what makes the check red: {test: why}. A gap is a test that ran and failed; one without a result is no gap."""
    bad = {n: v for n, v in said.items() if v != "ok" and n not in gaps}
    for name in gaps:
        now = said.get(name, "no such test")
        if now == "ok":
            bad[name] = "it passes now: take it off the list"
        elif not now.startswith(("failure", "error")):
            bad[name] = now
    return bad


def run(
    products: str, out: Path, device: str, only: list[str]
) -> tuple[dict[str, str], int | None]:
    """what the tests ONLY do on DEVICE, and how often their runner had to start"""
    junit = out / f"{device}.xml"
    command = [
        "frostline",
        "--device",
        device,
        "test",
        "xctest",
        products,
        "--target",
        "BasicsUITests",
        "--minutes",
        "15",
    ]
    command += [
        "--test-hang",
        "90",
        "--max-iterations",
        "6",
        "--junit",
        str(junit),
        "--json",
    ]
    for name in only:
        command += ["--only", name]
    done = subprocess.run(
        command, stdin=subprocess.DEVNULL, capture_output=True, text=True
    )
    (out / f"{device}.json").write_text(done.stdout)
    try:
        starts = json.loads(done.stdout.strip().split("\n")[-1]).get("iterations")
    except ValueError:
        starts = None
    try:
        found = verdicts(junit)
    except (OSError, ET.ParseError):
        found = {}
        print(f"{device}: no report: {(done.stdout + done.stderr)[-400:]}")
    return {
        n.split("/")[1]: found.get(n.split("/")[1], "no result") for n in only
    }, starts


def main() -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    ap.add_argument("products")
    ap.add_argument("--devices", type=int, default=2)
    ap.add_argument(
        "--prefix", default="basics", help="the phones are PREFIX0, PREFIX1, ..."
    )
    ap.add_argument("--out", type=Path, default=None)
    a = ap.parse_args()
    out = a.out or Path(tempfile.mkdtemp(prefix="basics-"))
    out.mkdir(parents=True, exist_ok=True)
    tests = names()
    shares = [[f"Basics/{n}" for n in tests[i :: a.devices]] for i in range(a.devices)]
    shares = [s for s in shares if s]
    said: dict[str, str] = {}
    with ThreadPoolExecutor(len(shares)) as pool:
        jobs = [
            pool.submit(run, a.products, out, f"{a.prefix}{i}", s)
            for i, s in enumerate(shares)
        ]
        for job in jobs:
            said.update(job.result()[0])
    ends, starts = run(
        a.products, out, f"{a.prefix}-stops", [f"Stops/{n}" for n in ENDS]
    )
    stopped = ends[ENDS[0]].startswith("failure") and "as wanted" in ends[ENDS[0]]
    right = stopped and ends[ENDS[1]] == "ok" and starts == 1
    said[SAME] = "ok" if right else f"wrong: {ends}, runner starts {starts}"
    if said.get("test51Skip", "").startswith("skipped"):
        said["test51Skip"] = "ok"
    bad = wrong(said, GAPS)
    for name in [*tests, SAME]:
        known = (
            f"known gap ({GAPS[name]}): " if name in GAPS and name not in bad else ""
        )
        print("TEST", name, known + said[name])
    for name, why in bad.items():
        print("WRONG", name, why)
    green = sum(v == "ok" for v in said.values())
    gaps = [n for n in GAPS if n not in bad]
    print(
        f"{green} of {len(said)} right"
        + (", known gaps: " + ", ".join(gaps) if gaps else "")
        + (": not " + ", ".join(bad) if bad else ""),
        f"(reports in {out})",
    )
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
