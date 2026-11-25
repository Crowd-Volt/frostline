# Frostline update (for agents)

Move to a fixed kit in one command, and roll back if it's worse.

```
frostline update --from ./frostline-kit.tar --sha256 HEX
frostline update --from https://host/kit.tar --sha256 HEX       # --sha256 is REQUIRED for a URL
frostline update --rollback
frostline update --list
```

Run it from your own (admin) account on an installed box, and do NOT put `sudo` in front of it (it refuses and says so):
it calls `sudo` itself for `/opt/frostline`, and asks for your password
if your sudo does.

## What it does (installed box)

1. Refuses on a bad `--sha256` or a tarball that is not a sealed Frostline kit (nothing is installed).
2. Stages the new kit in `/opt/frostline-kits` and points `/opt/frostline` at it. The installer stops
   the background cache worker and runtime prefetch for the switch. Running devices keep their kit after the one-time
   migration to versioned installs. Setup reuses the shared state in `/var/lib/frostline`, including the iOS runtime, apps and app data.
3. Setup prepares the shared launch inputs for the active kit. The cache worker launches Settings with those inputs to
   build the shared cache. Team updates wait until the cache is admitted. If warming fails or times out, the installer
   restores the old active kit and its rollback target, keeps the staged kit for retry, and exits with
   `update not applied: cache warm failed`. If automatic restoration fails, the installer reports it and prints the log path.
   On a single-user box, `--warm` waits for the cache and `--no-warm` skips setup's initial launch. Team updates require
   an installer that supports cache warm-up and refuse `--no-warm` before making changes.
   The team update runs as a systemd service and keeps going after the admin disconnects. If the service itself is
   interrupted, the next installer or update restores the previous kit before making further changes. The warm-up
   prints progress every 15 seconds and waits up to 2,700 seconds (45 minutes) by default. A box admin
   can set a host-wide override by putting one integer from 1 to 7200 in
   `/etc/frostline/update-warm-seconds`. Use a root-owned regular file that only root can write.
   This applies to the installer, `frostline update`, and the team rollout. An explicit
   `--warm-timeout SECONDS` takes precedence for that update.
4. Prints the old and new kit (release, e.g. `canon 4.37.9.1`, and kit hash) and the time taken.

`--rollback` swaps the active and previous kit, then re-runs setup. On a team box it completes without waiting for a
shared-cache build. A second `--rollback` goes forward again.
On versioned installs, the rollback target is `/opt/frostline-kits/prev`.

`frostline update` itself lives outside the kit (`/usr/local/lib/frostline/frostline_update.py`, put there by the
installer), so it works whichever kit is active. A box installed with a kit older than the alpha RC has no `update`
command yet: run the new kit's installer once (`sudo bash ./install-canon4.37.9.1.sh --yes --kit KIT.tar`), or its updater directly
(`tar -xf KIT.tar ./stack/tools/frostline_update.py && python3 stack/tools/frostline_update.py update --from KIT.tar --sha256 HEX`).

## Lab trees (a user-owned kit, e.g. `~/c432`)

Kits are unpacked next to the active kit (`~/.c432.kits/`), never over it; `current`, `prev` and `prev2` are symlinks;
only `derive` runs when the kit's recipe changed. Run the active kit with `<kits>/current/bin/frostline` (`update --list`
prints it).

## Disk

Each kit has its own runtime views (about 0.5 GB each). Setup and `update` keep the active kit's views, the last two
kits' and the one the next view build reuses, and remove the rest (`frostline _views-gc --dry-run` shows what would go).

## Rules

- Kits never carry the runtime or Apple files; the URL is wherever you placed the tarball (Frostline hosts nothing).
- No recursive chmod/chown of kit or view trees; the sealed base layer is shared, never relinked by `update`.
