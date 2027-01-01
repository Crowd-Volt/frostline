# Frostline update (for agents)

Move to the newest release in one command, and roll back if it's worse.

**To move to the newest release**, run `frostline down --all` in each account that uses Frostline, then `frostline update`. It says which version comes and how much it downloads, and asks once. Off a terminal (an agent, a script) it changes nothing without `--yes`: the kit is the whole machine's, so a person decides it. Then it checks the release against the release key that the kit you run carries, and upgrades in place; `frostline update --rollback` goes back. On the newest release already, it says so and changes nothing. An update while a device is still up is refused before the download and names the device.
A kit that is no release (your own build) and one newer than the newest release stay as they are.
**Nothing updates by itself.** Once a day the clean-up job asks GitHub which release is the newest, and the next `frostline up` says so in one
line, once a day, when it is newer than this machine's. The word `off` in `/etc/frostline/update-look` turns the look off.
Up to 0.3.0, `frostline update` asks for `--from`: run the install line again there (`curl -fsSL https://frostline.sh | bash`). It does the same.

```
frostline update                                                 # asks once; --yes off a terminal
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
   It also refuses, before any other kit's installer runs, while a device is up on this box: yours or, on a team box, any
   member's, an idle (parked) one included. The active kit checks that, as root, for every account in the team registry;
   free warm-pool standbys are ended first. The refusal names each device and account and the command that stops them:
   run it as each account named, then update (or `--rollback`) again. An older target kit's installer may have no such check, so this one
   comes first.
   It refuses, too, when the disk has too little room: what every launch asks to find free (10 GB, or what the administrator set
   on the core as `FROSTLINE_MIN_FREE_GB`), the kit, the build of a shared cache when none of this kit is there (5.6 GB; 3.3 of them stay), and the view of
   iOS's resources that its first start builds (2.1 GB; not counted when a kit on the machine has the same files that make it),
   about 19 GB in all. Short of that, kits older than the previous one go first. The previous kit's shared cache goes only when that is enough,
   at the moment the update really starts; that kit itself stays, so `--rollback` still works. Else the refusal names both
   numbers, what can go, and the command that removes it. A rollback is never refused for room. Only the disk that holds the
   account's state folder is asked; a store or a kit folder on another disk is not. All of this comes before the service is held for the
   switch, so phones start as before after a refusal. A late one (the disk filled up while the update got ready) has already ended the
   free warm-pool standbys and the background cache job, and says whether the previous kit's shared cache went.
2. Stages the new kit in `/opt/frostline-kits` and points `/opt/frostline` at it. The kit is written out to the disk before the link
   moves, so a power cut leaves either the old kit or a whole new one. The installer stops
   the background cache worker and runtime prefetch for the switch. Running devices keep their kit after the one-time
   migration to versioned installs. Setup reuses the sealed iOS runtime from the shared store and keeps each account's apps and app data in `~/.local/state/frostline`.
3. Setup prepares the shared launch inputs for the active kit. The cache worker launches Settings with those inputs to
   build the shared cache in the background. `update` does not wait for it: until it is done, launches run without the
   shared cache (`frostline wait --for cache-ready` waits for it). `--warm` makes `update` wait for the warm-up, up to
   900 seconds (`FROSTLINE_UPDATE_WARM_S` changes that); `--no-warm` skips setup's first launch. There is no separate
   team path: on a team box the installer moves every member's core to the new kit the same way.
4. Prints the old and new kit (release and kit hash) and the time taken: words on a terminal, one JSON object with `--json`
   or off a terminal. When the installer's self-test fails after the switch (exit 4), the new kit stays active, the failed checks are
   named, and the last line is the way back (`frostline update --rollback`). The first start of iOS on the new kit is part of the
   self-test:
   - It ended without a home screen: the self-test failed.
   - It ran out of time (7 minutes): it is tried once more. After a second timeout the exit is 4 as well, but the machine may be the reason,
     so the lines say how far iOS came and how busy the machine was. The next step is `frostline up settings`; the way back comes second.
   - It found no place or no memory, somebody ended it, or the core restarted: that is not held against the kit.

   When only the disk is too full for a phone, the exit is 4 too, and the last line is what makes room. An installer that speaks to a
   terminal while `--json` goes elsewhere is not read: `next` is then what `frostline doctor` advises.
   `frostline update` always keeps the previous kit. The install line removes it only once a phone has started on the new one.

The updater that runs is the one the active kit installed. An update that starts from 0.2.0 or older therefore takes any failure for an
installer that broke off, and prints its own JSON line after the installer's last line. The room check, the flush and the self-test
come with the new kit's installer and hold for that update too.

`--rollback` swaps the active and previous kit, then re-runs setup. A kit made from a clone never takes the previous place from a release: from the second clone on, the way back is still the release. Like an update, it waits for the shared cache only
with `--warm`. A second `--rollback` goes forward again. After an update that was killed or lost the power before it switched,
`--rollback` keeps the active kit, puts what is left of that update right, and says so.
On versioned installs, the rollback target is `/opt/frostline-kits/prev`.

`frostline update` itself lives outside the kit (`/usr/local/lib/frostline/frostline_update.py`, put there by the
installer), so it works whichever kit is active. On a laptop that has logged in to a box, `frostline update` does
something else: it replaces the laptop's program with the build that the box serves.

## Disk

Each kit has its own runtime views (about 2.1 GB of own files each, per account and iOS). Setup and `update` keep the views an
installed kit (the active one, its rollback targets) can use, the one the next view build reuses and any view in use or used in the
last hour, and remove the rest. Views in the shared store go the same way once their kit is gone. The newest shared cache of a kit that
is gone and the view it was made with stay until the new kit has made a cache of its own, which starts from it; then they go
by themselves. `frostline gc` lists what is left.

A shared cache (3.3 GB; its build needs 5.6 GB) is made or taken over only when the disk still holds what every launch asks to find free (10 GB); else
launches run without it, and `frostline doctor` says so and names the `frostline gc` command that makes the room. That one
removes the caches no installed kit uses, then the previous kit's, then the oldest records of ended sessions.

## Rules

- Kits never carry the runtime or Apple files. `--from` takes a kit tarball you downloaded (a release's `frostline-kit-*.tar`,
  with `--sha256` from its `SHA256SUMS`) or built, for a machine without a network or a version you choose.
- No recursive chmod/chown of kit or view trees; the sealed base layer is shared, never relinked by `update`.
