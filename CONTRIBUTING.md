# Contributing

Thank you for contributing to Frostline. These guidelines apply equally to human contributors and coding agents.

## How Contributions Work

1. Open a small, single-purpose pull request against `main`.
2. Run the local lint and unit-test suite (`canon/ci/pr_check.py`) before pushing and include its result in your PR description.
3. Some checks need an ARM64 Linux box with the installed kit (device runs, install and upgrade checks, native builds against an Apple simulator SDK). You cannot run these from a plain clone. State clearly in your PR what you tested locally and what still needs device or native verification, and a maintainer will run the rest.
4. Maintainers and their agents run device checks on the dev box itself, in its capped device slice ([canon/docs/DEV-BOX.md](canon/docs/DEV-BOX.md)): `frostline up`, the change's own steps, `frostline down`. A lab is only for density work (many devices on one host) and hosted try-it sessions.

## Build and Run the Checks From a Fresh Clone

```sh
git clone https://github.com/crowd-volt/frostline frostline-src && cd frostline-src   # ~/frostline is the installer's own folder
uv sync --group dev   # ruff and ty, pinned in uv.lock
umask 002
python3 canon/ci/pr_check.py --local
```

The suites are listed in `canon/ci/suites.json`: the command line and the runner under `canon/`, the browser view in `review`, and the runtime's own folders under `runtime/`. How tests are written and run on a device is in [canon/docs/TESTING.md](canon/docs/TESTING.md). `python3 canon/ci/pr_check.py --help` lists every option.

Before that, and as often as you like, the short form: it lints and compiles what you changed and runs the tests that name it, in seconds. **Not** the check of record:

```sh
python3 canon/ci/pr_check.py --local --fast
```

While iterating on a single test file (faster, takes no slot, **not** the check of record):

```sh
python3 canon/ci/pr_check.py --local --suite canon/stack/tools --only test_look
```

- **On a pull request:** GitHub runs the same check in parts, each on a machine of its own and all at the same time. A red part is named after what repeats it: `python3 canon/ci/pr_check.py --local --part go-race-2` (`--parts` lists them). The last job, `lint + CLI unit tests`, is green only when every part is. A new test, package or test file in a folder that has tests already needs no entry anywhere: it is dealt to a part by itself. The first test in a new folder needs its line in `canon/ci/suites.json`, or the check fails and says so. A test that skips needs its reason in `canon/ci/expected_skips.json`.
- **Requirements:** Linux, Python 3.12, `uv` and some Ubuntu packages. Start the check: it names everything your machine lacks in one line, with the command that installs it (about 280 MB to download on a plain Ubuntu server, Vulkan drivers among it). No Apple files, kit tarball, or ARM64 device are needed.
- **Ubuntu's namespace setting:** Ubuntu 23.10 and later give ordinary programs no user namespaces, and some tests need one. They skip, and the check says how many and how to run them too (that lowers a protection until the next restart, so it is yours to decide). The check changes nothing on your machine; GitHub runs those tests for every pull request.
- **CLI quality baseline:** New files under `canon/stack/tools` must pass Ruff lint, Ruff format and ty. As you clear findings on existing files, run `python3 canon/ci/cli_quality.py --prune` to lower their allowances.
- **Memory:** each run is its own scope with a `MemoryMax` (3 GB by default; the first `PR-CHECK budget` line says so), so a check cannot end devices or agents beside it. On the dev box, run any other heavy command the same way: `systemd-run --user --scope -p MemoryMax=16G CMD`.
- **Duration and queueing:** A full run takes roughly 5 to 6 minutes on a quiet machine. `--wait` queues behind other runs on the same machine and writes the output to `--log FILE`. Start it once and wait rather than launching duplicates.
- **Output and flaky tests:** The final line prints `PR-CHECK PASS`, `FAIL`, or `CANNOT RUN`; a FAIL line names the suite and the command that repeats it. If a test fails once and passes when retried alone, `pr_check.py` prints `RERUN-PASSED` with the test name. Do **not** rerun the suite to hide `RERUN-PASSED` lines; include them in your PR description.
- **Changed Go lines:** a pull request that adds Go lines gets a report beside the check: each added line of `canon/go` is broken in one place at a time (`==` to `!=`, `&&` to `||`) and the breaks no test notices are listed by file and line. It fails nothing. Read it as a list of questions: add a test where the broken program would be wrong, and leave the ones where it would be the same program. It runs in CI only: the broken code runs as whoever starts it, with their home folder and systemd session, so `canon/ci/changed_lines.py` refuses to start anywhere else.
- **Ratchets:** the lint step runs the PORT ratchet (`python3 canon/ci/port_loc.py --check`), then prints the size, switch, state-string, waiver and repo ledgers (`port_loc.py --ledgers`; its docstring describes them). A number that grew is printed; lower a ledger with `--ledgers --fix` when your change shrinks it.
- **Test hygiene:** Put new unit tests under the relevant suite's `tests/` directory; a new suite goes into `canon/ci/suites.json`. Always clean up temporary files and directories (`tempfile.TemporaryDirectory` or `addCleanup`): `pr_check.py` fails any suite that leaves stray files in its `TMPDIR`.

