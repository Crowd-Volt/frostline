# Frostline

Frostline is an experimental compatibility layer for running ARM64 iOS **simulator** applications on ARM64 Linux, using a modified Darling kernel-interface layer and externally supplied Apple Simulator frameworks. It runs apps directly in Linux processes (similar to Wine) rather than booting an iOS VM, and renders in software (no GPU required). One command, `frostline`, drives apps, reads accessibility trees and records video, from a shell on the box, from a laptop, or through its MCP server for agents.

> Frostline is an independent project. It is not affiliated with, endorsed by, or sponsored by Apple Inc. Apple, iOS, iPhone, Mac, and Xcode are trademarks of Apple Inc.

During setup, your machine downloads Apple's iOS 26.5 simulator runtime (~8.5 GB) directly from Apple and verifies every file against a pinned manifest. Frostline hosts no Apple runtime binaries, SDKs, or keys, and none are in this repository.

## Requirements (Summary)

| | Minimum / Supported |
|---|---|
| **CPU** | **ARM64 (`aarch64`), ARMv8.4+** with `ilrcpc` and `jscvt` (Neoverse N2 / Azure Cobalt 100, Neoverse V1 / AWS Graviton3, Neoverse V2 / AWS Graviton4, Google Axion, NVIDIA Grace). **AWS Graviton2, Ampere Altra (Neoverse N1), and Raspberry Pi / Cortex-A7x boards fail with `SIGILL` and are refused by the installer.** |
| **OS & Kernel** | **Ubuntu 24.04 LTS arm64**, Linux 6.8+ with **`PROCMAP_QUERY` ioctl (Linux 6.11+)** (Ubuntu HWE or rolling cloud kernel; 6.8 GA is refused), **4 KiB pages**, `systemd` as PID 1, `sudo`, Python 3.10+. |
| **Compute & Disk** | **2 vCPUs** min (4+ recommended, 8 comfortable); **8 GiB RAM** min (warns below 12 GiB, 16 GiB tested); **45 GB free disk** min for first install (80 GB+ comfortable). |
| **Network & GPU** | Outbound HTTPS. No GPU needed. |

**Tested on:** Azure Arm VMs (`Standard_D4ps_v6` and `Standard_D8ps_v6`, Cobalt 100 / Neoverse N2, Ubuntu 24.04 arm64). AWS Graviton3/4, Google Axion, NVIDIA Grace, and Apple-Silicon ARM64 Linux VMs match the CPU spec but are untested. Tested in a privileged Docker container; not tested in WSL.

See [INSTALL.md](INSTALL.md) for the full requirements table, tested-on matrix, timings, and troubleshooting.

## Quick start

**You have a box** (your own, or a team box somebody added you to). From a macOS or Linux laptop, in about five
minutes:

1. On your own box, run `frostline serve invite` from your shell there. On a team box the admin runs
   `sudo frostline team add NAME`. Either prints a one-time invite and one install line.
2. Paste the line on your laptop, as yourself. It installs `frostline` and logs in.
3. `frostline mcp install --device NAME` adds Frostline to Claude Code, Codex and Cursor. Restart the agent.
4. `frostline app add MyApp.app`, `frostline up MyApp`, `frostline look`, `frostline tap "Sign in"` (a label your app
   shows). Without a build: `frostline up settings`.

The full path, agent setup and limits: [canon/docs/ALPHA-QUICKSTART.md](canon/docs/ALPHA-QUICKSTART.md).

**You are setting up a box.** Download `install-RELEASE.sh`, `frostline-kit-RELEASE.tar` and `SHA256SUMS` from the
release page, then:

```sh
sha256sum -c --ignore-missing SHA256SUMS && sudo bash ./install-RELEASE.sh --yes --keep-prev    # add --team for several people
frostline doctor
frostline up settings
frostline look --raw
frostline down --all --wait
```

Details: [INSTALL.md](INSTALL.md).

**You want iOS tests in CI.** Copy [the GitHub Actions workflow](canon/ci/examples/ios-on-linux/): your app is built on a
macOS runner, then its XCUITests and a scripted agent drive run on a hosted Linux arm64 runner.

## Status and limits

This is a 0.1 preview. Compatibility, speed and density figures:

Frostline is measured against Apple's iOS 26.5 Simulator on a Mac: the same apps and the same scripted taps, compared by screenshot and accessibility tree. On alpha-4.38.12, 75–77% of comparable steps across 77 apps match the Mac (two full runs: 77.2% and 74.8%; steps spoiled by live content or capture timing are not counted, and counting them as misses gives 69–73%). In a separate ladder of 104 apps, 98–100 launch and stay up, 95–98 respond to input, and the first screen matches the Mac for 44–51 of the 74 apps with a reference capture. The biggest sources of difference are live server data, maps, some graphics engines, and screens captured before an app finishes drawing.

Density, on an 8-vCPU, 31 GiB ARM64 Linux host (`Standard_D8ps_v6`, Ubuntu 24.04, kernel 7.0, software rendering, shared dyld cache ready). Idle figures are from alpha-4.38.18, two runs per point: a light UIKit app (Bark) uses 906 MiB PSS for one device, and 348 and 307 MiB PSS per device at 8 and 16 idle devices (about 400 MiB per device of actual box RAM, counting tmpfs and kernel page tables; 7.5 GiB of box RAM in use at 16 devices). Each idle device takes 0.011–0.026 cores and 200–350 kernel wakeups a second (3.8% of total host CPU at 16 idle devices, `frostline-core` included). Launching Bark takes 6.4 s alone (warm or `--clear-state`), about 6.8 s beside 3 or 7 idle devices under `--cpus auto` (a launch uses every CPU until it is ready; 8.0–8.8 s on 4.38.18, which does not have that yet), and 13–16 s until all are ready for 8 launches at once. By default Frostline allows one device per vCPU, up to what memory holds at 1.5 GiB each after 2 GiB: 8 on this host (alpha-4.38.21 and earlier allow 5; `FROSTLINE_MAX_DEVICES` changes it), and one non-root account holds at most max(8, 2 × devices up) calls at once, never more than 24. Under continuous back-to-back UI driving (`tap`, `look`, `swipe`), measured by an independent verification on a 4.38.12-based build, 8 vCPUs saturate at about 8 active light devices (peak 6.1 operations a second, `tap` p95 2.0 s; up to 32 idle devices fit in RAM), while a heavier Flutter app (LocalSend, about 850–890 MiB of box RAM per device; its home screen animates all the time, so it takes about 1 idle core alone and 0.15–0.17 per device at 16) saturates the host at 4–8 active devices (14.8 GiB of RAM and 32–36% CPU with 16 idle).

What does not work yet: [canon/docs/ALPHA-KNOWN-ISSUES.md](canon/docs/ALPHA-KNOWN-ISSUES.md).

## Security

Read [SECURITY.md](SECURITY.md) before installing on any machine with sensitive data: the installer runs as root, installs the root namespace service (`frostline-nsd`), and runs simulator apps without iOS sandbox confinement.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) for local verification (`umask 002 && python3 canon/ci/pr_check.py`), Conventional Commits, pull-request expectations, and what must never be committed.

## Licensing & Notices

- Frostline's own code is licensed under the **GNU General Public License, version 3 only** (`GPL-3.0-only`); the text is in [COPYING](COPYING).
- [LICENSE](LICENSE) says what that covers and what it does not: changes to third-party code stay under that code's licence, and the Darling core is GPL-3.0 with APSL-2.0 and ISC parts.
- Third-party components and attributions are listed in [THIRD-PARTY-NOTICES](THIRD-PARTY-NOTICES).
