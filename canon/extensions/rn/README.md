# React Native extension files

The guide for `frostline rn` (Metro, backends, Expo and bare React Native) is
[docs/react-native.md](../../../docs/react-native.md). The command's code is in `canon/go/cli/rn`. This folder holds the files
the kit ships for it: `markers.json` and the observer in `observer/`.

`_rn-push` below is a hidden step that our own CI uses, not a supported command yet.

## Embedded JavaScript for release and CI

Run `_rn-push` from a build client with the project's dependencies installed. Use an HTTPS context with install
and drive scopes for a remote device. Register a simulator release shell with `frostline app add PATH --name NAME` before pushing to a device. Use a shell that already
contains the embedded bundle and its asset directories.

```sh
frostline --context ci app add /path/to/MyApp.app --name MyApp --no-warm
frostline --context ci --device ci-1 _rn-push MyApp --shell /path/to/MyApp.app --entry-file index.js
frostline --context ci --device ci-1 _rn-push MyApp --entry-file index.js
```

`_rn-push` prints the native fingerprint. If the fingerprint has no cached shell, build for the iOS
simulator, register it with `frostline app add`, and pass the resulting `.app` with `--shell`. Keep the shell cache between CI runs on the build
client. Pass `--exporter react-native` for the React Native CLI. For Expo, pass the same entry point as the
shell build. Pass project-relative files used by prebuild or config plugins with `--native-input FILE`.
If the shell uses a different embedded layout, supply its `--bundle-path` and `--assets-path`.
The export uses paths relative to the app root, and every exported asset directory must exist in the shell.

The second example uses the shell cache on macOS. On Linux, supply the prebuilt shell so the adapter can read its Xcode and SDK versions. If the shell embeds
Hermes bytecode, pass its matching host compiler with `--hermesc PATH`. The adapter checks the bytecode version
and refreshes Expo Constants when the shell includes its resource bundle. Frostline checks the existing native
Mach-O signatures during add. An HTTPS push tries binary patches against the previous successful build in the same shell cache entry. A CI suite that manages its own simulator launches can use
`_rn-push NAME --shell PATH --hermesc PATH --stage-only`, from the account whose suite uses the app (`--shared` is refused
on a team box).

Native dependency detection uses installed package versions. Pass an explicit `--native-input` for local code
or patches that change a native package without changing its package version.
