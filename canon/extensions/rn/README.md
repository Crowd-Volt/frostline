# React Native development on Frostline

Use a simulator development build registered with `frostline add`. Start Metro on the machine running the extension.

```sh
npx expo start --dev-client --host localhost --port 8081
```

From a second shell, launch the registered build. Select a device you own and a label from your app's first screen.

```sh
frostline --device my-device rn up MyApp --port 8081 --wait-for "Home"
```

The command prints launch JSON and stays attached while the device session is live. While it runs, use another terminal to inspect the front, reload the app, or shut down the device.

```sh
frostline --device my-device rn status
frostline --device my-device rn reload
frostline --device my-device down
```

The extension passes ordered launch arguments through `up --app-arg`. These launches bypass the warm standby. The extension sends dev-menu defaults without opening the registry's app directory. Supply additional `--app-arg=VALUE` flags after the defaults to override them. Keep URL userinfo, queries, and fragments out of launch arguments.

For an SSH context, run the Frostline client on the Mac or Linux machine that runs Metro. Install it there with `ssh YOU@BOX frostline client --script | sh -s ssh://YOU@BOX`. Installing the client installs programs supplied by the box on your machine, including the extension from its release. Check the installed release and extensions with `frostline --client-version`.

```sh
frostline --context my-box --device my-device rn up MyApp --wait-for "Home"
```

The packager stays on the client machine. The extension carries device traffic over the existing SSH forward stream and uses a private Unix socket for its status and reload commands. Use a normal SSH context when Metro runs on the laptop. With a forced-command key, sign into the box as your member account using a direct shell, start Metro there, and run the same command on the box. Forced-command keys refuse `forward agent`.

For an HTTPS context (`frostline login`), the Go client on the laptop carries this extension inside the front and runs it with the laptop's `python3`. The packager stays on the laptop and the extension reaches the box only through the front, with your token. `rn up` needs a token with the `forward` scope. Without it the front refuses before anything starts: no forward, lease or launch.

```sh
frostline --context my-box --device my-device rn up MyApp --port 8081 --wait-for "Home"
```

## Embedded JavaScript for release and CI

Run `rn push` from a build client with the project's dependencies installed. Use an HTTPS context with install
and drive scopes for a remote device. Register a simulator release shell with `frostline add PATH --name NAME` before pushing to a device. Use a shell that already
contains the embedded bundle and its asset directories.

```sh
frostline --context ci add /path/to/MyApp.app --name MyApp --no-warm
frostline --context ci --device ci-1 rn push MyApp --shell /path/to/MyApp.app --entry-file index.js
frostline --context ci --device ci-1 rn push MyApp --entry-file index.js
```

The extension prints the native fingerprint. If the fingerprint has no cached shell, build for the iOS
simulator, register it with `frostline add`, and pass the resulting `.app` with `--shell`. Keep the shell cache between CI runs on the build
client. Pass `--exporter react-native` for the React Native CLI. For Expo, pass the same entry point as the
shell build. Pass project-relative files used by prebuild or config plugins with `--native-input FILE`.
If the shell uses a different embedded layout, supply its `--bundle-path` and `--assets-path`.
The export uses paths relative to the app root, and every exported asset directory must exist in the shell.

The second example uses the shell cache on macOS. On Linux, supply the prebuilt shell so the adapter can read its Xcode and SDK versions. If the shell embeds
Hermes bytecode, pass its matching host compiler with `--hermesc PATH`. The adapter checks the bytecode version
and refreshes Expo Constants when the shell includes its resource bundle. Frostline checks the existing native
Mach-O signatures during add. An HTTPS push tries binary patches against the previous successful build in the same shell cache entry. A CI suite that manages its own simulator launches can use
`rn push NAME --shell PATH --hermesc PATH --stage-only --shared` from a CI account authorized to add shared apps.

Native dependency detection uses installed package versions. Pass an explicit `--native-input` for local code
or patches that change a native package without changing its package version.
