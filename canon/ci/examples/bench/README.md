# Frostline bench

One script that measures, on your own arm64 Linux box:

1. **Time to start**, cold and warm: how long a person waits from typing `frostline up` until the app is on screen and ready.
2. **Density**: how many devices the box runs at once while each repeats a small UI flow, and what each costs in RAM and CPU.
3. **Cost per working phone-hour** at a price **you** give. The bench has no prices built in.

It prints a table and writes a JSON record. Every number carries a label and its drift:

- **MEASURED**: read in this run from the script's own clock, a `frostline` reply or `/proc`, or a median or difference of such readings.
- **INFERRED**: computed from measured numbers plus your input or a stated assumption, for example cost (your price
  divided by working phones) or devices per vCPU (assumes the ratio holds on other box shapes).
- **drift**: how far the number can move, such as the spread over repeated samples, the gap to the next ladder rung,
  or "unknown: one sample". To see how a number holds across runs, run the bench twice and use `--compare`.

## What you need

- An arm64 Linux box with a Frostline kit installed ([docs/install.md](../../../../docs/install.md)), and no devices of yours up.
  Use a box that does nothing else while the bench runs: other load shows up in the per-device numbers.
- `jq` (`sudo apt-get install -y jq`), bash 4 or later, and awk.
- An iOS simulator build (`.app`) of the sample app below, or of your own app plus a flow for it.

## The sample app

The documented numbers use **ParityLab** (`dev.frostline.parity.lab`), the open fixture app under
[`canon/valtools/paritylab/app/`](../../../valtools/paritylab/app/). Build it once on a Mac with Xcode:

```sh
xcodebuild -project canon/valtools/paritylab/app/ParityLab.xcodeproj -scheme ParityLab \
  -sdk iphonesimulator -arch arm64 -configuration Debug -derivedDataPath dd build
# the build is dd/Build/Products/Debug-iphonesimulator/ParityLab.app: copy that folder to the box
```

[`flow.yaml`](flow.yaml) is the flow each device repeats: it opens the Tabs screen, switches through three tabs and
goes back home (nine steps: four taps, each followed by a check of an accessibility identifier, after a first check). To bench your own app, pass `--app` and
`--flow` with a flow of your own in the same YAML format (`frostline test flow --dry-run FILE` checks the file).

## Run it

```sh
bash bench.sh --app ~/ParityLab.app --price-per-hour 0.80
```

`--price-per-hour` is what one hour of the box costs you: your cloud's list price for the box shape, a reserved
or spot price, or your own hardware's cost spread over its life. `--currency` changes the label (default USD). A
full run takes about 30 to 45 minutes on an 8-vCPU box with the default ladder.

| Option | Default | What it changes |
| --- | --- | --- |
| `--warm-runs N` | 5 | warm starts to time |
| `--ladder LIST` | 1,2,4,6,8,12,16 | device counts to try, ascending; the ladder stops at the first rung that fails |
| `--baseline-seconds S` | 10 | how long the box is read before each rung starts its devices |
| `--idle-seconds S` | 60 | how long each rung sits idle before the idle numbers are read |
| `--flow-seconds S` | 180 | how long each device repeats the flow at each rung |
| `--p95-bound-ms MS` | 3000 | a rung passes only if the 95th percentile flow step time is at most this |
| `--reserve-mib MIB` | 10% of RAM, at least 2048 | the bench never starts a rung it expects to leave less RAM than this |
| `--settle-seconds S` | 20 | the wait after a background wait or a rung's downs before the next up or baseline, and after a rung's ups before the idle window |
| `--background-wait S` | 900 | how long the bench waits for the kit's own background work to end before each step |
| `--skip-cold`, `--skip-ladder` | | leave out the cold start, or the whole ladder |
| `--out DIR` | `./bench-UTCSTAMP` | where `bench.json`, `table.txt` and every raw reply go |

## What each step does

1. **Preflight.** Reads vCPUs (`nproc`), RAM and kernel from `/proc` and `uname`, and the kit release from
   `frostline version`. It refuses to start while `frostline device list` shows devices of yours up.
2. **App.** `frostline app add APP` when `--app` is a folder, otherwise uses the name of an app already added.
3. **Cold start.** The first `frostline up` of the run, on device `bench-1`, then `down`. It is really cold
   only on the first run after a reboot or after adding a new build. The record says which case it was
   (`condition`). One sample, so its drift is unknown: reboot, run again, and `--compare` the two records.
4. **Warm start.** `up` and `down` N more times. The value is the median, the drift is the spread (max minus min, as a
   percent of the median).
