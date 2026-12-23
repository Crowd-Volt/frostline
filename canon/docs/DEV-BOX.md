# The dev box: devices beside agents

Dev and test devices run on the dev box itself, next to the agents and checks that make changes. Labs are only for density
work (many devices on one host) and for hosted try-it sessions; hosted try-it never runs on the dev box.

The one rule that makes this safe: every device and the store's memory live in one capped slice, so a device or store spike can
only end devices. It never ends an agent, a PR check or the box. The core stays beside that slice, where the installer puts it.

## Where things run

| What | Where on the dev box | Bound |
|---|---|---|
| every device unit (`ios-linux-app-*`) and launch helper scope (`frostline-helper-*`) | the account's `app-frostline.slice` (cgroup `user@UID.service/app.slice/app-frostline.slice`) | the slice: `MemoryMax`, `MemoryHigh`, `CPUQuota` |
| `frostline-core` | beside that slice (cgroup `user@UID.service/app.slice/frostline-core.service`) | its own unit's `MemoryMax` (3 GB) |
| the store on tmpfs (`/var/lib/frostline-store`) | its pages count against the cgroup that wrote them, so it is written from inside the slice | the slice |
| `canon/ci/pr_check.py` | its own scope, `frostline-pr-check-PID.scope` | its own `MemoryMax` (3 GB by default) |
| agents and anything else heavy | their own scopes: `systemd-run --user --scope -p MemoryMax=16G CMD` or tighter | their own |

The launcher puts every device unit and helper scope in `app-frostline.slice` (`DEVICE_SLICE` in `canon/stack/runner/launch.py`,
`Slice` in `canon/go/internal/devicecg`). The slice has no bound of its own until the box gives it one, as below.

## Set up the slice

Run these as the account that installed Frostline. The numbers are for a box with 96 GiB and 8 CPUs; scale them with the box.

```sh
mkdir -p ~/.config/systemd/user/app-frostline.slice.d
cat > ~/.config/systemd/user/app-frostline.slice.d/50-dev-box.conf <<'EOF'
[Slice]
# devices and the store's tmpfs pages together; the rest of the box stays for agents and checks
MemoryHigh=38G
MemoryMax=40G
MemorySwapMax=0
# 8 CPUs: devices get 6, agents keep at least 2
CPUQuota=600%
EOF
systemctl --user daemon-reload
systemctl --user start app-frostline.slice
```

A device that was started before the slice existed has to be started again to be in it.

Check it: `cat /sys/fs/cgroup/user.slice/user-$(id -u).slice/user@$(id -u).service/app.slice/app-frostline.slice/memory.max`
prints the cap, and `systemctl --user show frostline-core -p ControlGroup` ends in `app.slice/frostline-core.service`.

**Why the core stays out.** A slice at its `CPUQuota` stops until the next tenth of a second, with everything in it. A core inside
stops with the devices, and every command waits for it. Measured on a 16-CPU arm64 box, 6 devices up, the slice held at 600% in every
tenth for a minute, four callers, two rounds each: `frostline device list` took 199 and 200 ms (median) with the core inside, 73 and
73 ms with the core beside it.

An earlier version of this page moved the core into the slice with `frostline-core.service.d/50-dev-box-slice.conf`. To undo it, remove
that file, run `systemctl --user daemon-reload`, and restart `frostline-core.service` while no device is up. With a device up the core
stays where it is, also over a restart: systemd keeps the unit's cgroup as long as it holds the channels to the devices.

**The store.** A tmpfs page is charged to the cgroup of the process that first wrote it, and stays there after that process
ends. A store installed from an agent's shell is charged to the agent's slice. Write it from inside the device slice instead:

```sh
frostline setup --export ~/fl-state.zst      # reading it charges nothing
systemd-run --user --scope --slice=app-frostline.slice \
  sudo bash /opt/frostline/install/install.sh --yes --import ~/fl-state.zst
```

Then `grep ^shmem .../app-frostline.slice/memory.stat` shows the store's size.

## Changing the numbers

`MemoryMax` must cover the store (about 18 GB for iOS 26.5, about 23 GB with the views and the shared cache on the same tmpfs, see
"A container") plus the devices you run at once, measured per device with `frostline stats` or the unit's `memory.peak`. If the host
admin raises the container's memory limit, raise `MemoryMax` and `MemoryHigh` by the same amount and run
`systemctl --user daemon-reload`. A running slice takes the new bound at once, with no restart. Keep `MemoryHigh` about 2 GB under
`MemoryMax`, so the slice is throttled before anything is killed. Keep `CPUQuota` at least 200% under the box's CPU count.

## A container (incus, LXD)

The container's own limits come first. The walls a container hits are in public issue #3. The host sets
`fs.inotify.max_user_instances` and `fs.leases-enable`. ZFS is a local file system for the view cache (`LOCAL_FS` in
`runtime/ui-runtime-inputs/verdicts.py`), but it cannot carry the store there: the store goes on a tmpfs the container mounts itself.

The launch views and the shared cache then belong on that same tmpfs. iOS takes a framework from the shared cache only when the
framework's own file is on the file system of iOS's loader, and the loader is in the account's views. One tmpfs, seen at the four
places Frostline looks:

```sh
RAM=/var/lib/frostline-ram; OWN=~/.local/state/frostline/protected
sudo mkdir -p "$RAM" && sudo mount -t tmpfs -o size=40g,mode=755 frostline "$RAM"
for d in /var/lib/frostline-store /var/lib/frostline-store.a; do
  sudo install -d "$RAM$d" "$d" && sudo mount --bind "$RAM$d" "$d"
done
(umask 077; mkdir -p "$OWN/views" "$OWN/dyld")
for d in "$OWN/views" "$OWN/dyld"; do
  sudo install -d -o "$(id -un)" -g "$(id -gn)" -m 700 "$RAM$d" && sudo mount --bind "$RAM$d" "$d"
done
```

Run it as the account that uses Frostline, before the first install, and again after every restart of the container: a tmpfs is empty
then. So keep a copy of the runtime on the disk (`frostline setup --export`, above), and bring it back with the `--import` line above.
The kit, the apps and their data are on the disk and stay.

The tmpfs holds about 23 GB once the cache is built, for all devices together: 18 GB of store, 3 GB of shared cache, 2 GB of views.
Check it with `frostline wait --for cache-ready`, then `frostline up settings --json`: `cache_admitted` is `true`.
