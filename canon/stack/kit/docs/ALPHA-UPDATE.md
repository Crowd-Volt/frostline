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
2. Runs the new kit's own installer in upgrade mode: it stops your devices and background jobs, keeps the old kit in
   `/opt/frostline.prev`, unpacks the new one into `/opt/frostline`, and keeps everything in `/var/lib/frostline` (the iOS
   runtime, your apps and their data). Setup then reuses the runtime and rebuilds only what the new kit changed.
3. Setup then launches Settings once (the first time this kit is set up on the box) to build the new runtime view and LaunchServices' store,
   and the shared cache rebuilds in the background; launches meanwhile are uncached (about 15 s). `--no-warm` skips that
   launch (the first app does the work instead, and quick launch-and-quit cycles stay slow until one app stays open ~20 s);
   `--warm` also waits for the background cache build.
4. Prints the old and new kit (release, e.g. `canon 4.37.7.1`, and kit hash) and the time taken.

`--rollback` swaps `/opt/frostline` and `/opt/frostline.prev` and re-runs setup for the kit now active. A second
`--rollback` goes forward again. Only one previous kit is kept.

`frostline update` itself lives outside the kit (`/usr/local/lib/frostline/frostline_update.py`, put there by the
installer), so it works whichever kit is active. A box installed with a kit older than the alpha RC has no `update`
command yet: run the new kit's installer once (`sudo bash ./install-canon4.37.7.1.sh --yes --kit KIT.tar`), or its updater directly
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
