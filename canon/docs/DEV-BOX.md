# The dev box: devices beside agents

Dev and test devices run on the dev box itself, next to the agents and checks that make changes. Labs are only for density
work (many devices on one host) and for hosted try-it sessions; hosted try-it never runs on the dev box.

The one rule that makes this safe: every device, the core and the store's memory live in one capped slice, so a device or
store spike can only end devices. It never ends an agent, a PR check or the box.

## Where things run

| What | Where on the dev box | Bound |
|---|---|---|
| `frostline-core`, every device unit (`ios-linux-app-*`) and launch helper scope (`frostline-helper-*`) | the account's `app-frostline.slice` (cgroup `user@UID.service/app.slice/app-frostline.slice`) | the slice: `MemoryMax`, `MemoryHigh`, `CPUQuota` |
| the store on tmpfs (`/var/lib/frostline-store`) | its pages count against the cgroup that wrote them, so it is written from inside the slice | the slice |
| `canon/ci/pr_check.py` | its own scope, `frostline-pr-check-PID.scope` | its own `MemoryMax` (3 GB by default) |
| agents and anything else heavy | their own scopes: `systemd-run --user --scope -p MemoryMax=16G CMD` or tighter | their own |

The launcher puts every device unit and helper scope in `app-frostline.slice` (`DEVICE_SLICE` in `canon/stack/runner/launch.py`,
`Slice` in `canon/go/internal/devicecg`). The slice has no bound of its own until the box gives it one, as below.

## Set up the slice

Run these as the account that installed Frostline. The numbers are for a box with 96 GiB and 8 CPUs; scale them with the box.

```sh
mkdir -p ~/.config/systemd/user/app-frostline.slice.d ~/.config/systemd/user/frostline-core.service.d
cat > ~/.config/systemd/user/app-frostline.slice.d/50-dev-box.conf <<'EOF'
[Slice]
# devices, core and the store's tmpfs pages together; the rest of the box stays for agents and checks
MemoryHigh=38G
MemoryMax=40G
MemorySwapMax=0
# 8 CPUs: devices get 6, agents keep at least 2
CPUQuota=600%
EOF
cat > ~/.config/systemd/user/frostline-core.service.d/50-dev-box-slice.conf <<'EOF'
[Service]
Slice=app-frostline.slice
EOF
systemctl --user daemon-reload
systemctl --user start app-frostline.slice
frostline down --all                       # devices started before the slice existed
systemctl --user restart frostline-core.service
```

Check it: `systemctl --user show frostline-core -p ControlGroup` ends in `app-frostline.slice/frostline-core.service`, and
`cat /sys/fs/cgroup/user.slice/user-$(id -u).slice/user@$(id -u).service/app.slice/app-frostline.slice/memory.max` prints the cap.

**The store.** A tmpfs page is charged to the cgroup of the process that first wrote it, and stays there after that process
ends. A store installed from an agent's shell is charged to the agent's slice. Write it from inside the device slice instead:

```sh
frostline setup --export ~/fl-state.zst      # reading it charges nothing
systemd-run --user --scope --slice=app-frostline.slice \
  sudo bash /opt/frostline/install/install.sh --yes --import ~/fl-state.zst
```

Then `grep ^shmem .../app-frostline.slice/memory.stat` shows the store's size.

## Changing the numbers

`MemoryMax` must cover the store (about 18 GB for iOS 26.5 with its cache) plus the devices you run at once, measured per
device with `frostline stats` or the unit's `memory.peak`. If the host admin raises the container's memory limit, raise
`MemoryMax` and `MemoryHigh` by the same amount and run `systemctl --user daemon-reload`. A running slice takes the new bound at
once, with no restart. Keep `MemoryHigh` about 2 GB under `MemoryMax`, so the slice is throttled before anything is killed.
Keep `CPUQuota` at least 200% under the box's CPU count.

## A container (incus, LXD)

The container's own limits come first. The walls a container hits are in public issue #3. The host sets
`fs.inotify.max_user_instances` and `fs.leases-enable`. The store goes on a tmpfs the container mounts itself. ZFS is a local
file system for the view cache (`LOCAL_FS` in `runtime/ui-runtime-inputs/verdicts.py`).
