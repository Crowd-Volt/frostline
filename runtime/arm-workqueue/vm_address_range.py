#!/usr/bin/env python3
"""Genuine local Mach VM ANYWHERE spans in [4 GiB, 2^47), alignment, bytes and owned-hole FIXED placement; measured ARM64 Linux 4 KiB lane only. Maximum-NONE zero-hint guards require real mapped pages, a nonce-bound Linux mapping/read observation of the stopped genuine process, refused protection elevation and correct split/reuse lifetime. Maximum-RW MIG maps must still refuse. REALLOC and other-process VM are outside this probe."""
import importlib.util
from pathlib import Path
import re

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("runner", HERE.parent / "arm-cpu-query/probe.py")
runner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)
OBSERVER = None


def verify(executions):
    assert OBSERVER is not None, "live guard observer not installed"
    observations = []
    for execution in executions:
        nonce = execution["nonce"]
        output = execution["stdout"]
        checks = re.findall(rf"^vm-range-check nonce={re.escape(nonce)} name=\S+ passed=([01])$",
                            output, re.MULTILINE)
        assert checks and all(value == "1" for value in checks)
        complete = re.search(
            rf"^vm-range-complete nonce={re.escape(nonce)} checks=(\d+) failed=0 "
            r"cases=12 low-hints=12 aligned-maps=6 occupied-hint=1 fixed-hole=1 guard-none=1 deallocated=15$",
            output, re.MULTILINE)
        assert complete and int(complete.group(1)) == len(checks)
        assert re.search(rf"^vm-range-unsupported-map nonce={re.escape(nonce)} "
                         r"max=3 kr=46 address=10010000$", output, re.MULTILINE)
        assert re.search(rf"^vm-range-unsupported-guard-hint nonce={re.escape(nonce)} "
                         r"kr=46 address=10010000$", output, re.MULTILINE)
        guard = re.search(rf"^vm-range-guard nonce={re.escape(nonce)} "
                          r"kr=0 address=([0-9a-f]+) size=12288$", output, re.MULTILINE)
        assert guard and 0x100000000 <= int(guard.group(1), 16) <= 0x800000000000 - 12288
        rows = re.findall(
            rf"^vm-range-allocation nonce={re.escape(nonce)} case=(\d+) api=(allocate|map) "
            r"hint=([0-9a-f]+) mask=([0-9a-f]+) kr=0 address=([0-9a-f]+) size=(\d+)$",
            output, re.MULTILINE)
        assert len(rows) == 12
        for index, (case, api, hint, mask, address, size) in enumerate(rows):
            assert int(case) == index
            assert api == ("allocate" if index < 3 else "map")
            assert int(hint, 16) in (0x10010000, 0x60010000, 0xf0010000)
            address, mask, size = int(address, 16), int(mask, 16), int(size)
            assert mask == (0 if index < 3 else (0, 0xffff, 0x3ffffff)[(index - 3) // 3])
            assert size == 0x10001 + index
            assert 0x100000000 <= address < 0x800000000000
            assert address + ((size + 0xfff) & ~0xfff) <= 0x800000000000
            assert not address & mask
        observations.append(OBSERVER.verified(execution))
    return {"cases": 12, "low_hints": 12, "aligned_maps": 6,
            "occupied_hint_isolated": True, "fixed_owned_hole": True,
            "guard_permission_observations": observations, "maximum_none_guard": True, "deallocated": 15, "scope": __doc__}


if __name__ == "__main__":
    observer_spec = importlib.util.spec_from_file_location("guard_observer", HERE / "guard_observer.py")
    observer_module = importlib.util.module_from_spec(observer_spec)
    observer_spec.loader.exec_module(observer_module)
    OBSERVER = observer_module.GuardObserver()
    OBSERVER.install(runner)
    raise SystemExit(runner.main(
        here=HERE, sources=("vm_address_range.c",), entrypoint="vm_address_range.py",
        private=runner.LAB / "arm-workqueue", scope=__doc__, verify_executions=verify))
