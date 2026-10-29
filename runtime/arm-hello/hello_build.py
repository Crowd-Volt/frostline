#!/usr/bin/env python3
"""Fresh Darling core build for arm-hello: arm-bootstrap's recipe plus this component's patches.

arm-bootstrap's core_build.py, from the same Git checkout and checked against the hash pinned in
hello.lock.json, does the work unchanged, with its private state redirected to the arm-hello lab
directory through ARM_BOOTSTRAP_PRIVATE. arm-hello's cache/ and toolchain/ are symlinks to
arm-bootstrap's, which are only read: the pinned Darling cache and nested mirror through
git clone --no-local, the toolchain by running its compiler. core_build refuses an existing source
tree, build tree, log or record, so every label is a fresh clone of the pinned fork with
arm-bootstrap's two build patches, then this component's patches, then configure, build and inspect
of the six core targets. Nothing here executes Darwin code.

    python3 -I hello_build.py --label L
"""
import argparse
import hashlib
import json
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
BOOTSTRAP = os.path.join(os.path.dirname(HERE), "arm-bootstrap")
with open(os.path.join(HERE, "hello.lock.json")) as f:
    LOCK = json.load(f)
PRIVATE = os.environ.get("ARM_HELLO_PRIVATE", LOCK["private"])


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def git(*args, cwd):
    return subprocess.run(["git"] + list(args), cwd=cwd, check=True, stdout=subprocess.PIPE).stdout.decode().strip()


def check_bootstrap():
    """The reused arm-bootstrap files must be the ones this component was checked against."""
    for name, want in sorted(LOCK["bootstrap"]["files"].items()):
        got = sha256_file(os.path.join(BOOTSTRAP, name))
        if got != want:
            raise SystemExit("arm-bootstrap/%s is %s, hello.lock.json pins %s" % (name, got, want))


def link_shared():
    """cache/ and toolchain/ are arm-bootstrap's, read only; anything else at those names is refused."""
    os.makedirs(PRIVATE, exist_ok=True)
    links = {}
    for name in ("cache", "toolchain"):
        link = os.path.join(PRIVATE, name)
        target = os.path.join(LOCK["bootstrap"]["private"], name)
        if os.path.islink(link):
            if os.readlink(link) != target:
                raise SystemExit("%s points to %s, expected %s" % (link, os.readlink(link), target))
        elif os.path.lexists(link):
            raise SystemExit("%s exists and is not the expected symlink" % link)
        else:
            os.symlink(target, link)
        links[name] = target
    return links


def core_build(*args):
    cmd = [sys.executable, "-I", os.path.join(BOOTSTRAP, "core_build.py")] + list(args)
    print("$ ARM_BOOTSTRAP_PRIVATE=%s %s" % (PRIVATE, " ".join(cmd)), flush=True)
    return subprocess.run(cmd, env=dict(os.environ, ARM_BOOTSTRAP_PRIVATE=PRIVATE)).returncode


def apply_patches(label, links):
    src = os.path.join(PRIVATE, "src", "darling-" + label)
    applied = []
    for patch in LOCK["patches"]:
        pfile = os.path.join(HERE, patch["file"])
        if sha256_file(pfile) != patch["sha256"]:
            raise SystemExit("patch file hash mismatch: %s" % patch["file"])
        repo = os.path.join(src, patch["repo"])
        git("apply", "--check", pfile, cwd=repo)
        git("apply", pfile, cwd=repo)
        applied.append({"file": patch["file"], "sha256": patch["sha256"], "repo": patch["repo"],
                        "repo_head": git("rev-parse", "HEAD", cwd=repo)})
    diffs = {}
    for repo in sorted({p["repo"] for p in LOCK["patches"]}):
        diff = subprocess.run(["git", "diff"], cwd=os.path.join(src, repo), check=True, stdout=subprocess.PIPE).stdout
        diffs[repo] = {"worktree_diff_sha256": hashlib.sha256(diff).hexdigest(),
                       "diffstat": git("diff", "--stat", cwd=os.path.join(src, repo))}
    out = os.path.join(PRIVATE, "runs", label, "hello-patches.json")
    with open(out, "x") as f:
        json.dump({"source_tree": src, "applied_after_core_build_source": applied, "repos": diffs,
                   "shared_read_only": links, "bootstrap_files": LOCK["bootstrap"]["files"],
                   "utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}, f, indent=1, sort_keys=True)
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--label", required=True)
    args = ap.parse_args()
    check_bootstrap()
    links = link_shared()
    if core_build("source", "--label", args.label, "--patched"):
        raise SystemExit("source step failed")
    print(json.dumps({"hello_patches": apply_patches(args.label, links)}), flush=True)
    if core_build("configure", "--label", args.label):
        raise SystemExit("configure step failed")
    built = core_build("build", "--label", args.label, "--keep-going")
    inspected = core_build("inspect", "--label", args.label)
    return 0 if built == 0 and inspected == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
