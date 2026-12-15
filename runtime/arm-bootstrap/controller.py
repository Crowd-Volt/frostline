#!/usr/bin/env python3
"""Mac-off replay of the ARM bootstrap, driven from a controller host.

  controller.py --config replay.json --out NEW_DIR --arm-host HOST [--skip-build]

Run from a clean Git checkout. The checkout's commit goes to the ARM box as a Git bundle and is
checked out at tool/<commit> there; an existing checkout is reused only if it is clean and at that
commit. Then, over ordinary SSH with agent forwarding off, the controller
- re-verifies the extracted closure subset against the pinned subset receipt,
- builds the core targets from a fresh source label and inspects the artifacts,
- runs the static gate against the verified subset, the full manifest and the fresh host libraries.
Every remote step, its exit status and output tail go to NEW_DIR/controller-run.json; the small JSON
records are then read back over SSH, and each read is listed there under copied_back with its exit
status, size and SHA-256. The Mac is not contacted and no Apple binary is executed.
"""
import argparse
import datetime
import hashlib
import json
import os
import shlex
import socket
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
SSH_OPTS = ["-o", "BatchMode=yes", "-o", "ForwardAgent=no", "-o", "ClearAllForwardings=yes",
            "-o", "ServerAliveInterval=30", "-o", "ServerAliveCountMax=6"]
CPU = ["taskset", "-c", "2,3", "nice", "-n", "10"]
GATE_LIMIT = ["taskset", "-c", "2,3", "prlimit", "--as=12884901888", "--", "nice", "-n", "10"]


class StepFailed(Exception):
    pass


def utc_now():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def local_git(*args):
    return subprocess.run(["git", "-C", REPO] + list(args), check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE).stdout.decode().strip()


class Remote:
    def __init__(self, host):
        self.host, self.steps = host, []

    def run(self, name, argv, check=True):
        t0 = time.time()
        r = subprocess.run(["ssh"] + SSH_OPTS + [self.host, shlex.join(argv)], stdout=subprocess.PIPE,
                           stderr=subprocess.STDOUT)
        out = r.stdout.decode("utf-8", "replace")
        self.steps.append({"step": name, "argv": argv, "exit": r.returncode, "seconds": round(time.time() - t0, 1),
                           "finished_utc": utc_now(), "output_tail": out[-4000:]})
        print(json.dumps({"step": name, "exit": r.returncode, "seconds": self.steps[-1]["seconds"]}), flush=True)
        if check and r.returncode:
            raise StepFailed(name)
        return out

    def copy_to(self, name, local, remote):
        t0 = time.time()
        r = subprocess.run(["scp", "-q"] + SSH_OPTS + [local, "%s:%s" % (self.host, remote)], stdout=subprocess.PIPE,
                           stderr=subprocess.STDOUT)
        self.steps.append({"step": name, "argv": ["scp", local, remote], "exit": r.returncode,
                           "seconds": round(time.time() - t0, 1), "finished_utc": utc_now(),
                           "output_tail": r.stdout.decode("utf-8", "replace")[-2000:]})
        if r.returncode:
            raise StepFailed(name)


