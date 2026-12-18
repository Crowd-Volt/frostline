# Density on kit 4.38.36: devices per vCPU

The numbers behind the default admission of 1.5 devices per vCPU. Kit 4.38.36, measured 2026-12-12.

## Method

- One arm64 Linux cloud VM with 8 vCPUs and 32 GiB of memory, running nothing else.
- The sample app is ParityLab (`canon/valtools/paritylab/app/`); every device loops its 9-step flow nonstop.
- The device cap was set by hand for each rung (`FROSTLINE_MAX_DEVICES`), so the box ran 8, 12 and 16 devices.
- A step is one flow step; "cores busy" is box-wide busy time (all but idle and iowait).

## Results (MEASURED, kit 4.38.36)

| devices | flow runs passed | step p50 | step p95 | steps a second | cores busy |
|---|---|---|---|---|---|
| 8 | 181 of 181 | 69 ms | 1496 ms | 13.6 | 5.58 |
| 12 (two runs) | 226 of 226, 229 of 229 | 99-100 ms | 1683-1692 ms | 16.9-17.2 | 7.2 |
| 16 | 236 of 236 | 134 ms | 1843 ms | 17.7 | 7.63 |

Each device held about 700 MiB of active memory running the flow. Throughput levels off past 12 devices: 16 add 3 to 5 %
over 12 at a third more median step time, so kits 4.38.37 to 4.38.42 admitted 1.5 devices per vCPU by default (12 here; 4.38.36 itself admits 1 per vCPU) and 2 per vCPU when the
administrator set `FROSTLINE_MAX_DEVICES=2x`, with memory capping both at 1.5 GiB a device after 2 GiB. Since 4.38.43 a box
admits a device while its CPU and memory have room for it, not up to a count, and `FROSTLINE_MAX_DEVICES` takes only a
number of devices ([capacity](../ALPHA-KNOWN-ISSUES.md#devices-and-sessions)).

## Not measured here

- Box shapes other than 8 vCPUs and 32 GiB; apps other than ParityLab; a heavy app at 1.5 per vCPU.
