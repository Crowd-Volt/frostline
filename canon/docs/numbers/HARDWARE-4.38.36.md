# How many devices a box runs: 8 GiB, 16 GiB and 32 GiB (kit 4.38.36)

Measured 2026-12-13 on kit 4.38.36 with our sample app (ParityLab) and [the bench](../../ci/examples/bench/). Every box
is an Azure arm64 VM with 8 vCPUs. The 16 GiB box is a real `Standard_D8pls_v6`. The 32 GiB box is a
`Standard_D8ps_v6`. The 8 GiB box is a `Standard_D8ps_v6` booted with `mem=8G`. The real 8 GiB shape has 4 vCPUs, and it
was not measured. Everything here is one run per row unless it says otherwise. Real apps use more memory than this
sample app.

## Answer

| Box | Devices by default | Most that ran, every step passing (limit raised) | What runs out first |
| --- | ---: | ---: | --- |
| 8 GiB | 3 | 6 | memory: a shared-cache rebuild with 3 devices up was killed by the kernel |
| 16 GiB | 8 | 16 | CPU: 8 vCPUs saturate from about 12 busy devices |
| 32 GiB | 8 | 16 | CPU, the same as 16 GiB |

At list price (eastus2, on demand) the 16 GiB box costs $0.248 an hour and the 32 GiB box $0.281, so 16 GiB is about
12% cheaper.

## Devices running a UI flow at once

Each cell: box memory used at the peak (GiB) / memory per busy device (MiB) / step p95 (ms).

| Devices | 32 GiB | 16 GiB | 8 GiB |
| ---: | --- | --- | --- |
| 1 | 1.7 / 827 / 1448 | 1.4 / 716 / 1450 | 1.4 / 744 / 1459 |
| 3 | not run | not run | 2.9 / 732 / 1478 (the default limit) |
| 4 | 4.1 / 784 / 1470 | 3.4 / 673 / 1466 | 3.5 / 714 / 1469 (limit raised) |
| 6 | not run | not run | 5.0 / 726 / 1475 (limit raised, 2.8 GiB free) |
| 8 | 6.8 / 742 / 1488 | 6.2 / 693 / 1484 | 6 of the 8 came up |
| 12 | 9.5 / 720 / 1673 | 9.2 / 719 / 1665 | not run |
| 16 | 12.1 / 704 / 1923 | 11.7 (3.9 free) / 699 / 1932 | not run |

On the 16 GiB box an idle device took 535 to 585 MiB, and a busy one 0.5 to 0.8 of a core. No box used swap, and no
device was killed for memory in any row.

## Install and the shared cache

On 16 GiB a fresh install took about 2.7 GiB at its peak, and the shared-cache build on an idle box took about 5 GiB for
170 s. On 8 GiB the same build took 231 s.

The shared cache can be rebuilt while devices run, for example by an update. On 16 GiB with 8 busy devices it finished
in 429 s, with 4.0 GiB left free at the lowest. Near its end 5 of the 8 devices missed a step at the same moment (the 32
GiB box, under the same test, missed none). On 8 GiB with 3 busy devices, the kernel killed the build after about 9.5
minutes. The devices kept running and launches stayed uncached until `frostline setup` ran again. Stop your devices
before you update Frostline.
