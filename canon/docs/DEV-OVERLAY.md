# Local developer overlays

The installed `frostline` command does not offer overlays: it refuses `--dev-overlay` for every caller, whatever the user ID,
and the setup below does not change that. This page describes what the launch code under the command accepts and checks. To see a
changed part on a device, say in your pull request which one needs it, and a maintainer runs it from a kit built with the change.

On a dedicated single-user development host, install the kit with `install.sh --user DEVELOPER`
using the developer's existing Linux account. As root, create the regular file
`/etc/frostline/dev-overlay-uid` containing that account's numeric UID followed by a newline.
Use owner root and mode 0644. As the developer, run a normal `frostline up APP` and
`frostline down` to prepare the launch's shared resource view.

Build the replacement artifacts for the installed kit's ABI and the launch variant you will use. In an
overlay directory owned by the developer, put `manifest.json` and one or more of these files.

| Manifest role | Filename |
| --- | --- |
| `display_host` | `DisplayHost` |
| `ui_observer` | `LinuxUIObserver.dylib` |
| `indium_metal` | `libFrostlineIndiumMetal.dylib` |
| `uikit_mark` | `LinuxUIKitMark.dylib` |
| `sim_framebuffer` | `FrostlineSimFramebuffer.dylib` |
| `ax_lookup_cache` | `LinuxAXLookupCache.dylib` |
| `job_identity` | `FrostlineJobIdentity.dylib` |
| `network_state` | `FrostlineNetState.dylib` |
| `ax_systemwide` | `FrostlineAXSystemWide` |
| `daemon_diag` | `LinuxDaemonDiag.dylib` |
| `location_sim` | `frostline-locationsim` |
| `xpc_service_role` | `FrostlineXPCServiceRole.dylib` |
| `hosted_tree` | `FrostlineHostedTree.dylib` |
| `extension_registry_daemon` | `LinuxExtRegistry.dylib` |
| `webkit_bridge` | `FrostlineWebKitBridge.dylib` |

Use the full `content_sha256` from the installed kit's `stack/KIT-FILES.json`. For each
file, use its lowercase SHA-256 from `sha256sum`.

```json
{
  "schema": "frostline-dev-overlay/1",
  "abi": "arm64-ios-simulator",
  "kit_content_sha256": "<64 hex digits>",
  "artifacts": {
    "display_host": "<64 hex digits>"
  }
}
```

As root, make `/opt/frostline-dev-overlays` mode 0755 and owned by root. Create a
private subdirectory owned by the developer for each overlay. Supply that subdirectory
to the CLI. Keep the source tree outside guest output mounts. Bind mounts and other
mount crossings in the source tree are refused. Files must be regular and have one link.
Keep
the files and directories free of group or world write access. The directory contains
exactly the manifest and the listed files.

The launch code takes an overlay as `--dev-overlay DIR up APP`, directly on the host as the configured developer; the installed
command refuses these words (see the top of this page).
Use `--variant indiummetal` on `up` when supplying Indium for an app that does not already
enable it. Indium needs the host's `libllvm19` and `libdrm2`, which the installer adds from apt in the
background. Each overlay launch requires an
existing resource view and can reuse an admitted dyld cache. After changing an artifact,
update its digest, run `frostline down`, and start another overlay launch.
Overlays use ephemeral app and device state. Shared shader caches and the host MSL compiler are disabled. Each generation requires a new local
`up`. Standby, warm claims, relaunch and saved-data import, clearing or takeover are
unavailable in overlay sessions.

The launch result and `frostline status` show the requested and applied artifact SHA-256
maps under `dev_overlay`. Readiness requires an exact match. This proves which artifacts
were installed for the launch. For on-demand jobs, invoke the job to exercise the artifact.
The native result also records the DisplayHost generation when DisplayHost is replaced.
The worker and systemd teardown remove the private snapshot.

## Build one artifact

On the build host, use a Frostline checkout matching the installed kit, with the
kit's pinned simulator SDK and toolchain at the paths used when it was built.
Use `result.json` from a normal installed-kit launch with the intended app and variant.
The launch must have recorded the artifact you want to rebuild. The builder verifies
each recorded recipe against the configured installed kit's root-owned inventory and
uses that kit's pinned compiler and linker paths. Run it without sudo from a checkout
with link-free inputs. The machine operator supplies the trusted toolchain and SDK.

```sh
python3 canon/stack/kit/dev_build.py display_host /path/to/result.json ~/overlays/my-edit
```

The command uses the kit's recorded compiler and linker arguments. It builds
only the objects needed by the selected link step in a temporary directory in
the overlay directory. It replaces the named artifact after the link succeeds.
Run `sha256sum` again and update the manifest, then copy the overlay directory to the box, below
`/opt/frostline-dev-overlays` (the CLI refuses an overlay anywhere else), before launching. For Indium, build the layer with
`canon/stack/kit/build_ours.py` (`toolchain`, `fetch`, then `build --sdk ... --layer-stamp`): it sets every input
`runtime/indium-metal/build.sh` requires from `ours.lock.json`. build.sh has no defaults and stops when one is missing.

The app launcher, device host and in-process provider are built into
`DisplayHost`. The separately inserted hosted observer is `hosted_tree`.
Each helper follows the launch variant's existing enablement conditions.
Darling core executables and libraries, runtime additions and the dyld shared
cache are outside the overlay manifest.

LaunchServices registration is excluded because a warm launch can skip the executable.
For registration changes, replay the registration compile and link in a private proof
kit and exercise cold registration without publishing a stock store.
