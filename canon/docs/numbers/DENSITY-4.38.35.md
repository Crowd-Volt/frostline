# Density on kit 4.38.35

The density numbers the README and docs/install.md quote. Kit 4.38.35 (kit id `0e97152854ae`), measured 2026-12-12.

## Method

- One arm64 Linux cloud VM with 8 vCPUs and 32 GiB of memory, running nothing else.
- The sample app is ParityLab, the fixture app in `canon/valtools/paritylab/app/`, built for the arm64 iOS simulator.
- The script is [the bench](../../ci/examples/bench/) with its default options:
  `bash canon/ci/examples/bench/bench.sh --app ParityLab.app --price-per-hour P`. Its README says what each number is.
- The per-account device cap was raised for the run so that only the box's own admission rule applied. The kit admits one
  device per vCPU, so 8 is the most this box runs; a rung of 12 devices was refused with `full`.
- Two runs, compared with `bench.sh --compare --tolerance 10`. Every number below held within 10 % between the two runs,
  except idle CPU per device, box-wide.

## Results (MEASURED unless marked)

| number | run A | run B |
|---|---|---|
| devices running the flow at once, every flow run passing | 8 | 8 |
| first frame, warm, median of 5 | 6.21 s (one slow sample, see below) | 6.16 s |
| first frame, cold (first `up` after install, box not rebooted) | 6.21 s | 6.19 s |
| first frame with 8 devices started at once | 14.0 s | 14.3 s |
| memory per idle device (drop in the box's `MemAvailable`) | 574 MiB | 551 MiB |
| memory per device running the flow | 705 MiB | 685 MiB |
| CPU per idle device, box-wide | 0.022 cores | 0.016 cores |
| CPU per idle device, the device's own processes | 0.013 cores | 0.012 cores |
| CPU per device running the flow | 0.741 cores | 0.738 cores |
| flow step time, 95th percentile, at 8 devices | 1500 ms | 1493 ms |
| devices per vCPU (INFERRED) | 1.0 | 1.0 |

Run A's fifth warm sample (10.5 s) came right after the kit's background pass downed its own device. The bench now waits
for the box to settle after each background wait; run B had that.

The three first-frame rows come from the launch's own clock (`boot.first_frame`). It starts when the launch step's own program starts, after
the command itself and the service's part, so a person waited longer than these say. The bench reports that wait since then, as `start_*`.

## Not measured here

- Box shapes other than 8 vCPUs and 32 GiB.
- Apps other than ParityLab.
- A cold boot after a reboot.
