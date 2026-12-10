# Contributing

Thank you for contributing to Frostline. These guidelines apply equally to human contributors and coding agents.

## How Contributions Work

1. Open a small, single-purpose pull request against `main`.
2. Run the local lint and unit-test suite (`canon/ci/pr_check.py`) before pushing and include its result in your PR description.
3. Hardware-dependent gates (the multi-app device board, fresh-VM install/upgrade/rollback checks, and native runtime compilation against an Apple simulator SDK) require maintainer infrastructure and cannot be run locally by external contributors. State clearly in your PR what you tested locally and what still needs device/native verification.

## Running Local Checks

Run the full check of record under `umask 002`:

```sh
umask 002
python3 canon/ci/pr_check.py
```

While iterating on a single test file (faster, takes no slot, **not** the check of record):

```sh
python3 canon/ci/pr_check.py --suite canon/stack/tools --only test_look
```

- **Requirements:** Python 3.12, `uv`, `zstd`, `python3-pil` and `python3-numpy`. The CLI quality checks use Ruff and ty from `uv.lock`. No Apple files, kit tarball, or ARM64 device are needed.
- **CLI quality baseline:** New files under `canon/stack/tools` must pass Ruff lint, Ruff format and ty. As you clear findings on existing files, run `python3 canon/ci/cli_quality.py --prune` to lower their allowances.
- **Duration and queueing:** A full run takes roughly 5–6 minutes on a quiet machine. On shared hosts `pr_check.py` queues itself (`--wait` waits for a slot and writes the output to `--log FILE`) — start it once and wait rather than launching duplicates.
- **Output and flaky tests:** The final line prints `PR-CHECK PASS`, `FAIL`, or `CANNOT RUN`; a FAIL line names the suite and the command that repeats it. If a test fails once and passes when retried alone, `pr_check.py` prints `RERUN-PASSED` with the test name. Do **not** rerun the suite to hide `RERUN-PASSED` lines; include them in your PR description.
- **Ratchets:** the lint step runs the PORT ratchet (`python3 canon/ci/port_loc.py --check`), then prints the size, switch, state-string, waiver and repo ledgers (`port_loc.py --ledgers`; its docstring describes them). A number that grew is printed; lower a ledger with `--ledgers --fix` when your change shrinks it.
- **Test hygiene:** Put new unit tests under the relevant suite's `tests/` directory; a new suite goes into `canon/ci/suites.json` (`public` if it ships, else `private`). Always clean up temporary files and directories (`tempfile.TemporaryDirectory` or `addCleanup`) — `pr_check.py` fails any suite that leaves stray files in its `TMPDIR`.
- **Device check for routing and install changes:** a change to verb routing, the installer or the release-driver scripts also needs `labctl canary-lite LAB BRANCH` on a lab running the sealed kit before it merges, with its `CANARY-LITE PASS` line in the PR body ([canon/valtools/LABS.md](canon/valtools/LABS.md)). A full check warns when that line is missing or names another commit.

## Pull Request Bar

Every pull request should state:

1. **What** changed and **why** (the bug fixed or capability added).
2. **Evidence:** mark claims `MEASURED` (with the command you ran) or `INFERRED` (reasoned from code). Never invent measurements.
3. **Check result:** the `python3 canon/ci/pr_check.py` verdict on the exact head commit, including any `RERUN-PASSED` test names.
4. **Scope:** files changed, anything deliberately left untouched, and any device/native checks you could not run.

Use [Conventional Commits](https://www.conventionalcommits.org/) for commit messages and PR titles (for example, `fix(tools): handle empty look --raw`, `docs: align host floors with installer`, `test(ci): verify fork-safe workflows`). Pull requests are squash-merged.

## Fast Lane vs. Full Release

Changes limited to CLI tools (`canon/stack/tools/`), documentation (`canon/docs/`, `canon/remote/`), CI scripts (`canon/ci/`), or scoreboard flows can ship in a tools-only point release. Changes to `runtime/`, `canon/stack/runner/`, `canon/darling/`, `install.sh`, sudoers rules, or systemd units require a full release with device gates. Check which path your diff takes with:

```sh
python3 canon/ci/fast_lane.py origin/main..HEAD
```

See [canon/ci/FAST-LANE.md](canon/ci/FAST-LANE.md) for details.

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

## History

Two tags keep what left `main` in December 2026:
- `lab-archive-2026-12`: lab-era scripts nothing on `main` ran (old release-round and lab-turn folders). Restore one with `git checkout lab-archive-2026-12 -- canon/valtools/NAME`.
- `docs-archive-2026-12`: the hand-written release ledgers (`canon/docs/verdict.md`, `CHECKPOINT.md`, `PATCH-AUDIT.md`, `canon/PINS.json`), old plans and lab notes. Patch headers and receipts still cite them; read one with `git show docs-archive-2026-12:canon/docs/verdict.md`.

## Licence

Frostline's own code is licensed under the GNU General Public License, version 3 only (`GPL-3.0-only`, text in [COPYING](COPYING)). By submitting a pull request, you confirm that you have the right to contribute your changes and that they may be distributed under GPL-3.0-only. A change to third-party code (a Darling, Indium or mDNSResponder patch, or a modified upstream file) is contributed under the licence of the file it changes; [LICENSE](LICENSE) lists them.