5. **Density ladder.** For each count N: `--baseline-seconds` of baseline readings, then N devices (`bench-1` to `bench-N`) started at
   once. Then `--idle-seconds` of idle readings plus one `frostline frame stats` per device, then `--flow-seconds` with
   every device repeating the flow (`frostline test flow`), then `down`. A rung **passes** when every device came up,
   every device finished at least one flow run, every flow run passed, and the p95 step time is within the bound.
   One failed flow run fails the rung: "working" means every run passed. If a rung fails on a flake, run the bench
   again and `--compare` the two records. The ladder stops at the first rung that fails, or before a rung that would
   cut into the RAM reserve. On a team box your account may run at most a set number of devices at once: an admin
   raises that with `frostline team`, and the refusal is recorded as the rung's reason. The record names why the
   ladder stopped (`ladder_stop_kind`): `flow` (flows failed or were too slow, so the box limit lies below that rung),
   `full` (the kit refused an `up` because the box already holds as many devices as it admits, for example 1.5 per CPU,
   and the bench's own devices fill it: `working_phones` then has `at_most`, the count the kit admits, and the counts
   between the top passing rung and it were not tried), `up` (another refusal or failure: your account's slot cap, a
   memory refusal while devices start together, or a box partly held by other people's devices), `window` (no usable flow results: lengthen `--flow-seconds`), or `guard` (the next rung was not tried). A
   `flow` or `full` stop bounds the box from above. After `up`, `window` or `guard`, `working_phones` is a floor.

**Two clocks for a start.** `start_*` is what a person waits: the script's own clock, from the `frostline up` command to
its end, when the app is on screen and ready. Compare this one with another tool. `first_frame_*` is `boot.first_frame`
from `frostline up --json`, the launch's own clock. It starts when the launch step's own program starts, so the command
itself, the service's part and that program's start come before it, and it ends with the first app frame. On a slow disk
just after a reboot that is several seconds after the command. It is there to compare one Frostline kit with another. A
record from before the bench had `start_*` holds the second clock alone, and for the cold start also `wall_s`, which is
the first.

The memory and CPU readings are box-wide: `MemAvailable` from `/proc/meminfo` and busy time (all but idle and
iowait) from `/proc/stat`, sampled every 2 s. A per-device number is the change against the rung's baseline divided
by N. `frame stats` RSS is kept as well. It counts pages that devices share in every device, so it reads higher
than the box-wide number. Memory and idle CPU per device are read at the top passing rung (else the biggest rung
measured), and `at_devices` says which.

Two things on the box would otherwise land in these windows, and the bench waits them out:

- **The kit's background work.** The first launch of a newly added build leaves a load-order recording due. It starts
  once no device was used for 5 minutes, on a device of its own, and until then nothing runs (`wait` answers and names
  it in `seen.recording_due`); an update can start a shared-cache build too. Before the cold up,
  the warm ups and each rung's baseline, the bench runs `frostline wait --for background-idle` for up to
  `--background-wait` seconds. The record keeps what it saw (`background`, and each rung's `background`). If the work
  is still running at the timeout, the bench measures anyway, logs it, and each number read at that rung carries
  `background_idle: false`.
- **Launch and teardown.** A device keeps working for some seconds after its first frame, and a box keeps freeing
  memory and CPU for some seconds after a `down` (the background pass ends by downing its own device). The bench waits
  `--settle-seconds` after each background wait, so before the cold up, each warm up and each rung's baseline, and after
  a rung's ups before its idle window.

`idle_cores_per_device` is a box-wide number: it includes host work done for the devices, such as `frostline-core`'s.
`idle_device_process_cores_per_device` is the other view: the median `total_cpu_pct` from `frame stats` for each idle
device, which counts only the device's own processes. The gap between the two is roughly the host's share: the two are
read in different windows (5 s per device just after the idle window, against the mean over the idle window).

If you stop the bench (Ctrl-C), it stops the `frostline` calls it started and downs the devices it started.

## The numbers

| Number | Label | How |
| --- | --- | --- |
| `start_cold_s` | MEASURED | the cold up above, from the command to its end |
| `start_warm_s` | MEASURED | median of the warm ups, from the command to its end |
| `start_under_load_s` | MEASURED | median of the ups at the top passing rung, started at once, from the command to its end |
| `first_frame_cold_s`, `first_frame_warm_s`, `first_frame_under_load_s` | MEASURED | the same starts on the launch's own clock, which starts later (two clocks, above) |
| `working_phones` | MEASURED | the most devices at a passing rung; drift: the true count is below the failing rung |
| `idle_mib_per_device`, `active_mib_per_device` | MEASURED | drop in `MemAvailable` per device, idle and while flows run |
| `frame_stats_rss_mb_per_device` | MEASURED | median `total_rss_mb` of `frame stats` per device, idle |
| `idle_cores_per_device`, `active_cores_per_device` | MEASURED | busy CPU per device, idle and while flows run, box-wide (host work included) |
| `idle_device_process_cores_per_device` | MEASURED | median `total_cpu_pct` / 100 of `frame stats` per idle device: the device's own processes only |
| `step_ms_p95` | MEASURED | p95 of every flow step time at the top passing rung |
| `devices_per_vcpu`, `devices_per_gib` | INFERRED | `working_phones` over vCPUs or GiB of RAM |
| `cost_per_phone_hour` | INFERRED | `--price-per-hour` / `working_phones`; drift from the rung gap |
| `idle_devices_by_memory` | INFERRED | (MemAvailable before the first rung - reserve) / `idle_mib_per_device`: memory only, ignores CPU and slot caps |

`bench.json` holds the host (arch, vCPUs, RAM, kernel, OS, CPU model; no host name), the kit release, every input, each
number above with `value`, `unit`, `label`, `drift` and `how`, and the full ladder with each rung's readings.

## Compare two runs

```sh
bash bench.sh --compare run1/bench.json run2/bench.json --tolerance 10
```

This prints each number from both runs, how far it moved, and `holds` or `MOVED`. A number is worth quoting when it
holds across two runs on the same kit.

## Test the script without a box

```sh
bash test/run.sh
```

This runs `bench.sh` against [`test/fake/frostline`](test/fake/frostline), a stand-in CLI that answers like a kit. It
checks the table and the JSON shape, the labels, the price input, and the memory arithmetic (against a fake `/proc` whose
MemAvailable drops 1 GiB per device). It also checks a failing rung, a refused device, the memory guard, background work that does not end, an interrupt
during a slow `up`, and `--compare`.