## Pull Request Bar

Every pull request should state:

1. **What** changed and **why** (the bug fixed or capability added).
2. **Evidence:** mark claims `MEASURED` (with the command you ran) or `INFERRED` (reasoned from code). Never invent measurements.
3. **Check result:** the `python3 canon/ci/pr_check.py` verdict on the exact head commit, including any `RERUN-PASSED` test names.
4. **Scope:** files changed, anything deliberately left untouched, and any device/native checks you could not run.

Use [Conventional Commits](https://www.conventionalcommits.org/) for commit messages and PR titles (for example, `fix(tools): handle empty look --raw`, `docs: align host floors with installer`, `test(ci): verify fork-safe workflows`). Pull requests are squash-merged, so the PR title becomes the commit message on `main`.

## Never Commit

- **Apple material:** simulator runtimes, SDKs, Xcode or XCTest binaries/frameworks, certificates, or derived Apple binaries.
- **Compiled binaries and media blobs:** Mach-O, ELF, archives, disk images, fonts, or binary fixtures outside explicit allowlists.
- **Secrets or real personal data:** API keys, tokens, passwords, signed URLs, `.env` files, or real personal email addresses (use RFC 2606/6761 domains such as `example.com`, `.invalid`, or `.test`). In tests that check secret scrubbing, construct synthetic token shapes at runtime by joining substrings so no secret-shaped literal appears in source.
- **Raw run logs or traces:** attach scrubbed `frostline report` archives to issues rather than committing logs.
- **Private app source** of any app you test with, and screenshots of Apple UI beyond small evidence crops.

## For Coding Agents

- Read [canon/docs/agent/AGENTS.md](canon/docs/agent/AGENTS.md) and [canon/docs/agent/SKILL.md](canon/docs/agent/SKILL.md) before making changes.
- Work on a dedicated branch; do not modify unrelated files. Never kill processes by broad pattern (`pkill -f` / `pgrep -f`); stop only processes you started by exact PID.
- Do not weaken tests to make them pass, and never omit `RERUN-PASSED` notices.
- End every commit message with the `Co-Authored-By:` line your harness gives you.

## Licence

Frostline's own code is licensed under the GNU General Public License, version 3 only (`GPL-3.0-only`, text in [LICENSE](LICENSE)). A change to third-party code (a Darling, Indium or mDNSResponder patch, or a modified upstream file) is contributed under the licence of the file it changes; [LICENSES.md](LICENSES.md) lists them.

### Developer Certificate of Origin

Frostline uses the [Developer Certificate of Origin 1.1](https://developercertificate.org/) (DCO), not a contributor licence agreement: you keep the copyright in your contribution and license it under the licence of the files it changes. Every commit in a pull request must carry a `Signed-off-by:` line with your real name and an e-mail address you can be reached at, which certifies the DCO for that commit:

```
Signed-off-by: Your Name <you@example.org>
```

`git commit -s` adds the line. To sign the commits already on a branch: `git rebase --signoff main`, then force-push the branch. A commit a coding agent wrote is signed off by the person who submits it: the sign-off certifies that you have the right to submit the change, which an agent cannot do for you. A pull request with an unsigned commit is not merged.
