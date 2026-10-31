#!/usr/bin/env python3
"""Genuine capacity for 256 distinct workloop IDs, with same-ID and callback controls.

Disabled add/delete/missing-delete rounds isolate ID capacity from per-loop
dispatcher pressure. Request deletion is not dynamic-workloop destruction;
this fixture grants no reclamation, scalability, UI, or Darwin-parity credit.
"""
import importlib.util
from pathlib import Path
import re

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("runner", HERE.parent / "arm-cpu-query/probe.py")
runner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)


def verify(executions):
    for row in executions:
        nonce = row["nonce"]
        output = row["stdout"]
        base = (int(nonce, 16) & 0x0000FFFFFFFFF000) | 0x100000000
        assert output.count(f"workloop-capacity-positive nonce={nonce} ") == 1
        assert (f"workloop-capacity-positive nonce={nonce} id={base:x} "
                "callbacks=1 request-deleted=1") in output
        rounds = re.findall(
            rf"^workloop-capacity-round nonce={re.escape(nonce)} "
            r"phase=(reuse|distinct) index=(\d+) id=([0-9a-f]+) "
            r"added=1 deleted=1 missing-delete=1 callbacks=1$", output, re.MULTILINE)
        expected = [(phase, str(i), f"{base if phase == 'reuse' else base + i + 1:x}")
                    for phase in ("reuse", "distinct") for i in range(256)]
        assert rounds == expected
        assert f"workloop-capacity-refusal nonce={nonce} " not in output
        assert (f"workloop-capacity-complete nonce={nonce} reuse=256 distinct=256 "
                "callbacks=1 disabled-callbacks=0 request-deletions=513 "
                "dynamic-workloop-destruction-tested=0") in output
    return {"same_id_rounds": 256, "distinct_ids": 256, "genuine_callbacks": 1,
            "request_deletions": 513, "dynamic_workloop_destruction_tested": False,
            "scope": __doc__}


if __name__ == "__main__":
    raise SystemExit(runner.main(
        here=HERE, sources=("workloop_capacity.c",), entrypoint="workloop_capacity.py",
        private=runner.LAB / "arm-workqueue", scope=__doc__, verify_executions=verify))