def ship(rem, private, commit):
    """tool/<commit12> on the ARM box at exactly `commit`, clean."""
    tool = "%s/tool/%s" % (private, commit[:12])
    state = rem.run("tool-state", ["sh", "-c", "if [ -d %s ]; then git -C %s rev-parse HEAD; git -C %s status "
                                   "--porcelain | wc -l; else echo absent; fi" % ((shlex.quote(tool),) * 3)]).split()
    if state == ["absent"]:
        with tempfile.TemporaryDirectory() as td:
            bundle = os.path.join(td, "tool.bundle")
            local_git("bundle", "create", bundle, "HEAD")
            remote_bundle = "%s/tool-bundles/controller-%s.bundle" % (private, commit)
            rem.copy_to("tool-bundle", bundle, remote_bundle)
        script = ("set -e; git init -q {t}; git -C {t} fetch -q {b} HEAD; "
                  "git -C {t} -c advice.detachedHead=false checkout -q --detach {c}; "
                  "git -C {t} rev-parse HEAD; git -C {t} status --porcelain | wc -l").format(
            t=shlex.quote(tool), b=shlex.quote(remote_bundle), c=commit)
        state = rem.run("tool-checkout", ["sh", "-c", script]).split()
    if state != [commit, "0"]:
        raise StepFailed("tool checkout %s is %s, expected %s and clean" % (tool, state, commit))
    return tool


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", required=True)
    ap.add_argument("--out", required=True, help="new local directory for the run record")
    ap.add_argument("--arm-host", required=True, help="ssh name of the arm64 build host")
    ap.add_argument("--skip-build", action="store_true", help="gate against an existing build label instead")
    ap.add_argument("--build-label", help="existing build label for --skip-build")
    args = ap.parse_args()
    if args.skip_build and not args.build_label:
        raise SystemExit("--skip-build needs --build-label")
    with open(args.config, "rb") as f:
        raw = f.read()
    cfg = json.loads(raw.replace(b"<LAB_WORK>", os.path.expanduser("~/work/ios-linux-lab").encode()))   # hello.py's rule
    commit = local_git("rev-parse", "HEAD")
    if local_git("status", "--porcelain", "--", "runtime/arm-bootstrap", "runtime/arm-inputs"):
        raise SystemExit("runtime/arm-bootstrap or runtime/arm-inputs has uncommitted changes")
    os.mkdir(args.out, 0o700)
    run_id = utc_now().replace(":", "").replace("-", "") + "-" + commit[:12]
    private = cfg["private"]
    work = ["env", "ARM_BOOTSTRAP_PRIVATE=" + private]   # core_build.py has no default work folder
    replay = "%s/replay/%s" % (private, run_id)
    label = args.build_label if args.skip_build else "replay-" + run_id
    rem = Remote(args.arm_host)
    record = {"schema": 1, "kind": "arm-bootstrap-controller-run", "run_id": run_id, "started_utc": utc_now(),
              "controller": {"host": socket.gethostname(), "repo": REPO, "commit": commit,
                             "config": os.path.abspath(args.config), "config_sha256": hashlib.sha256(raw).hexdigest()},
              "arm_host": args.arm_host, "remote_dir": replay, "build_label": label, "steps": rem.steps,
              "mac_contacted": False, "execution": "no Apple binary was executed"}
    status = "failed"
    try:
        tool = ship(rem, private, commit)
        boot, inputs = tool + "/runtime/arm-bootstrap", tool + "/runtime/arm-inputs"
        rem.run("replay-dir", ["mkdir", "-p", replay])
        sub = cfg["subset"]
        rem.run("verify-subset", CPU + ["python3", "-I", inputs + "/verify_extract.py", "verify",
                                        "--transfer", sub["transfer"], "--tree", sub["extract"] + "/simruntime",
                                        "--out", replay + "/subset-verify.json",
                                        "--receipt-sha256", sub["receipt_sha256"]])
        if not args.skip_build:
            for step, extra in (("nested", []), ("source", ["--label", label, "--patched", "--fork", cfg["fork"]]),
                                ("configure", ["--label", label, "--source-label", label]),
                                ("build", ["--label", label])):
                rem.run(step, CPU + work + ["python3", "-I", boot + "/core_build.py", step] + extra)
        rem.run("inspect", CPU + work + ["python3", "-I", boot + "/core_build.py", "inspect", "--label", label])
        build = "%s/build/%s" % (private, label)
        hosts = []
        for rel in cfg["host_build_artifacts"]:
            hosts += ["--host-build", build + "/" + rel]
        full = cfg["full"]
        rem.run("static-gate", GATE_LIMIT + [
            "python3", "-I", boot + "/static_gate.py", "--tree", sub["extract"] + "/simruntime",
            "--extraction", sub["extract"] + "/extraction.json", "--closure", sub["transfer"] + "/closure.json",
            "--full-transfer", full["transfer"], "--full-receipt-sha256", full["receipt_sha256"],
            "--helpers-header", "%s/src/darling-%s/src/external/dyld/src/dyldSyscallInterface.h" % (
                private, cfg.get("helpers_source_label") or label),
            "--commpage-header", "%s/src/darling-%s/src/external/xnu/osfmk/arm/cpu_capabilities.h" % (
                private, cfg.get("helpers_source_label") or label),
            "--objdump", "%s/%s" % (private, cfg["objdump"]), "--out", replay + "/gate"] + hosts)
        status = "passed"
    except StepFailed as exc:
        record["failed_step"] = str(exc)
    finally:
        record["copied_back"] = []
        for name, path in (("subset-verify.json", replay + "/subset-verify.json"),
                           ("static-gate.json", replay + "/gate/static-gate.json")):
            out = subprocess.run(["ssh"] + SSH_OPTS + [args.arm_host, shlex.join(["cat", path])],
                                 stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            copy = {"name": name, "remote_path": path, "exit": out.returncode}
            if out.returncode == 0:
                with open(os.path.join(args.out, name), "xb") as f:
                    f.write(out.stdout)
                copy.update(bytes=len(out.stdout), sha256=hashlib.sha256(out.stdout).hexdigest())
            record["copied_back"].append(copy)
        record["status"], record["finished_utc"] = status, utc_now()
        with open(os.path.join(args.out, "controller-run.json"), "x") as f:
            json.dump(record, f, indent=1, sort_keys=True)
            f.write("\n")
    print(json.dumps({"status": status, "run_id": run_id, "out": args.out}))
    return 0 if status == "passed" else 1


if __name__ == "__main__":
    sys.exit(main())
